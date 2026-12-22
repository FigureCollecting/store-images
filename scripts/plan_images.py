#!/usr/bin/env python3
"""Decide which images a change makes CI build, scan and smoke, and say why for every image.

    scripts/plan_images.py --base <commit> [--unpublished]

An image is judged when one of its own files changed: images/<app>.env, the Dockerfile it names,
patches/<app>.patch or patches/<app>-*.patch, or its own smoke test. The files in NO_IMAGE are read by no build and
judge nothing. The files in SELECTION choose and report but are in no image; they judge one image, CANARY, to show
that the workflow still works. The exception is the workflow's BUILDKIT_IMAGE, which builds every image.
Every other file, known or not, judges every image: a shared build, scan or smoke script, a new directory. If the base cannot be compared, every image is judged. --unpublished also judges an image whose tag
<UPSTREAM_TAG>-<FC_REVISION> is not in the registry, so a push that publishes picks up what an earlier run did not.

Prints one line per image, judged or not, also to GITHUB_STEP_SUMMARY; writes images=<JSON list> to GITHUB_OUTPUT.
Exit 2 if there is no image definition, 0 otherwise.
"""
import argparse
import collections
import glob
import json
import os
import re
import subprocess
import sys

from upstream_watch import parse_env, read_env

# Text, tests and checks that no build, scan or smoke reads. Anything not listed here or owned by an image is shared.
NO_IMAGE = re.compile(r"^(README\.md|tests/.+|watch/[^/]+\.env"
                      r"|\.github/workflows/(upstream-watch|published-scan)\.yml)$")
WORKFLOW = ".github/workflows/images.yml"
SELECTION = re.compile(r"^(\.github/workflows/images\.yml|scripts/(plan_images|judge|scan_published|upstream_watch)\.py)$")
CANARY = "psql"
BUILDKIT = re.compile(r"(?m)^\s*BUILDKIT_IMAGE:.*$")
BUILDKIT_CHANGED = f"BUILDKIT_IMAGE in {WORKFLOW}"  # stands in the changed paths for that one line; nobody owns it
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
# images: {name: [reason, ...]}; removed: definitions the base has and this commit does not.
Plan = collections.namedtuple("Plan", "images removed")


def published_digest(ref, tool=("docker", "buildx", "imagetools", "inspect", "--format", "{{.Manifest.Digest}}")):
    """The digest a registry tag points at, or None if it cannot be resolved."""
    done = subprocess.run([*tool, ref], capture_output=True, text=True, check=False)
    digest = done.stdout.strip()
    return digest if done.returncode == 0 and DIGEST.match(digest) else None


def image_ref(env):
    """The reference scripts/build.sh publishes a definition as."""
    return f"{env['IMAGE']}:{env['UPSTREAM_TAG']}-{env['FC_REVISION']}"


def definitions_in(root):
    return {os.path.basename(p)[: -len(".env")]: read_env(p)
            for p in sorted(glob.glob(os.path.join(root, "images", "*.env")))}


def owners(path, defs):
    """The images of defs that alone read this file; empty if none claims it."""
    found = {name for name, env in defs.items()
             if path in (f"images/{name}.env", env.get("DOCKERFILE", "Dockerfile"))
             or ("SMOKE" in env and path == f"scripts/smoke-{env['SMOKE']}.sh")}
    patched = [name for name in defs if path == f"patches/{name}.patch"
               or (path.startswith(f"patches/{name}-") and path.endswith(".patch"))]
    return found | ({max(patched, key=len)} if patched else set())


def plan(paths, defs, base_defs):
    """The Plan for changed paths, given the definitions now and at the base (a deleted recipe's files are its own)."""
    images = collections.defaultdict(list)
    for path in sorted(paths):
        if NO_IMAGE.match(path):
            continue
        if SELECTION.match(path) and CANARY in defs:
            images[CANARY].append(f"canary for {path}")
            continue
        claimed = owners(path, defs) | owners(path, base_defs)
        for name in (claimed & set(defs)) if claimed else defs:
            images[name].append(path)
    return Plan(dict(images), sorted(set(base_defs) - set(defs)))


def git(root, *args):
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, check=True).stdout


def compare(root, base):
    """(changed paths, definitions at the base); a renamed file counts under both names."""
    commit = git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base}^{{commit}}").strip()
    paths = [p for p in git(root, "diff", "--name-only", "--no-renames", "-z", commit, "HEAD", "--").split("\0") if p]
    if WORKFLOW in paths:
        pins = [BUILDKIT.findall(git(root, "show", f"{rev}:{WORKFLOW}"))
                if git(root, "ls-tree", "--name-only", rev, WORKFLOW) else [] for rev in (commit, "HEAD")]
        if pins[0] != pins[1]:
            paths.append(BUILDKIT_CHANGED)
    names = [p for p in git(root, "ls-tree", "-z", "--name-only", commit, "images/").split("\0") if p.endswith(".env")]
    return paths, {os.path.basename(p)[: -len(".env")]: parse_env(git(root, "show", f"{commit}:{p}").splitlines())
                   for p in names}


def append(variable, text):
    if os.environ.get(variable):
        with open(os.environ[variable], "a", encoding="utf-8") as fh:
            fh.write(text)


def main(argv=None, published=published_digest):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", required=True)
    ap.add_argument("--unpublished", action="store_true")
    ap.add_argument("--root", default=os.path.join(os.path.dirname(__file__), ".."))
    args = ap.parse_args(argv)
    defs = definitions_in(args.root)
    if not defs:
        print(f"::error title=Image plan failed::no image definitions under {args.root}")
        return 2
    try:
        paths, base_defs = compare(args.root, args.base)
        judged = plan(paths, defs, base_defs)
    except subprocess.CalledProcessError:
        judged = Plan({name: [f"the base '{args.base}' cannot be compared"] for name in defs}, [])
    if args.unpublished:
        for name in sorted(set(defs) - set(judged.images)):
            if not published(image_ref(defs[name])):
                judged.images[name] = [f"{image_ref(defs[name])} is not published"]
    lines = [f"{name}: judged ({', '.join(judged.images[name])})" if name in judged.images
             else f"{name}: NOT judged: none of its files changed" for name in sorted(defs)]
    lines += [f"{name}: removed, nothing to build" for name in judged.removed]
    print("\n".join(lines))
    append("GITHUB_STEP_SUMMARY", "### Images this change judges\n\n" + "".join(f"- {line}\n" for line in lines))
    append("GITHUB_OUTPUT", f"images={json.dumps(sorted(judged.images))}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
