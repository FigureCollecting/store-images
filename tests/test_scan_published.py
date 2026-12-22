"""The daily scan of what is published: every definition is scanned by digest, and a finding, a scan error or an image
that is not there each fail the run and name the image."""
import contextlib
import glob
import io
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import scan_published  # noqa: E402

DIGEST = "sha256:" + "a" * 64
PASS = "x trivy: PASS 0 fixable HIGH/CRITICAL (9 packages inventoried, stdlib v1)\nx grype: PASS 0 fixable HIGH/CRITICAL\nx GATE PASS\n"
FAIL = ("x trivy: FAIL 1 fixable HIGH/CRITICAL: CVE-2026-1(HIGH stdlib v1 -> 2) (9 packages inventoried, stdlib v1)\n"
        "x grype: PASS 0 fixable HIGH/CRITICAL\nx GATE FAIL\n")


class ScanPublishedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for sub in ("images", "watch"):
            os.mkdir(os.path.join(self.dir, sub))
        for name in ("one", "two"):
            self.write(f"images/{name}.env", f"IMAGE=ghcr.io/example/{name}\nUPSTREAM_TAG=v1\nFC_REVISION=fc3\n")
        self.write("watch/three.env", f"UPSTREAM_TAG=v9\nUPSTREAM_IMAGE=docker.io/example/three:v9@{DIGEST}\n")
        self.scanned = []

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def run_scan(self, results=None, resolve=None):
        def scan(name, ref, out):
            self.scanned.append((name, ref))
            return (results or {}).get(name, (0, PASS))

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = scan_published.main(["--root", self.dir, "--out", os.path.join(self.dir, "out")], scan=scan,
                                     resolve=resolve or (lambda ref: DIGEST))
        return rc, out.getvalue()

    def test_every_definition_is_scanned_by_digest(self):
        rc, said = self.run_scan()
        self.assertEqual(rc, 0, said)
        self.assertEqual(self.scanned, [("one", f"ghcr.io/example/one:v1-fc3@{DIGEST}"),
                                        ("two", f"ghcr.io/example/two:v1-fc3@{DIGEST}"),
                                        ("three", f"docker.io/example/three:v9@{DIGEST}")])
        self.assertIn("Scanned 3 of 3 images: 3 passed", said)
        self.assertNotIn("::error", said)

    def test_a_finding_names_the_image_the_digest_and_the_cve_and_the_rest_is_still_scanned(self):
        rc, said = self.run_scan({"one": (1, FAIL)})
        self.assertEqual(rc, 1)
        error = [line for line in said.splitlines() if line.startswith("::error")]
        self.assertEqual(len(error), 1, said)
        for want in ("one", f"ghcr.io/example/one:v1-fc3@{DIGEST}", "CVE-2026-1"):
            self.assertIn(want, error[0])
        self.assertEqual(len(self.scanned), 3)
        self.assertIn("Scanned 3 of 3 images: 2 passed", said)

    def test_a_scanner_error_is_not_a_pass(self):
        rc, said = self.run_scan({"two": (2, "two GATE ERROR: trivy failed (exit 1), not a finding\n"), "one": (1, FAIL)})
        self.assertEqual(rc, 2)
        self.assertRegex(said, r"::error [^\n]*two[^\n]*GATE ERROR")
        self.assertRegex(said, r"::error [^\n]*one[^\n]*CVE-2026-1")

    def test_an_exit_of_zero_without_the_gates_pass_line_is_not_a_pass(self):
        self.assertEqual(self.run_scan({"two": (0, "")})[0], 2)

    def test_an_image_that_is_not_published_fails_by_name(self):
        rc, said = self.run_scan(resolve=lambda ref: None if "two" in ref else DIGEST)
        self.assertEqual(rc, 2)
        self.assertRegex(said, r"::error [^\n]*two[^\n]*v1-fc3 cannot be found")
        self.assertEqual([n for n, _ in self.scanned], ["one", "three"])

    def test_a_watched_image_without_a_digest_fails_by_name(self):
        self.write("watch/three.env", "UPSTREAM_TAG=v9\nUPSTREAM_IMAGE=docker.io/example/three:v9\n")
        rc, said = self.run_scan()
        self.assertEqual(rc, 2)
        self.assertRegex(said, r"::error [^\n]*three[^\n]*not pinned by digest")
        self.write("watch/three.env", "UPSTREAM_TAG=v9\n")
        self.assertEqual(self.run_scan()[0], 2)

    def test_a_watched_digest_of_another_tag_fails_by_name(self):
        self.write("watch/three.env", f"UPSTREAM_TAG=v9\nUPSTREAM_IMAGE=docker.io/example/three:v8@{DIGEST}\n")
        rc, said = self.run_scan()
        self.assertEqual(rc, 2)
        self.assertRegex(said, r"::error [^\n]*three[^\n]*v9")

    def test_a_watched_image_may_name_a_variant_of_the_tag(self):
        for tag, name, rc in (("9.1.5", "9.1.5-alpine", 0), ("v9", "9", 0), ("9.1.5", "9.1.50", 2), ("9.1.5", "latest", 2)):
            with self.subTest(tag=tag, name=name):
                self.write("watch/three.env",
                           f"UPSTREAM_TAG={tag}\nUPSTREAM_IMAGE=docker.io/example/three:{name}@{DIGEST}\n")
                self.assertEqual(self.run_scan()[0], rc)

    def test_no_definitions_is_an_error(self):
        for path in glob.glob(os.path.join(self.dir, "*", "*.env")):
            os.unlink(path)
        self.assertEqual(self.run_scan()[0], 2)

    def test_a_percent_sign_or_line_break_cannot_cut_an_annotation_short(self):
        self.assertEqual(scan_published.annotation("t", "a%b\nc"), "::error title=t::a%25b%0Ac")


