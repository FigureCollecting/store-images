#!/usr/bin/env python3
"""The one check a merge waits for: say which images this run judged, and fail unless all of them passed.

    NEEDS='${{ toJSON(needs) }}' scripts/judge.py --work <verify|publish>

NEEDS holds the results of the jobs unit, plan and the matrix job that did the work. A matrix job's result is success
only if every leg succeeded. It may be skipped only when the plan is an empty list; a plan that is missing, unreadable
or names an image this repository does not define fails.
Exit 0 if everything planned was judged and passed, 1 otherwise.
"""
import argparse
import json
import os
import sys

from plan_images import append, definitions_in


def problems(needs, work, names):
    """(planned images, reasons to fail)."""
    if not isinstance(needs, dict):
        return [], ["the results of the other jobs are not an object"]
    results = {job: (needs.get(job) or {}).get("result") for job in ("unit", "plan", work)}
    wrong = [f"{job} is {results[job]}" for job in ("unit", "plan") if results[job] != "success"]
    try:
        images = json.loads(((needs.get("plan") or {}).get("outputs") or {}).get("images") or "null")
    except ValueError:
        images = None
    if not isinstance(images, list):
        return [], wrong + ["the plan names no list of images"]
    if set(images) - set(names):
        wrong.append(f"the plan names images this repository does not define: {sorted(set(images) - set(names))}")
    expected = "success" if images else "skipped"
    if results[work] != expected:
        wrong.append(f"{work} is {results[work]}, not {expected}, for the images {', '.join(images) or '(none)'}")
    return sorted(images), wrong


def main(argv=None, needs=None, names=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work", required=True, choices=("verify", "publish"))
    args = ap.parse_args(argv)
    names = names or list(definitions_in(os.path.join(os.path.dirname(__file__), "..")))
    try:
        images, wrong = problems(json.loads(os.environ.get("NEEDS", "") if needs is None else needs), args.work, names)
    except ValueError as exc:
        images, wrong = [], [f"the results of the other jobs cannot be read: {exc}"]
    for reason in wrong:
        print(f"::error title=Images judged::{reason}")
    if wrong:
        return 1
    rest = sorted(set(names) - set(images))
    lines = [f"Judged, and passed: {', '.join(images)}" if images else "Judged: no image (no file of any image changed)"]
    lines += [f"Not judged, no file of theirs changed: {', '.join(rest)}"] if rest else []
    print("\n".join(lines))
    append("GITHUB_STEP_SUMMARY", "".join(f"{line}\n\n" for line in lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
