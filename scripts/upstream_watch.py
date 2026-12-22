#!/usr/bin/env python3
"""Fail loudly when upstream has published a stable release newer than an image's base tag.

For every images/*.env (images we build) and watch/*.env (images we only watch): list the upstream
repository's GitHub releases, ignore drafts, pre-releases and tags that are not vX.Y.Z or
vX.Y.Z+security-NN, and compare the newest with UPSTREAM_TAG. Every other <KEY>_REPO / <KEY>_TAG pair
of the definition (a component baked into the image) is checked the same way.
A definition may set <KEY>_TAG_PREFIX (v24. keeps nodejs/node on its 24.x line; a prefix that starts with a digit,
9.1., reads bare X.Y.Z tags as valkey's) or, with no UPSTREAM_REPO, a WATCH_NOTE for an image whose upstream
publishes no GitHub releases (printed, never a failure).
Exit 1 if any image has a newer upstream release, 2 if a check could not be made, 0 otherwise.
For an images/ entry a newer release is the signal to re-pin consumers to upstream's own image and
archive this repository, or, for a definition with WATCH_ACTION=rebuild, to re-pin the recipe and
rebuild, or, with WATCH_ACTION=retire, to scan upstream's image of the release and delete that one recipe
if it passes; for a watch/ entry, to re-pin the store and bump the watch tag (the images/ rebuilds stay).
A WATCH_ACTION=rebuild definition that rebuilds upstream's server only to move UPSTREAM_PATCH_MODULE to
UPSTREAM_PATCH_VERSION is also told whether the newer release ships that version itself, in which case
the rebuild is dropped. Opens nothing.
"""
import argparse
import glob
import json
import os
import re
import sys
import urllib.parse
import urllib.request

# vX.Y.Z, or Grafana's out-of-band security release of it, vX.Y.Z+security-NN (newer than vX.Y.Z itself).
SEMVER = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:\+security-(\d+))?$")
BARE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
GITHUB = re.compile(r"^https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?$")
# What a newer release asks for, chosen by WATCH_ACTION in the definition (default: archive).
ACTIONS = {
    "archive": "Check its image's Go version, re-pin to upstream's image, and archive this repository.",
    "rebuild": "Re-pin images/{image}.env and its Dockerfile to it, rebuild and bump FC_REVISION.",
    "retire": "Run scripts/scan.sh on upstream's image of it. If the gate passes, re-pin consumers to upstream's "
              "image and delete images/{image}.env with its Dockerfile, patch and smoke test; if it fails, re-pin "
              "images/{image}.env and its Dockerfile to it, rebuild and bump FC_REVISION.",
}


def github_releases(owner_repo, opener=urllib.request.urlopen):
    req = urllib.request.Request(f"https://api.github.com/repos/{owner_repo}/releases?per_page=50",
                                 headers={"Accept": "application/vnd.github+json"})
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with opener(req, timeout=30) as resp:
        return json.load(resp)


def gomod_at(owner_repo, tag, opener=urllib.request.urlopen):
    """The root go.mod of a public repository at a tag. No token: the raw host is not the API."""
    req = urllib.request.Request(
        f"https://raw.githubusercontent.com/{owner_repo}/{urllib.parse.quote(tag, safe='')}/go.mod")
    with opener(req, timeout=30) as resp:
        return resp.read().decode("utf-8")


def parse_env(lines):
    values = {}
    for raw in lines:
        raw = raw.strip()
        if raw and not raw.startswith("#") and "=" in raw:
            key, value = raw.split("=", 1)
            # scripts/build.sh sources these files as shell, so a value with spaces is double-quoted.
            values[key] = value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else value
    return values


def read_env(path):
    with open(path, encoding="utf-8") as fh:
        return parse_env(fh)


def version(tag, prefix=""):
    """(major, minor, patch, security) of vX.Y.Z or vX.Y.Z+security-NN, else None. Plain vX.Y.Z is security 0.

    A definition's <KEY>_TAG_PREFIX keeps the watch on one release line (a tag must start with it); a prefix that
    starts with a digit says the upstream's tags are bare, X.Y.Z, as valkey's are."""
    tag = tag or ""
    if prefix and not tag.startswith(prefix):
        return None
    m = (BARE if prefix[:1].isdigit() else SEMVER).match(tag)
    return tuple(int(x or 0) for x in m.groups()) + (0,) * (4 - len(m.groups())) if m else None


def newest_stable(releases, prefix=""):
    tags = [r.get("tag_name") for r in releases if not r.get("draft") and not r.get("prerelease")]
    return max((t for t in tags if version(t, prefix)), key=lambda t: version(t, prefix), default=None)


def watched(env):
    """The key prefixes to check: UPSTREAM, then every other <KEY>_REPO of the definition, sorted."""
    return ["UPSTREAM"] + sorted(k[: -len("_REPO")] for k in env if k.endswith("_REPO") and k != "UPSTREAM_REPO")


def watch_only(path):
    """A definition under a watch/ directory: an image we only watch, never build."""
    return os.path.basename(os.path.dirname(os.path.abspath(path))) == "watch"


def stays(rebuilt):
    """'The a and b rebuilds stay.' (one name: 'The a rebuild stays.'; none: 'The images/ rebuild stays.')"""
    if len(rebuilt) > 1:
        return f"The {', '.join(rebuilt[:-1])} and {rebuilt[-1]} rebuilds stay."
    return f"The {rebuilt[0] if rebuilt else 'images/'} rebuild stays."


