#!/usr/bin/env bash
# Optional, Linux-only. The payload is the tarball, never a checkout SDK CLI.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
root=$(mktemp -d /tmp/clankers-current-host-coding.XXXXXXXX)
trap 'rm -rf -- "$root"' EXIT
case "${1:-}" in
  '') commit=$(git rev-parse HEAD); mkdir "$root/source"; git archive "$commit" | tar -xf - -C "$root/source"; cd "$root/source";;
  --working-tree) commit=working-tree;;
  *) echo 'Usage: bash test/fixtures/current-host-coding-gate.sh [--working-tree]' >&2; exit 2;;
esac
fixtures=$PWD/test/fixtures
for helper in adapt run writes; do
  test -f "$fixtures/current-host-coding-$helper.py" || { echo "Missing coding gate fixture in $commit: $helper" >&2; exit 1; }
done
archive=$(npm pack --silent --offline --ignore-scripts --pack-destination "$root")
mkdir "$root/package"; tar -xzf "$root/$archive" -C "$root/package" --strip-components=1
cp package-lock.json "$root/package/"
npm ci --prefix "$root/package" --offline --omit=dev --ignore-scripts --no-audit --no-fund >&2
test ! -e "$root/package/node_modules/@earendil-works/pi-coding-agent"
# Adapt only the historical test drivers. No transforms of package sources.
mkdir -p "$root/package/test/fixtures"
cp test/fixtures/{workflow-recovery-host-fixture.ts,workflow-recovery-host-pty.py,workflow-recovery-sdk-acceptance.mjs,host-fixture-safety.mjs} "$root/package/test/fixtures/"
cp "$fixtures/current-host-coding-writes.py" "$root/package/test/fixtures/project_writes.py"
python3 "$fixtures/current-host-coding-adapt.py" "$root/package/test/fixtures"
sha=$(sha256sum "$root/$archive" | cut -d' ' -f1)
timeout -k 5 330 bwrap --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  --proc /proc --dev /dev --tmpfs /tmp --dir /gate --ro-bind "$root/package" /gate/package \
  --ro-bind "$fixtures/current-host-coding-run.py" /gate/run.py \
  --setenv PATH /usr/bin:/bin --setenv LANG C.UTF-8 --setenv TERM xterm-256color \
  --setenv HOME /tmp/home --setenv PI_OFFLINE 1 --setenv PI_SKIP_VERSION_CHECK 1 \
  --setenv PI_TELEMETRY 0 --chdir /tmp -- /usr/bin/python3 /gate/run.py "$commit" "$sha"
