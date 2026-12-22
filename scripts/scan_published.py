#!/usr/bin/env python3
"""Scan every image that is published, by digest, with the same gate as a build, and fail by name.

    scripts/scan_published.py --out <directory>

For every images/*.env the tag <UPSTREAM_TAG>-<FC_REVISION> is resolved to its digest in the registry; for every
watch/*.env (upstream's own image) the definition's UPSTREAM_IMAGE must name UPSTREAM_TAG and carry the digest.
scripts/scan.sh scans that digest. All images are scanned even after one fails. There is no ignore list.
Exit 0 if every image passed, 1 if any has a fixable HIGH or CRITICAL finding, 2 if any could not be found or scanned.
"""
import argparse
import glob
import os
import subprocess
import sys

from plan_images import append, definitions_in, image_ref, published_digest
from upstream_watch import read_env

SCAN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scan.sh")


def run_scan(name, ref, out, script=SCAN):
    done = subprocess.run([script, name, ref, out], stdout=subprocess.PIPE, text=True, check=False)
    return done.returncode, done.stdout


def annotation(title, message):
    """A GitHub error line; the characters its format reserves are escaped."""
    return f"::error title={title}::" + message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def targets(root, resolve):
    """Yield (name, reference by digest or None, problem or None) for every definition."""
    for name, env in definitions_in(root).items():
        ref = image_ref(env)
        digest = resolve(ref)
        yield (name, f"{ref}@{digest}", None) if digest else (name, None, f"{ref} cannot be found in the registry")
    for path in sorted(glob.glob(os.path.join(root, "watch", "*.env"))):
        name, env = os.path.basename(path)[: -len(".env")], read_env(path)
        ref, _, digest = env.get("UPSTREAM_IMAGE", "").partition("@sha256:")
        tag = env.get("UPSTREAM_TAG", "")
        if len(digest) != 64:
            yield name, None, f"UPSTREAM_IMAGE '{ref}' is not pinned by digest"
        elif tag.removeprefix("v") != ref.rpartition(":")[2].removeprefix("v").partition("-")[0]:  # 9.1.5-alpine is 9.1.5
            yield name, None, f"UPSTREAM_IMAGE {ref} is not the watched tag {tag}"
        else:
            yield name, env["UPSTREAM_IMAGE"], None


def main(argv=None, scan=run_scan, resolve=published_digest):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True)
    ap.add_argument("--root", default=os.path.join(os.path.dirname(__file__), ".."))
    args = ap.parse_args(argv)
    worst, lines, scanned, total = 0, [], 0, 0
    for name, ref, problem in targets(args.root, resolve):
        total += 1
        said = ""
        if problem:
            status = 2
        else:
            scanned += 1
            print(f"--- {name}: {ref}", flush=True)
            status, said = scan(name, ref, os.path.join(args.out, name))
            print(said, end="")
            if status not in (0, 1) or (status == 0 and "GATE PASS" not in said):
                status = 2
            if status:
                bad = [line for line in said.splitlines() if ": FAIL " in line or "GATE ERROR" in line or "BLIND" in line]
                problem = f"{ref}: " + (" | ".join(bad) or "the scan gave no verdict")
        if status:
            print(annotation(f"Published image {name}", f"{name}: {problem}"))
        lines.append(f"{name}: {'passed: ' + ref if status == 0 else problem}")
        worst = max(worst, status)
    if not total:
        print(annotation("Published scan", f"no image definitions under {args.root}"))
        return 2
    passed = sum(1 for line in lines if ": passed: " in line)
    print(f"Scanned {scanned} of {total} images: {passed} passed")
    append("GITHUB_STEP_SUMMARY", "### Published images\n\n" + "".join(f"- {line}\n" for line in lines))
    return worst


if __name__ == "__main__":
    sys.exit(main())
