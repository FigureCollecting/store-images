"""Which images a change makes CI build and scan, and the check that says what was judged. The rule under test: a file
nobody claimed judges every image, so an image can only be left out for a stated reason."""
import contextlib
import glob
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import judge  # noqa: E402
import plan_images  # noqa: E402

ALL = ["grafana", "node-npm", "psql", "tailscale", "valkey", "victoria-traces"]
DEFS = {
    "victoria-traces": {},
    "grafana": {"DOCKERFILE": "Dockerfile.grafana", "SMOKE": "grafana"},
    "tailscale": {"DOCKERFILE": "Dockerfile.tailscale", "SMOKE": "tailscale"},
    "node-npm": {"DOCKERFILE": "Dockerfile.node-npm", "SMOKE": "node-npm"},
    "psql": {"DOCKERFILE": "Dockerfile.psql", "SMOKE": "psql"},
    "valkey": {"DOCKERFILE": "Dockerfile.valkey", "SMOKE": "valkey"},
}


def quiet(call, *args, **kwargs):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = call(*args, **kwargs)
    return rc, out.getvalue()


class OwnersTest(unittest.TestCase):
    def judged(self, *paths, defs=None, base_defs=None):
        defs = DEFS if defs is None else defs
        return sorted(plan_images.plan(paths, defs, defs if base_defs is None else base_defs).images)

    def test_a_file_of_one_image_judges_that_image_only(self):
        for path, name in (("images/grafana.env", "grafana"), ("Dockerfile.grafana", "grafana"),
                           ("patches/grafana-vlogs.patch", "grafana"), ("scripts/smoke-grafana.sh", "grafana"),
                           ("patches/tailscale.patch", "tailscale"), ("images/node-npm.env", "node-npm"),
                           ("Dockerfile.psql", "psql"), ("scripts/smoke-valkey.sh", "valkey"),
                           ("Dockerfile", "victoria-traces"), ("patches/victoria-traces.patch", "victoria-traces")):
            with self.subTest(path=path):
                self.assertEqual(self.judged(path), [name])

    def test_two_changed_images_are_both_judged(self):
        self.assertEqual(self.judged("images/grafana.env", "patches/tailscale.patch", "README.md"),
                         ["grafana", "tailscale"])

    def test_a_shared_file_judges_every_image(self):
        for path in ("scripts/scan.sh", "scripts/build.sh", "scripts/gate.py", "scripts/smoke.sh",
                     "scripts/rootfs_diff.py", "scripts/check_pins.py", ".dockerignore", plan_images.BUILDKIT_CHANGED):
            with self.subTest(path=path):
                self.assertEqual(self.judged(path, "images/psql.env"), ALL)

    def test_the_selection_itself_judges_one_canary(self):
        # These choose and report; they are not in any image. One real image proves the workflow still works.
        for path in (".github/workflows/images.yml", "scripts/plan_images.py", "scripts/judge.py",
                     "scripts/scan_published.py", "scripts/upstream_watch.py"):
            with self.subTest(path=path):
                self.assertEqual(self.judged(path), ["psql"])
                self.assertEqual(self.judged(path, "Dockerfile.grafana"), ["grafana", "psql"])
                self.assertEqual(self.judged(path, "scripts/build.sh"), ALL)
        plan = plan_images.plan([".github/workflows/images.yml"], DEFS, DEFS)
        self.assertEqual(plan.images, {"psql": ["canary for .github/workflows/images.yml"]})

    def test_without_the_canary_the_selection_judges_every_image(self):
        defs = {k: v for k, v in DEFS.items() if k != "psql"}
        self.assertEqual(self.judged("scripts/judge.py", defs=defs), sorted(defs))

    def test_a_file_nobody_claims_judges_every_image(self):
        for path in ("new-directory/file", "patches/unknown.patch", "scripts/smoke-unknown.sh", "Dockerfile.unknown",
                     "Makefile", ".github/workflows/new.yml", "README.md.sh", "tests.sh", "images/x/grafana.env",
                     "scripts/README.md", "patches/grafanax.patch"):
            with self.subTest(path=path):
                self.assertEqual(self.judged(path), ALL)

    def test_only_text_and_checks_that_no_build_reads_judge_nothing(self):
        for path in ("README.md", "tests/test_gate.py", "watch/victoria-logs.env",
                     ".github/workflows/upstream-watch.yml", ".github/workflows/published-scan.yml"):
            with self.subTest(path=path):
                self.assertEqual(self.judged(path), [])

    def test_a_dockerfile_two_images_use_judges_both(self):
        defs = {"a": {}, "b": {}, "c": {"DOCKERFILE": "Dockerfile.c"}}
        self.assertEqual(self.judged("Dockerfile", defs=defs), ["a", "b"])

    def test_the_longest_image_name_owns_a_patch(self):
        defs = {"graf": {}, "graf-ui": {}}
        self.assertEqual(self.judged("patches/graf-ui-x.patch", defs=defs), ["graf-ui"])
        self.assertEqual(self.judged("patches/graf-x.patch", defs=defs), ["graf"])

    def test_a_deleted_recipe_is_named_as_removed_and_does_not_judge_the_others(self):
        head = {k: v for k, v in DEFS.items() if k != "valkey"}
        plan = plan_images.plan(["images/valkey.env", "Dockerfile.valkey", "scripts/smoke-valkey.sh"], head, DEFS)
        self.assertEqual((sorted(plan.images), plan.removed), ([], ["valkey"]))

    def test_every_judged_image_has_its_reason(self):
        plan = plan_images.plan(["Dockerfile.psql", "scripts/gate.py"], DEFS, DEFS)
        self.assertEqual(plan.images["psql"], ["Dockerfile.psql", "scripts/gate.py"])
        self.assertEqual(plan.images["grafana"], ["scripts/gate.py"])


