"""The Grafana recipe is at or above the release the cluster requires, and uses upstream's server unchanged
only while that server carries the module fix the earlier builds had to patch in."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import upstream_watch  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
# 13.3.4 fixes seven CVEs in the server's own code and 13.3.3 two more (upstream's changelog), and is the first 13.3
# release whose server passes the scan gate.
GRAFANA_FLOOR = (13, 3, 4, 0)
# github.com/openfga/openfga v1.18.3 is what the scan gate reported in upstream's 13.3.2 server (CVE-2026-137181).
FIXED_MODULE, FIXED_FLOOR = "github.com/openfga/openfga", (1, 23, 0, 0)
# CVE-2026-97044 is in the Go standard library (fixed in 1.27.5) and in golang.org/x/net itself (fixed in v0.64.0).
GO_FLOOR, XNET_FLOOR = (1, 27, 5), (0, 64, 0, 0)
# Alpine 3.24 packages moved to pinned files at the versions that clear the scan gate on 2026-12-22.
PACKAGES = {"zlib": "1.4-r0", "libcrypto3": "3.5.10-r0", "libssl3": "3.5.10-r0",
            "busybox": "1.37.0-r35", "busybox-binsh": "1.37.0-r35", "ssl_client": "1.37.0-r35"}
# busybox's post-upgrade script adds a klogd user and group, which upstream's image does not have, and writes the
# day of the build into /etc/shadow (the image would no longer be reproducible); its trigger re-creates the applet
# links, which the same 1.37.0 applet set already has. So the three busybox packages go in with --no-scripts.
LIBS = "/tmp/zlib.apk /tmp/libcrypto3.apk /tmp/libssl3.apk"
BUSYBOX = "/tmp/busybox.apk /tmp/busybox-binsh.apk /tmp/ssl_client.apk"


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def var(name):
    """The Dockerfile ARG prefix of a package: busybox-binsh -> BUSYBOX_BINSH."""
    return name.upper().replace("-", "_")


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.env = upstream_watch.read_env(os.path.join(ROOT, "images", "grafana.env"))

    def test_the_recipe_is_at_or_above_the_release_the_cluster_requires(self):
        self.assertGreaterEqual(upstream_watch.version(self.env["UPSTREAM_TAG"]), GRAFANA_FLOOR)

    def test_the_pins_name_the_13_3_4_release(self):
        self.assertEqual(self.env["UPSTREAM_TAG"], "v13.3.4")
        self.assertEqual(self.env["UPSTREAM_COMMIT"], "e0196caa3523763c2951049ad9ee5fe74c2bae7e")
        self.assertEqual(self.env["UPSTREAM_BUILD_COMMIT"], "faf95479d8779f7196768d21511b7a39990f5d83")
        self.assertEqual(self.env["UPSTREAM_BUILD_BRANCH"], "release-13.3.4#patched")
        self.assertEqual(self.env["FC_REVISION"], "fc1")

    def test_the_base_image_is_upstreams_image_of_that_tag_pinned_by_digest(self):
        tag = self.env["UPSTREAM_TAG"][1:]
        self.assertRegex(read("Dockerfile.grafana"),
                         rf"(?m)^ARG GRAFANA_IMAGE=docker\.io/grafana/grafana:{re.escape(tag)}@sha256:[0-9a-f]{{64}}$")

    def test_no_file_names_the_old_release(self):
        for name in ("Dockerfile.grafana", "images/grafana.env", "README.md", "scripts/smoke-grafana.sh"):
            with self.subTest(name=name):
                self.assertNotIn("13.3.1", read(name))
        for name in ("Dockerfile.grafana", "images/grafana.env", "scripts/smoke-grafana.sh"):
            with self.subTest(name=name):
                self.assertNotIn("13.3.2", read(name))


class UpstreamServerTest(unittest.TestCase):
    def setUp(self):
        self.env = upstream_watch.read_env(os.path.join(ROOT, "images", "grafana.env"))
        self.module = self.env.get("UPSTREAM_FIXED_MODULE", "")
        self.version = self.env.get("UPSTREAM_FIXED_VERSION", "")

    def test_the_server_rebuild_and_its_patch_are_gone(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "patches", "grafana-server.patch")))
        text = read("Dockerfile.grafana")
        self.assertNotIn("grafana-server.patch", text)
        self.assertNotIn("/tmp/grafana-server", text)
        self.assertNotIn("/usr/share/grafana/bin/grafana;", text)
        for key in ("UPSTREAM_PATCH_MODULE", "UPSTREAM_PATCH_VERSION", "UPSTREAM_FIX_COMMIT", "UPSTREAM_BUILD_STAMP"):
            with self.subTest(key=key):
                self.assertNotIn(key, self.env)
                self.assertNotIn(key, text)

    def test_the_fixed_module_is_at_or_above_the_version_that_cleared_the_scan(self):
        self.assertEqual(self.module, FIXED_MODULE)
        self.assertGreaterEqual(upstream_watch.version(self.version), FIXED_FLOOR)

    def test_the_build_refuses_an_upstream_server_without_the_fix_or_of_another_build(self):
        text = read("Dockerfile.grafana")
        stage = text.split("FROM go AS server\n", 1)[1].split("\nFROM ", 1)[0]
        self.assertIn("COPY --from=upstream /usr/share/grafana/bin/grafana /tmp/upstream", stage)
        self.assertIn('test "$(head -n 1 /tmp/buildinfo)" = "/tmp/upstream: go${UPSTREAM_GO_VERSION}"', stage)
        self.assertIn('grep -cP "^\\tdep\\t${UPSTREAM_FIXED_MODULE}\\t${UPSTREAM_FIXED_VERSION}\\t" /tmp/buildinfo '
                      '| grep -qx 1', stage)
        self.assertIn('grep -qxP "\\tpath\\tgithub.com/grafana/grafana/pkg/cmd/grafana" /tmp/buildinfo', stage)
        self.assertIn("COPY --from=server /tmp/buildinfo /tmp/server-buildinfo", text)
        rootfs = text.split("FROM upstream AS rootfs", 1)[1].split("\nFROM ", 1)[0]
        self.assertIn('test "$(grafana server -v)" = "Version ${UPSTREAM_TAG#v} (commit: ${UPSTREAM_BUILD_COMMIT}, '
                      'branch: ${UPSTREAM_BUILD_BRANCH})"', rootfs)
        self.assertIn("/tmp/server-buildinfo", rootfs.split("    rm /tmp/vlogs.zip", 1)[1].split("\n", 1)[0])

    def test_the_build_is_told_the_server_pins(self):
        build = read("scripts/build.sh")
        for key in ("UPSTREAM_COMMIT", "UPSTREAM_BUILD_COMMIT", "UPSTREAM_BUILD_BRANCH", "UPSTREAM_GO_VERSION",
                    "UPSTREAM_FIXED_MODULE", "UPSTREAM_FIXED_VERSION"):
            with self.subTest(key=key):
                self.assertIn(key, self.env)
                self.assertRegex(build, rf"\b{key}\b")

    def test_the_smoke_test_checks_the_running_server(self):
        smoke = read("scripts/smoke-grafana.sh")
        self.assertIn("server ^/b/server: go$UPSTREAM_GO_VERSION\\$", smoke)
        self.assertIn("server dep[[:space:]]+${UPSTREAM_FIXED_MODULE}[[:space:]]+${UPSTREAM_FIXED_VERSION}[[:space:]]",
                      smoke)
        self.assertIn('"Version ${UPSTREAM_TAG#v} (commit: ${UPSTREAM_BUILD_COMMIT}, branch: ${UPSTREAM_BUILD_BRANCH})"',
                      smoke)
        self.assertIn('is "$health" .commit "$UPSTREAM_BUILD_COMMIT"', smoke)
        self.assertNotIn("UPSTREAM_PATCH", smoke)

    def test_every_rebuilt_binary_is_checked_against_the_pinned_go(self):
        text = read("Dockerfile.grafana")
        go = self.env["GO_VERSION"]
        self.assertRegex(text, rf"(?m)^ARG GO_IMAGE=docker\.io/library/golang:{re.escape(go)}@sha256:[0-9a-f]{{64}}$")
        self.assertIn('RUN --network=none test "$(go env GOVERSION)" = "go${GO_VERSION}"', text)
        for stage in ("jaeger", "vlogs"):
            with self.subTest(stage=stage):
                body = text.split(f"FROM go AS {stage}\n", 1)[1].split("\nFROM ", 1)[0]
                self.assertRegex(body, r"(?m)^ARG .*\bGO_VERSION\b|^    .*\bGO_VERSION\b")
                self.assertIn('test "$(head -n 1 /tmp/buildinfo)" = "/out/backend: go${GO_VERSION}"', body)
        # upstream's server is not rebuilt, so its Go must be no older than the one the backends get.
        self.assertGreaterEqual(tuple(int(x) for x in self.env["UPSTREAM_GO_VERSION"].split(".")),
                                tuple(int(x) for x in go.split(".")))
        self.assertGreaterEqual(tuple(int(x) for x in go.split(".")), GO_FLOOR)

    def test_both_backends_move_x_net_and_what_it_requires_and_nothing_else(self):
        version = self.env["XNET_VERSION"]
        self.assertGreaterEqual(upstream_watch.version(version), XNET_FLOOR)
        text = read("Dockerfile.grafana")
        required = ["golang.org/x/net", "golang.org/x/sys", "golang.org/x/text"]
        for stage, want, counts in (("jaeger", required, "3 3 go.mod 6 6 go.sum "),
                                    ("vlogs", ["github.com/klauspost/compress", *required], "4 4 go.mod 8 8 go.sum ")):
            with self.subTest(stage=stage):
                patch = read(f"patches/grafana-{stage}.patch")
                self.assertEqual(re.findall(r"(?m)^\+\+\+ b/(\S+)$", patch), ["go.mod", "go.sum"])
                gomod = patch.split("diff --git a/go.sum", 1)[0]
                moved = re.findall(r"(?m)^\+\t(\S+) (v\S+)", gomod)
                self.assertEqual([m for m, _ in moved], want)
                self.assertEqual([m for m, _ in re.findall(r"(?m)^-\t(\S+) (v\S+)", gomod)], want)
                self.assertEqual(dict(moved)["golang.org/x/net"], version)
                body = text.split(f"FROM go AS {stage}\n", 1)[1].split("\nFROM ", 1)[0]
                self.assertIn(f'test "$(git diff --numstat | tr \'\\t\\n\' \'  \')" = "{counts}"', body)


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

    def test_the_readme_says_the_server_is_upstreams_and_what_the_build_checks(self):
        readme = " ".join(read("README.md").split())
        env = upstream_watch.read_env(os.path.join(ROOT, "images", "grafana.env"))
        self.assertIn("UPSTREAM_FIXED_MODULE", env)
        self.assertIn(f"`{env['UPSTREAM_FIXED_MODULE']}` {env['UPSTREAM_FIXED_VERSION']}", readme)
        self.assertIn("upstream's binary, unchanged", readme)
        self.assertNotIn("Drop the server rebuild", readme)

    def test_the_readme_says_upstreams_server_is_a_private_build(self):
        readme = " ".join(read("README.md").split())
        self.assertIn("| Grafana server | release build faf95479d8 (tag v13.3.4, e0196caa35):", readme)
        limits = readme.split("## Grafana", 1)[1].split("## Tailscale", 1)[0].split("Known limits:", 1)[1]
        for needle in ("a private branch", "`com.figurecollecting.upstream.commit`", "#138361", "#138800"):
            with self.subTest(needle=needle):
                self.assertIn(needle, limits)
        # 13.3.4 waits for the seeder lock of a killed start; the start failure of 13.3.2 is gone.
        self.assertNotIn("each start in the next 2 minutes exits", limits)

    def test_the_header_does_not_call_upstreams_grafana_files_root_owned(self):
        header = " ".join(line.lstrip("# ") for line in read("Dockerfile.grafana").split("\nARG ", 1)[0].splitlines())
        self.assertNotIn("everything else outside the data, log and temp paths root-owned", header)
        self.assertIn("1000:1000", header)


if __name__ == "__main__":
    unittest.main()
