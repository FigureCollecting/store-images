set -eu
tree() { (cd "$1" && find . \( -type f -o -type l \) ! -name .package-lock.json | LC_ALL=C sort | while read -r f; do
  if [ -L "$f" ]; then echo "$f -> $(readlink "$f")"; else echo "$f $(stat -c %a "$f") $(sha256sum <"$f")"; fi; done | sha256sum); }
echo "tar $(node -p 'require("/usr/local/lib/node_modules/npm/node_modules/tar/package.json").version')"
echo "npm $(npm --version)"
# As the init container does: a clean prefix, no dev dependencies, scoped and unscoped packages with many files and binaries.
npm install --prefix /tmp/plugins --no-audit --no-fund --omit=dev --loglevel=error express@4.21.2 typescript@5.6.3 @babel/core@7.26.0 esbuild@0.24.0 sharp@0.33.5
echo "installed $(find /tmp/plugins -type f | wc -l) files, tree $(tree /tmp/plugins/node_modules)"
/tmp/plugins/node_modules/.bin/tsc --version
/tmp/plugins/node_modules/.bin/esbuild --version
# Pack a package with an executable, a long path and a non-ASCII name; install the tarball offline.
mkdir -p /tmp/p/bin "/tmp/p/$(printf 'd%.0s' $(seq 1 90))/$(printf 'e%.0s' $(seq 1 90))"
cd /tmp/p
printf '#!/usr/bin/env node\nconsole.log("bin ok")\n' >bin/x.js; chmod 755 bin/x.js
echo long >"$(printf 'd%.0s' $(seq 1 90))/$(printf 'e%.0s' $(seq 1 90))/f.txt"; echo u >"caf$(printf '\303\251').txt"
printf '{"name":"p","version":"1.0.0","bin":{"x":"bin/x.js"}}' >package.json
npm pack --silent
echo "packed $(gzip -dc p-1.0.0.tgz | /bin/tar -tf - | LC_ALL=C sort | sha256sum)"
npm install --prefix /tmp/q --offline --no-audit --no-fund --loglevel=error ./p-1.0.0.tgz
echo "offline tree $(tree /tmp/q/node_modules/p)"
/tmp/q/node_modules/.bin/x
# npm ci from the lock file and the cache, and a damaged tarball, which must be refused.
cd /tmp/plugins && rm -rf node_modules && npm ci --offline --no-audit --no-fund --loglevel=error >/dev/null && echo "ci tree $(tree node_modules)"
cd /tmp && head -c 200 p/p-1.0.0.tgz >bad.tgz
if npm install --prefix /tmp/r --offline --no-audit --no-fund --loglevel=silent ./bad.tgz >/dev/null 2>&1; then echo "damaged tarball ACCEPTED"; else echo "damaged tarball refused"; fi
npm diff --diff=p@file:/tmp/p/p-1.0.0.tgz --diff=p@file:/tmp/p/p-1.0.0.tgz >/dev/null 2>&1 && echo "npm diff ran" || echo "npm diff failed"