class ThisRepositoryTest(unittest.TestCase):
    """The rules above against the real recipes: an input of an image that the plan would not count is a failure."""

    def setUp(self):
        self.defs = plan_images.definitions_in(ROOT)

    def test_every_definition_is_known(self):
        self.assertEqual(sorted(self.defs),
                         sorted(os.path.basename(p)[:-4] for p in glob.glob(os.path.join(ROOT, "images", "*.env"))))

    def test_every_repository_file_an_image_reads_judges_that_image(self):
        for name, env in self.defs.items():
            dockerfile = env.get("DOCKERFILE", "Dockerfile")
            smoke = f"scripts/smoke-{env['SMOKE']}.sh" if "SMOKE" in env else "scripts/smoke.sh"
            inputs = {f"images/{name}.env", dockerfile, smoke, "scripts/build.sh", "scripts/scan.sh"}
            with open(os.path.join(ROOT, dockerfile), encoding="utf-8") as fh:
                text = fh.read().replace("${APP_NAME}", name)
            copied = re.findall(r"(?m)^COPY\s+(?!--from)(\S+)", text)
            inputs.update(copied)
            with open(os.path.join(ROOT, smoke), encoding="utf-8") as fh:
                inputs.update(re.findall(r'\$ROOT/((?:scripts|patches)/[\w.-]+\.\w+)', fh.read()))
            for path in sorted(inputs):
                with self.subTest(image=name, path=path):
                    self.assertTrue(os.path.exists(os.path.join(ROOT, path)), path)
                    self.assertIn(name, plan_images.plan([path], self.defs, self.defs).images)

    def hidden_by(self, attribute, mutant):
        """The images the check above catches as hidden when plan_images.<attribute> is the mutant."""
        original = getattr(plan_images, attribute)
        setattr(plan_images, attribute, mutant(original))
        try:
            result = unittest.TestResult()
            ThisRepositoryTest("test_every_repository_file_an_image_reads_judges_that_image").run(result)
        finally:
            setattr(plan_images, attribute, original)
        self.assertEqual(result.errors, [])
        return {test.params["image"] for test, _ in result.failures}

    def test_a_filter_that_hides_a_changed_image_is_caught(self):
        every = set(self.defs)
        # A file claimed by the wrong image, a shared script claimed by one, a no-image list that is too wide.
        self.assertEqual(self.hidden_by("owners", lambda real: lambda path, defs: {"psql"}), every - {"psql"})
        self.assertEqual(self.hidden_by("owners", lambda real: lambda path, defs: (
            {"valkey"} if path == "scripts/scan.sh" else real(path, defs))), every - {"valkey"})
        self.assertEqual(self.hidden_by("NO_IMAGE", lambda real: re.compile("^patches/")),
                         {"grafana", "tailscale", "victoria-traces"})
        self.assertEqual(self.hidden_by("NO_IMAGE", lambda real: re.compile("^scripts/")), every)

    def test_a_canary_list_that_swallows_an_images_inputs_is_caught(self):
        self.assertEqual(self.hidden_by("SELECTION", lambda real: re.compile("^(patches|scripts)/")),
                         set(self.defs) - {plan_images.CANARY})

    def test_the_canary_is_an_image_of_this_repository(self):
        self.assertIn(plan_images.CANARY, self.defs)

    def test_a_patch_nobody_claims_hides_nothing(self):
        self.assertEqual(self.hidden_by("owners", lambda real: lambda path, defs: (
            set() if path.startswith("patches/") else real(path, defs))), set())


class GitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.git("init", "-q", "-b", "main")
        for name, env in DEFS.items():
            self.write(f"images/{name}.env", "".join(f"{k}={v}\n" for k, v in env.items())
                       + f"IMAGE=ghcr.io/example/{name}\nUPSTREAM_TAG=v1\nFC_REVISION=fc1\n")
            self.write(env.get("DOCKERFILE", "Dockerfile"), f"FROM {name}\n" * 20)
        self.write("README.md", "x\n")
        self.first = self.commit()

    def git(self, *args):
        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", self.dir, *args],
                              capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def write(self, path, text):
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def run_plan(self, *args, **kwargs):
        out, summary = os.path.join(self.dir, ".git", "out"), os.path.join(self.dir, ".git", "summary")
        for path in (out, summary):
            open(path, "w", encoding="utf-8").close()
        old = {k: os.environ.get(k) for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY")}
        os.environ.update(GITHUB_OUTPUT=out, GITHUB_STEP_SUMMARY=summary)
        try:
            rc, said = quiet(plan_images.main, ["--root", self.dir, *args], **kwargs)
        finally:
            for key, value in old.items():
                os.environ.pop(key) if value is None else os.environ.__setitem__(key, value)
        with open(out, encoding="utf-8") as fh:
            lines = [line for line in fh.read().splitlines() if line.startswith("images=")]
        with open(summary, encoding="utf-8") as fh:
            self.summary = fh.read()
        return rc, json.loads(lines[0][len("images="):]) if lines else None, said

    def test_one_changed_recipe_gives_a_matrix_of_one_and_names_the_others(self):
        self.write("Dockerfile.psql", "FROM other\n")
        self.commit()
        rc, images, said = self.run_plan("--base", self.first)
        self.assertEqual((rc, images), (0, ["psql"]))
        for text in (said, self.summary):
            self.assertIn("psql: judged (Dockerfile.psql)", text)
            self.assertIn("grafana: NOT judged: none of its files changed", text)

    def test_a_pull_request_merge_commit_is_compared_with_its_first_parent(self):
        self.git("checkout", "-q", "-b", "topic")
        self.write("Dockerfile.psql", "FROM other\n")
        self.commit()
        self.git("checkout", "-q", "main")
        self.write("Dockerfile.valkey", "FROM moved-on-main\n")
        self.commit()
        self.git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        self.assertEqual(self.run_plan("--base", "HEAD^1")[1], ["psql"])

    def test_a_workflow_change_judges_the_canary_but_a_new_buildkit_judges_every_image(self):
        workflow = "env:\n  BUILDKIT_IMAGE: example/buildkit:{}\njobs: {}\n"
        self.write(".github/workflows/images.yml", workflow.format("v1", "one"))
        first = self.commit()
        self.write(".github/workflows/images.yml", workflow.format("v1", "two"))
        second = self.commit()
        self.assertEqual(self.run_plan("--base", first)[1], ["psql"])
        self.write(".github/workflows/images.yml", workflow.format("v2", "two"))
        third = self.commit()
        rc, images, said = self.run_plan("--base", second)
        self.assertEqual(images, ALL)
        self.assertIn(plan_images.BUILDKIT_CHANGED, said)
        self.git("rm", "-q", ".github/workflows/images.yml")
        self.commit()
        self.assertEqual(self.run_plan("--base", third)[1], ALL)

    def test_a_renamed_file_counts_as_both_names(self):
        self.git("mv", "Dockerfile.psql", "Dockerfile.stray")
        second = self.commit()
        self.assertEqual(self.run_plan("--base", self.first)[1], ALL)
        # Moved to a place that judges nothing: the old name must still judge its image.
        os.mkdir(os.path.join(self.dir, "tests"))
        self.git("mv", "Dockerfile.valkey", "tests/Dockerfile.valkey")
        self.commit()
        self.assertEqual(self.run_plan("--base", second)[1], ["valkey"])

    def test_a_path_with_a_newline_or_non_ascii_name_is_not_lost(self):
        self.write("patches/caf\u00e9\nREADME.md", "x")
        self.commit()
        self.assertEqual(self.run_plan("--base", self.first)[1], ALL)

    def test_a_readme_change_judges_nothing_and_says_so(self):
        self.write("README.md", "y\n")
        self.commit()
        rc, images, said = self.run_plan("--base", self.first)
        self.assertEqual((rc, images), (0, []))
        self.assertEqual(said.count("NOT judged"), 6)

    def test_a_base_that_cannot_be_read_judges_every_image(self):
        for base in ("0" * 40, "no-such-ref", "", "--output=x"):
            with self.subTest(base=base):
                rc, images, said = self.run_plan(f"--base={base}")
                self.assertEqual((rc, images), (0, ALL))
                self.assertIn("cannot be compared", said)

    def test_a_deleted_recipe_is_reported(self):
        self.git("rm", "-q", "images/valkey.env", "Dockerfile.valkey")
        self.commit()
        rc, images, said = self.run_plan("--base", self.first)
        self.assertEqual((rc, images), (0, []))
        self.assertIn("valkey: removed, nothing to build", said)

    def test_no_definitions_is_an_error_not_an_empty_plan(self):
        self.git("rm", "-q", "-r", "images")
        self.commit()
        rc, images, said = self.run_plan("--base", self.first)
        self.assertEqual((rc, images), (2, None))
        self.assertIn("::error", said)

    def test_a_push_also_judges_an_image_whose_tag_is_not_published(self):
        asked = []

        def published(ref):
            asked.append(ref)
            return "valkey" not in ref

        self.write("Dockerfile.psql", "FROM other\n")
        self.commit()
        rc, images, said = self.run_plan("--base", self.first, "--unpublished", published=published)
        self.assertEqual((rc, images), (0, ["psql", "valkey"]))
        self.assertIn("valkey: judged (ghcr.io/example/valkey:v1-fc1 is not published)", said)
        self.assertIn("ghcr.io/example/grafana:v1-fc1", asked)


class JudgeTest(unittest.TestCase):
    def judge(self, images, unit="success", plan="success", work="success"):
        needs = {"unit": {"result": unit}, "plan": {"result": plan, "outputs": {"images": images}},
                 "verify": {"result": work}}
        return quiet(judge.main, ["--work", "verify"], needs=json.dumps(needs), names=ALL)

    def test_it_names_what_was_judged_and_what_was_not(self):
        rc, said = self.judge('["psql","grafana"]')
        self.assertEqual(rc, 0, said)
        self.assertIn("Judged, and passed: grafana, psql", said)
        self.assertIn("Not judged, no file of theirs changed: node-npm, tailscale, valkey, victoria-traces", said)

    def test_nothing_to_judge_passes_only_with_an_empty_plan(self):
        rc, said = self.judge("[]", work="skipped")
        self.assertEqual(rc, 0)
        self.assertIn("Judged: no image", said)

    def test_everything_else_fails(self):
        for case in ({"images": '["psql"]', "work": "skipped"}, {"images": '["psql"]', "work": "failure"},
                     {"images": '["psql"]', "work": "cancelled"}, {"images": "[]", "work": "failure"},
                     {"images": "[]", "unit": "failure", "work": "skipped"},
                     {"images": "", "plan": "failure", "work": "skipped"},
                     {"images": '["psql"]', "plan": "failure", "work": "success"},
                     {"images": "", "work": "skipped"}, {"images": None, "work": "skipped"},
                     {"images": "[", "work": "skipped"},
                     {"images": '"psql"', "work": "success"}, {"images": '["stranger"]', "work": "success"}):
            with self.subTest(**case):
                rc, said = self.judge(**case)
                self.assertEqual(rc, 1, said)
                self.assertIn("::error", said)

    def test_needs_that_cannot_be_read_fail(self):
        for needs in ("", "[]", "{}"):
            with self.subTest(needs=needs):
                self.assertEqual(quiet(judge.main, ["--work", "verify"], needs=needs, names=ALL)[0], 1)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, ".github", "workflows", "images.yml"), encoding="utf-8") as fh:
            self.text = fh.read()
        parts = re.split(r"(?m)^  (\w+):\n", self.text.split("\njobs:\n", 1)[1])
        self.jobs = dict(zip(parts[1::2], parts[2::2]))

    def test_both_matrices_are_the_plan_and_no_list_is_written_by_hand(self):
        for job in ("verify", "publish"):
            with self.subTest(job=job):
                self.assertIn("app: ${{ fromJSON(needs.plan.outputs.images) }}", self.jobs[job])
                self.assertIn("needs: [unit, plan]", self.jobs[job])
                self.assertIn("needs.plan.outputs.images != '[]'", self.jobs[job])
        self.assertNotRegex(self.text, r"app: \[")

    def test_the_judged_check_always_runs_after_everything(self):
        job = self.jobs["judged"]
        self.assertIn("name: images judged", job)
        self.assertIn("if: always()", job)
        self.assertIn("needs: [unit, plan, verify, publish]", job)
        self.assertIn("NEEDS: ${{ toJSON(needs) }}", job)
        self.assertIn("scripts/judge.py --work", job)

    def test_every_judged_image_is_built_scanned_and_smoked_in_that_order(self):
        # A workflow change judges only a canary, so the steps every image gets are pinned here.
        steps = ['run: scripts/build.sh "$APP" archive "$RUNNER_TEMP/$APP.tar"',
                 'run: scripts/scan.sh "$APP" "$RUNNER_TEMP/$APP.tar" "$RUNNER_TEMP/scan-$APP"',
                 'run: scripts/smoke.sh "$APP" "$RUNNER_TEMP/$APP.tar"']
        for job, want in (("verify", steps),
                          ("publish", steps + ['run: scripts/build.sh "$APP" push "$RUNNER_TEMP/$APP.tar"'])):
            with self.subTest(job=job):
                self.assertEqual(re.findall(r"(?m)^\s+(run: .*)$", self.jobs[job]), want)
                self.assertEqual(len(re.findall(r"(?m)^\s+if:", self.jobs[job])), 1)  # the job's own, on no step

    def test_nothing_may_fail_quietly(self):
        self.assertNotIn("continue-on-error", self.text)
        self.assertNotIn("|| true", self.text)
        self.assertNotRegex(self.text, r"(?m)^\s+paths(-ignore)?:")

    def test_the_plan_sees_the_history_it_compares(self):
        self.assertIn("fetch-depth: 0", self.jobs["plan"])
        self.assertIn("'HEAD^1' || github.event.before", self.jobs["plan"])
        self.assertIn("--unpublished", self.jobs["plan"])


if __name__ == "__main__":
    unittest.main()