def check(name, env, fetch, key="UPSTREAM", read_gomod=None, rebuilt=None):
    """Return (status, message) for <key>_REPO at <key>_TAG: 0 current, 1 newer upstream release, 2 cannot tell.

    rebuilt is None for an image we build; for a watch-only image it names the images we build.
    """
    label = name if key == "UPSTREAM" else f"{name} {key}"
    if key == "UPSTREAM" and "UPSTREAM_REPO" not in env and env.get("WATCH_NOTE"):
        # An image with no upstream release feed (psql: neither PostgreSQL nor Alpine publishes GitHub releases).
        return 0, f"{label}: no upstream release feed to watch; {env['WATCH_NOTE']}"
    repo = GITHUB.match(env.get(f"{key}_REPO", ""))
    if not repo:
        return 2, f"{label}: {key}_REPO is not a github.com repository"
    base = env.get(f"{key}_TAG", "")
    prefix = env.get(f"{key}_TAG_PREFIX", "")
    if not version(base, prefix):
        return 2, f"{label}: {key}_TAG '{base}' is not vX.Y.Z" + (f" with the tag prefix {prefix}" if prefix else "")
    try:
        newest = newest_stable(fetch(repo.group(1)), prefix)
    except (OSError, ValueError) as exc:
        return 2, f"{label}: {exc}"
    if newest is None:
        return 2, f"{label}: no stable release found in {repo.group(1)}" + (
            f" with the tag prefix {prefix}" if prefix else "")
    if version(newest, prefix) > version(base, prefix):
        action = env.get("WATCH_ACTION", "archive")
        if rebuilt is not None:
            step = (f"{name} is watch-only: check its image's scan, re-pin the store, then bump UPSTREAM_TAG in "
                    f"watch/{name}.env. {stays(rebuilt)}")
        else:
            step = ACTIONS[action].format(image=name)
        # Only a rebuild recipe has a server rebuild to drop; an archive-on-release image (victoria-traces also
        # sets UPSTREAM_PATCH_MODULE) is archived whatever the release ships.
        if rebuilt is None and action == "rebuild" and key == "UPSTREAM" and env.get("UPSTREAM_PATCH_MODULE"):
            try:
                step += " " + server_rebuild_advice(name, env, repo.group(1), newest, read_gomod)
            except (OSError, ValueError) as exc:
                return 2, (f"{label}: upstream released {newest}, but its go.mod cannot be checked for the server "
                           f"rebuild: {exc}")
        return 1, (f"::error title=Upstream released {label} {newest}::{label}: base {base}, upstream released "
                   f"{newest}. {step}")
    return 0, f"{label}: base {base}, newest upstream release {newest}: no newer release"


def server_rebuild_advice(name, env, owner_repo, newest, read_gomod):
    """Say whether the newer release still needs our rebuild of its server with UPSTREAM_PATCH_MODULE.

    The server is rebuilt only to move that module to UPSTREAM_PATCH_VERSION. A release whose own go.mod
    requires that version or a later one, or no longer requires the module, makes the rebuild pointless.
    """
    module, ours = env["UPSTREAM_PATCH_MODULE"], env.get("UPSTREAM_PATCH_VERSION", "")
    if not version(ours):
        raise ValueError(f"UPSTREAM_PATCH_VERSION '{ours}' is not vX.Y.Z")
    found = re.search(rf"(?m)^\s*(?:require\s+)?{re.escape(module)}\s+(\S+)", read_gomod(owner_repo, newest))
    drop = f"DROP the server rebuild and patches/{name}-server.patch."
    if not found:
        return f"It no longer requires {module}: {drop}"
    theirs = found.group(1)
    if not version(theirs):
        raise ValueError(f"{module} {theirs} is not vX.Y.Z")
    if version(theirs) >= version(ours):
        return f"It ships {module} {theirs} (ours {ours}): {drop}"
    return f"It still ships {module} {theirs} (ours {ours}): KEEP the server rebuild."


def check_image(name, env, fetch, read_gomod, rebuilt=None):
    """Return the (status, message) of every watched repository of one image definition."""
    action = env.get("WATCH_ACTION", "archive")
    if action not in ACTIONS:
        known = sorted(ACTIONS)
        return [(2, f"{name}: WATCH_ACTION '{action}' is not {', '.join(known[:-1])} or {known[-1]}")]
    return [check(name, env, fetch, key, read_gomod, rebuilt) for key in watched(env)]


def main(argv=None, fetch=github_releases, read_gomod=None):
    ap = argparse.ArgumentParser(description=__doc__)
    here = os.path.join(os.path.dirname(__file__), "..")
    ap.add_argument("--images-dir", action="append",
                    help="directory of *.env definitions to check; repeatable (default: images/ and watch/)")
    args = ap.parse_args(argv)
    dirs = args.images_dir or [os.path.join(here, "images"), os.path.join(here, "watch")]
    paths = sorted(p for d in dirs for p in glob.glob(os.path.join(d, "*.env")))
    if not paths:
        print(f"::error title=Upstream watch failed::no image definitions in {', '.join(dirs)}")
        return 2
    rebuilt = [os.path.basename(p)[: -len(".env")] for p in paths if not watch_only(p)]
    worst = 0
    for path in paths:
        name = os.path.basename(path)[: -len(".env")]
        for status, message in check_image(name, read_env(path), fetch, read_gomod or gomod_at,
                                           rebuilt if watch_only(path) else None):
            print(message if status != 2 else f"::error title=Upstream watch failed::{message}")
            worst = max(worst, status)
    return worst


if __name__ == "__main__":
    sys.exit(main())