class HelpersTest(unittest.TestCase):
    def test_scan_runs_the_repositorys_own_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "scan.sh")
            with open(script, "w", encoding="utf-8") as fh:
                fh.write('#!/bin/sh\necho "$1 $2 $3"\nexit 1\n')
            os.chmod(script, 0o755)
            self.assertEqual(scan_published.run_scan("n", "r", "o", script=script), (1, "n r o\n"))
        self.assertTrue(os.path.samefile(scan_published.SCAN, os.path.join(ROOT, "scripts", "scan.sh")))

    def test_only_a_digest_is_a_resolved_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            for body, want in ((f"echo {DIGEST}", DIGEST), ("echo ERROR: not found; exit 1", None), ("echo", None),
                               ("echo sha256:short", None)):
                tool = os.path.join(tmp, "tool")
                with open(tool, "w", encoding="utf-8") as fh:
                    fh.write(f"#!/bin/sh\n{body}\n")
                os.chmod(tool, 0o755)
                with self.subTest(body=body):
                    self.assertEqual(scan_published.published_digest("ref", tool=[tool]), want)


class WorkflowTest(unittest.TestCase):
    def test_it_runs_daily_and_reads_only(self):
        with open(os.path.join(ROOT, ".github", "workflows", "published-scan.yml"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertRegex(text, r'cron: "\d+ \d+ \* \* \*"')
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("python3 scripts/scan_published.py", text)
        self.assertNotRegex(text, r"continue-on-error|\|\| true|write")

    def test_there_is_no_ignore_list_anywhere(self):
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d != ".git"]
            for name in files:
                self.assertNotRegex(name, r"^\.?(trivyignore|grype)|\.vex\.|openvex")
        with open(os.path.join(ROOT, "scripts", "scan.sh"), encoding="utf-8") as fh:
            self.assertIsNone(re.search(r"--(ignorefile|ignore-policy|vex|config|skip-(files|dirs))\b", fh.read()))


if __name__ == "__main__":
    unittest.main()
