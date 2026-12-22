"""The Grafana recipe is at or above the release the cluster requires, and rebuilds Grafana's server from the
public release tag only to move github.com/openfga/openfga to the version that clears the scan gate."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import upstream_watch  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
# fc-infra refuses to apply a Grafana image below this release (viewer APPLY.md, GRAFANA_FLOOR): 13.3.2 fixes
# CVE-2026-107561 and CVE-2026-88960 in the server's own code.
GRAFANA_FLOOR = (13, 3, 2, 0)
# On 2026-12-02 trivy reports CVE-2026-137181 in github.com/openfga/openfga v1.18.3 in upstream's 13.3.2 server,
# fixed in v1.23.0. Grafana's main moved to it in 856bcd8b (#139301); no 13.3 release ships it yet.
PATCH_MODULE, PATCH_FLOOR = "github.com/openfga/openfga", (1, 23, 0, 0)
FIX_COMMIT = "856bcd8b1120ba2044ca9365eda0aad6e30441fc"
# openfga v1.19.0 added Level() to its logger interface; Grafana's main added it to the Zanzana logger in
# a3111f0d (#138663). The patch carries exactly those lines and no other source change.
LOGGER = "pkg/services/authz/zanzana/logger/logger.go"
LEVEL_METHOD = [
    "// Level implements logger.Logger. OpenFGA uses it to skip work that only feeds",
    "// Info or Debug logs; level filtering happens in the wrapped Grafana logger.",
    "func (l *ZanzanaLogger) Level() zapcore.Level {",
    "\treturn zapcore.InfoLevel",
    "}",
    "",
]
PATCHED_FILES = ["go.mod", "go.sum", "go.work.sum", LOGGER]
# Alpine 3.24 packages moved to pinned files. OpenSSL 3.5.10-r0 fixes CVE-2026-107494 and CVE-2026-124709;
# busybox, busybox-binsh and ssl_client (one source package) 1.37.0-r32 fix CVE-2026-140044 (trivy, 2026-12-02).
PACKAGES = {"zlib": "1.4-r0", "libcrypto3": "3.5.10-r0", "libssl3": "3.5.10-r0",
            "busybox": "1.37.0-r32", "busybox-binsh": "1.37.0-r32", "ssl_client": "1.37.0-r32"}
# busybox's post-upgrade script adds a klogd user and group, which upstream's image does not have, and writes the
# day of the build into /etc/shadow (the image would no longer be reproducible); its trigger re-creates the applet
# links, which the same 1.37.0 applet set already has. So the three busybox packages go in with --no-scripts.
LIBS = "/tmp/zlib.apk /tmp/libcrypto3.apk /tmp/libssl3.apk"
BUSYBOX = "/tmp/busybox.apk /tmp/busybox-binsh.apk /tmp/ssl_client.apk"
# FC_REVISIONs already published for v13.3.2; a tag is never overwritten.
PUBLISHED_REVISIONS = ("fc1",)


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def var(name):
    """The Dockerfile ARG prefix of a package: busybox-binsh -> BUSYBOX_BINSH."""
    return name.upper().replace("-", "_")


def patch_files(text):
    """{path: (added lines, removed lines)} of a git diff."""
    files, current = {}, None
    for line in text.splitlines():
        m = re.match(r"^diff --git a/(\S+) b/(\S+)$", line)
        if m:
            current = m.group(2)
            files[current] = ([], [])
        elif current and line.startswith("+") and not line.startswith("+++ "):
            files[current][0].append(line[1:])
        elif current and line.startswith("-") and not line.startswith("--- "):
            files[current][1].append(line[1:])
    return files


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.env = upstream_watch.read_env(os.path.join(ROOT, "images", "grafana.env"))

    def test_the_recipe_is_at_or_above_the_release_the_cluster_requires(self):
        self.assertGreaterEqual(upstream_watch.version(self.env["UPSTREAM_TAG"]), GRAFANA_FLOOR)

    def test_the_pins_name_the_13_3_2_release(self):
        self.assertEqual(self.env["UPSTREAM_TAG"], "v13.3.2")
        self.assertEqual(self.env["UPSTREAM_COMMIT"], "b8e90ef2a99c8629339e7233a7a813456d87c075")
        # The build stamp upstream's 13.3.2 release binary carries (2026-11-19 15:31:59 UTC).
        self.assertEqual(self.env["UPSTREAM_BUILD_STAMP"], "1795102319")
        self.assertRegex(self.env["FC_REVISION"], r"^fc[1-9][0-9]*$")
        self.assertNotIn(self.env["FC_REVISION"], PUBLISHED_REVISIONS)

    def test_the_base_image_is_upstreams_image_of_that_tag_pinned_by_digest(self):
        tag = self.env["UPSTREAM_TAG"][1:]
        self.assertRegex(read("Dockerfile.grafana"),
                         rf"(?m)^ARG GRAFANA_IMAGE=docker\.io/grafana/grafana:{re.escape(tag)}@sha256:[0-9a-f]{{64}}$")

    def test_no_file_names_the_old_release(self):
        for name in ("Dockerfile.grafana", "images/grafana.env", "README.md", "scripts/smoke-grafana.sh"):
            with self.subTest(name=name):
                self.assertNotIn("13.3.1", read(name))


class ServerPatchTest(unittest.TestCase):
    def setUp(self):
        self.env = upstream_watch.read_env(os.path.join(ROOT, "images", "grafana.env"))
        self.files = patch_files(read("patches/grafana-server.patch"))

    def test_the_definition_names_the_patched_module_for_the_watch(self):
        self.assertEqual(self.env["UPSTREAM_PATCH_MODULE"], PATCH_MODULE)
        self.assertGreaterEqual(upstream_watch.version(self.env["UPSTREAM_PATCH_VERSION"]), PATCH_FLOOR)
        self.assertEqual(self.env["UPSTREAM_FIX_COMMIT"], FIX_COMMIT)
        for key in ("UPSTREAM_BUILD_COMMIT", "UPSTREAM_BUILD_BRANCH", "UPSTREAM_FIXED_MODULE", "UPSTREAM_FIXED_VERSION"):
            with self.subTest(key=key):
                self.assertNotIn(key, self.env)
                self.assertNotIn(key, read("Dockerfile.grafana"))
                self.assertNotIn(key, read("scripts/smoke-grafana.sh"))

    def test_the_patch_changes_only_the_module_files_and_the_zanzana_logger(self):
        self.assertEqual(list(self.files), PATCHED_FILES)

    def test_the_patch_moves_the_module_to_the_definitions_version(self):
        added, removed = self.files["go.mod"]
        version = self.env["UPSTREAM_PATCH_VERSION"]
        self.assertEqual([line for line in added if line.startswith(f"\t{PATCH_MODULE} ")],
                         [f"\t{PATCH_MODULE} {version} // @grafana/identity-access-team"])
        self.assertEqual(len([line for line in removed if line.startswith(f"\t{PATCH_MODULE} ")]), 1)
        # Every go.mod change is a require line: a module and its version, nothing else (no replace, no go line).
        for line in added + removed:
            with self.subTest(line=line):
                self.assertRegex(line, r"^\t[\w./~-]+ v\S+( // .*)?$")
        # go.sum only gains lines; nothing upstream verified is dropped.
        self.assertEqual(self.files["go.sum"][1], [])

    def test_the_only_source_change_is_upstreams_level_method(self):
        added, removed = self.files[LOGGER]
        self.assertEqual(added, LEVEL_METHOD)
        self.assertEqual(removed, [])


class ServerBuildTest(unittest.TestCase):
    def setUp(self):
        self.env = upstream_watch.read_env(os.path.join(ROOT, "images", "grafana.env"))
        self.text = read("Dockerfile.grafana")
        self.server = self.text.split("FROM go AS server\n", 1)[1].split("\nFROM ", 1)[0]
        self.rootfs = self.text.split("FROM upstream AS rootfs", 1)[1].split("\nFROM ", 1)[0]

    def test_the_server_is_built_from_the_public_tag_with_the_patch(self):
        for want in ('git -c advice.detachedHead=false clone --quiet --depth 1 --branch "${UPSTREAM_TAG}" '
                     '"${UPSTREAM_REPO}" .',
                     'test "$(git rev-parse HEAD)" = "${UPSTREAM_COMMIT}"',
                     "COPY patches/grafana-server.patch /tmp/deps.patch",
                     "RUN --network=none git apply --check /tmp/deps.patch && git apply /tmp/deps.patch",
                     'test "$(git diff --numstat | tr \'\\t\\n\' \'  \')" = "21 21 go.mod 47 0 go.sum 9 3 go.work.sum '
                     f'6 0 {LOGGER} "',
                     'grep -qxP "\\t${UPSTREAM_PATCH_MODULE} ${UPSTREAM_PATCH_VERSION} // @grafana/identity-access-team" '
                     "go.mod",
                     "RUN go list -deps ./pkg/cmd/grafana >/dev/null",
                     "RUN --network=none GOPROXY=off go build -buildvcs=false -trimpath",
                     "-X main.buildBranch=${UPSTREAM_TAG}-fc-${UPSTREAM_PATCH_MODULE##*/}-${UPSTREAM_PATCH_VERSION}",
                     "-X main.buildstamp=${UPSTREAM_BUILD_STAMP}",
                     "-o /out/grafana ./pkg/cmd/grafana"):
            with self.subTest(want=want):
                self.assertIn(want, self.server)

    def test_the_build_fails_unless_the_server_matches_upstreams_but_for_the_moved_modules(self):
        for want in ("COPY --from=upstream /usr/share/grafana/bin/grafana /tmp/upstream",
                     'test "$(head -n 1 /tmp/buildinfo)" = "/out/grafana: go${GO_VERSION}"',
                     'test "$(head -n 1 /tmp/upstream-buildinfo)" = "/tmp/upstream: go${UPSTREAM_GO_VERSION}"',
                     'grep -qP "^\\tdep\\t${UPSTREAM_PATCH_MODULE}\\t${UPSTREAM_PATCH_VERSION}\\t" /tmp/buildinfo',
                     # the moved modules: go.mod's new requirements and every module version go.sum gains (a
                     # module the server did not link before, such as cel.dev/cel-go, is in go.sum only)
                     "{ git diff -U0 go.mod | grep -oP '^\\+\\t\\K\\S+ \\S+'; "
                     "git diff -U0 go.sum | grep -oP '^\\+\\K\\S+ [^ /]+(?= h1:)'; } | sort -u >/tmp/moved",
                     'test "$(git diff -U0 go.mod | grep -cP \'^\\+\\t\')" = 21',
                     "!(($3 \" \" $4) in ok) { bad = 1 }",
                     'diff <(norm /tmp/upstream-buildinfo) <(norm /tmp/buildinfo)',
                     "test \"$(git status --porcelain --untracked-files=all | tr '\\n' ' ')\" = "
                     f'" M go.mod  M go.sum  M go.work.sum  M {LOGGER} "'):
            with self.subTest(want=want):
                self.assertIn(want, self.server)

    def test_the_rebuilt_server_replaces_upstreams_and_says_so(self):
        self.assertIn("COPY --from=server /out/grafana /tmp/grafana-server", self.rootfs)
        self.assertIn("cat /tmp/grafana-server >/usr/share/grafana/bin/grafana;", self.rootfs)
        self.assertIn('test "$(grafana server -v)" = "Version ${UPSTREAM_TAG#v} (commit: ${UPSTREAM_COMMIT}, '
                      'branch: ${UPSTREAM_TAG}-fc-${UPSTREAM_PATCH_MODULE##*/}-${UPSTREAM_PATCH_VERSION})"', self.rootfs)
        self.assertLess(self.rootfs.index('test "$(grafana --version)"'),
                        self.rootfs.index("cat /tmp/grafana-server"))
        self.assertIn("/tmp/grafana-server", self.rootfs.split("    rm /tmp/vlogs.zip", 1)[1].split("\n", 1)[0])

    def test_the_build_is_told_the_server_pins(self):
        build = read("scripts/build.sh")
        for key in ("UPSTREAM_REPO", "UPSTREAM_COMMIT", "UPSTREAM_BUILD_STAMP", "UPSTREAM_GO_VERSION",
                    "UPSTREAM_PATCH_MODULE", "UPSTREAM_PATCH_VERSION", "UPSTREAM_FIX_COMMIT"):
            with self.subTest(key=key):
                self.assertIn(key, self.env)
                self.assertRegex(build, rf"\b{key}\b")
                self.assertRegex(self.text, rf"\b{key}\b")

    def test_the_labels_name_the_patch_and_the_fix_commit(self):
        for want in ('com.figurecollecting.upstream.patch="${UPSTREAM_PATCH_MODULE} ${UPSTREAM_PATCH_VERSION}"',
                     'com.figurecollecting.upstream.fix-commit="${UPSTREAM_FIX_COMMIT}"'):
            with self.subTest(want=want):
                self.assertIn(want, self.text)

    def test_the_smoke_test_checks_the_running_server(self):
        smoke = read("scripts/smoke-grafana.sh")
        self.assertIn("server ^/b/server: go$GO_VERSION\\$", smoke)
        self.assertIn("server dep[[:space:]]+${UPSTREAM_PATCH_MODULE}[[:space:]]+${UPSTREAM_PATCH_VERSION}[[:space:]]",
                      smoke)
        self.assertIn('branch="${UPSTREAM_TAG}-fc-${UPSTREAM_PATCH_MODULE##*/}-${UPSTREAM_PATCH_VERSION}"', smoke)
        self.assertIn('"Version ${UPSTREAM_TAG#v} (commit: ${UPSTREAM_COMMIT}, branch: ${branch})"', smoke)
        self.assertIn('is "$health" .commit "$UPSTREAM_COMMIT"', smoke)

    def test_every_rebuilt_binary_is_checked_against_the_pinned_go(self):
        go = self.env["GO_VERSION"]
        self.assertRegex(self.text, rf"(?m)^ARG GO_IMAGE=docker\.io/library/golang:{re.escape(go)}@sha256:[0-9a-f]{{64}}$")
        self.assertIn('RUN --network=none test "$(go env GOVERSION)" = "go${GO_VERSION}"', self.text)
        for stage in ("jaeger", "vlogs"):
            with self.subTest(stage=stage):
                body = self.text.split(f"FROM go AS {stage}\n", 1)[1].split("\nFROM ", 1)[0]
                self.assertRegex(body, r"(?m)^ARG .*\bGO_VERSION\b|^    .*\bGO_VERSION\b")
                self.assertIn('test "$(head -n 1 /tmp/buildinfo)" = "/out/backend: go${GO_VERSION}"', body)
        # the rebuilt server's Go is no older than upstream's.
        self.assertGreaterEqual(tuple(int(x) for x in go.split(".")),
                                tuple(int(x) for x in self.env["UPSTREAM_GO_VERSION"].split(".")))


class HardeningTest(unittest.TestCase):
    def test_the_image_defaults_point_every_grafana_com_address_at_loopback(self):
        text = read("Dockerfile.grafana")
        for line in ("GF_GRAFANA_COM_URL=http://127.0.0.1:9 \\", "GF_GRAFANA_COM_API_URL=http://127.0.0.1:9/api \\",
                     "GF_GRAFANA_NET_URL=http://127.0.0.1:9 \\"):
            self.assertIn(f"    {line}\n", text)
        smoke = read("scripts/smoke-grafana.sh")
        self.assertIn("api /api/gnet/plugins", smoke)
        self.assertIn(".grafana_com.api_url http://127.0.0.1:9/api", smoke)

    def test_nothing_time_stamped_is_written_and_the_plugin_trees_are_locked(self):
        text = read("Dockerfile.grafana")
        self.assertIn(f"    apk add --no-network --no-logfile {LIBS}; \\\n", text)
        self.assertIn(f"    apk add --no-network --no-logfile --no-scripts {BUSYBOX}; \\\n", text)
        self.assertEqual(text.count("--no-scripts /tmp/"), 1)
        self.assertEqual(text.count("    apk add "), 2)
        # No account is added: the build fails unless passwd, group and shadow are upstream's.
        self.assertIn('accounts="$(sha256sum /etc/passwd /etc/group /etc/shadow)"', text)
        self.assertIn('test "$(sha256sum /etc/passwd /etc/group /etc/shadow)" = "${accounts}"', text)
        self.assertIn('test "$(sha256sum /var/log/apk.log)" = "${apklog}"', text)
        self.assertNotIn("-o grafana", text)
        self.assertIn("/usr/share/grafana/plugins /usr/share/grafana/data/plugins-bundled ! -type l "
                      "\\( ! -user root -o -perm -0020 -o -perm -0002 \\)", text)

    def test_the_alpine_packages_are_pinned_files_at_the_fixed_versions_and_the_readme_lists_them(self):
        text, readme = read("Dockerfile.grafana"), read("README.md")
        for name, version in PACKAGES.items():
            with self.subTest(package=name):
                v = var(name)
                self.assertRegex(text, rf"(?m)^ARG {v}_APK=https://dl-cdn\.alpinelinux\.org/alpine/v3\.24/main/"
                                       rf"x86_64/{name}-{re.escape(version)}\.apk$")
                self.assertRegex(text, rf"(?m)^ARG {v}_SHA256=sha256:[0-9a-f]{{64}}$")
                self.assertIn(f"ADD --checksum=${{{v}_SHA256}} ${{{v}_APK}} /tmp/{name}.apk", text)
                self.assertIn(f'apk info -v | grep -qx "$(basename "${{{v}_APK}}" .apk)"', text)
                self.assertIn(f"/tmp/{name}.apk", text.split("    rm /tmp/vlogs.zip", 1)[1].split("\n", 1)[0])
                self.assertRegex(readme, rf"(?m)^\| {re.escape(name)}[^|]*\| [^|]+ \| {re.escape(version)} \|$")

    def test_the_three_busybox_packages_come_from_one_build(self):
        text = read("Dockerfile.grafana")
        apk = {name: re.search(rf"(?m)^ARG {var(name)}_APK=\S+/{name}-(\S+)\.apk$", text)
               for name in ("busybox", "busybox-binsh", "ssl_client", "libcrypto3", "libssl3")}
        self.assertTrue(all(apk.values()), apk)
        self.assertEqual(len({apk[n].group(1) for n in ("busybox", "busybox-binsh", "ssl_client")}), 1)
        self.assertEqual(apk["libcrypto3"].group(1), apk["libssl3"].group(1))

    def test_the_grafana_smoke_is_handed_off_and_keeps_the_smoke_prefix(self):
        # scripts/smoke.sh execs smoke-grafana.sh before it names anything, so smoke-grafana.sh must honour
        # SMOKE_PREFIX itself, or a prefixed run (one hold, several smokes) would collide on the default name.
        main = read("scripts/smoke.sh")
        handoff = main.index('[ -z "${SMOKE:-}" ] || exec "$ROOT/scripts/smoke-$SMOKE.sh" "$@"')
        self.assertLess(handoff, main.index('name="${SMOKE_PREFIX:-store-images-smoke}-$app"'))
        self.assertIn('name="${SMOKE_NAME:-${SMOKE_PREFIX:-store-images-smoke}-$app}"',
                      read("scripts/smoke-grafana.sh"))

    def test_cloud_migration_is_off_and_the_smoke_test_asks_the_server(self):
        self.assertIn("    GF_CLOUD_MIGRATION_ENABLED=false \\\n", read("Dockerfile.grafana"))
        smoke = read("scripts/smoke-grafana.sh")
        self.assertIn("\n.cloud_migration.enabled false\n", smoke)
        self.assertIn("api /api/cloudmigration/migration -X POST", smoke)

    def test_every_default_of_ours_is_listed_in_the_readme_and_read_back_by_the_smoke_test(self):
        text = read("Dockerfile.grafana")
        ours = text.split("ENV GF_PATHS_PLUGINS=", 1)[1].split("\nLABEL ", 1)[0]
        names = ["GF_PATHS_PLUGINS"] + re.findall(r"(?m)^    (GF_[A-Z_]+)=", ours)
        self.assertGreaterEqual(len(names), 16, names)
        readme, smoke = read("README.md"), read("scripts/smoke-grafana.sh")
        for name in names:
            with self.subTest(name=name):
                self.assertRegex(readme, rf"`{name}[=`]")
                if name not in ("GF_PATHS_PLUGINS", "GF_PLUGINS_ALLOW_LOADING_UNSIGNED_PLUGINS"):
                    section = next(s for s in ("cloud_migration", "grafana_com", "grafana_net", "analytics", "news",
                                               "plugins", "security", "snapshots", "provisioning")
                                   if name.startswith(f"GF_{s.upper()}_"))
                    key = name[len(section) + 4:].lower()
                    self.assertRegex(smoke, rf"(?m)^\.{section}\.{key} \S+$")

    def test_git_sync_is_off_so_the_server_cannot_dial_a_repository_host_and_file_provisioning_stays(self):
        self.assertIn("    GF_PROVISIONING_ENABLED=false \\\n", read("Dockerfile.grafana"))
        smoke = read("scripts/smoke-grafana.sh")
        self.assertIn("\n.provisioning.enabled false\n", smoke)
        self.assertIn("apis/provisioning.grafana.app/", smoke)
        readme = read("README.md")
        self.assertIn("`[provisioning] enabled`", readme)
        self.assertNotIn("provisioned Git repositories reach the hosts", readme)

    def test_nothing_outside_the_data_log_and_temp_paths_is_writable_by_the_grafana_user(self):
        text = read("Dockerfile.grafana")
        rootfs = text.split("FROM upstream AS rootfs", 1)[1].split("\nFROM ", 1)[0]
        self.assertIn("chmod 0755 /run.sh", rootfs)
        guard = ("find / -xdev \\( -path /proc -o -path /sys -o -path /dev -o -path /tmp -o -path /var/tmp "
                 "-o -path /var/lib/grafana -o -path /var/log/grafana \\) -prune "
                 "-o ! -type l \\( -user 472 -o -group 0 -perm -0020 -o -perm -0002 \\) -print")
        self.assertIn(f'test -z "$({guard})"', rootfs)
        smoke = read("scripts/smoke-grafana.sh")
        self.assertIn("check writable ", smoke)
        self.assertIn("check entrypoint ", smoke)
        self.assertIn("readOnlyRootFilesystem", read("README.md"))

    def test_the_readme_says_the_server_is_rebuilt_and_when_to_drop_the_rebuild(self):
        readme = " ".join(read("README.md").split())
        section = readme.split("## Grafana", 1)[1].split("## Tailscale", 1)[0]
        for needle in (f"`{PATCH_MODULE}`", "v1.23.0", "CVE-2026-137181", "patches/grafana-server.patch",
                       "a3111f0d", "856bcd8b", "| Grafana server | release build bd75498687 (tag v13.3.2, b8e90ef2a9):"):
            with self.subTest(needle=needle):
                self.assertIn(needle, section)
        self.assertNotIn("upstream's binary, unchanged", section)

    def test_the_readme_says_the_rebuilt_server_is_the_public_tag_with_both_security_patches(self):
        readme = " ".join(read("README.md").split())
        limits = readme.split("## Grafana", 1)[1].split("## Tailscale", 1)[0].split("Known limits:", 1)[1]
        for needle in ("both security patches", "#138361", "#138800", "`com.figurecollecting.upstream.commit`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, limits)
        # The tag's build waits for the seeder lock; the start failure of upstream's private build is gone.
        self.assertNotIn("each start in the next 2 minutes exits", limits)

    def test_the_header_does_not_call_upstreams_grafana_files_root_owned(self):
        header = " ".join(line.lstrip("# ") for line in read("Dockerfile.grafana").split("\nARG ", 1)[0].splitlines())
        self.assertNotIn("everything else outside the data, log and temp paths root-owned", header)
        self.assertIn("1000:1000", header)


if __name__ == "__main__":
    unittest.main()
