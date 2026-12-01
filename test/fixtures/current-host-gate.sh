#!/usr/bin/env bash
# Explicit Linux gate; never substitutes the repository SDK CLI for the host.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
root=$(mktemp -d /tmp/clankers-current-host.XXXXXXXX)
trap 'rm -rf -- "$root"' EXIT
# Choose the test driver, not the host. Both paths pack the same commit.
driver=current-host-pty.py
probe=current-host-probe.mjs
mounted_probe=probe.mjs
if [[ ${1:-} == --multi ]]; then
  driver=current-host-multi-pty.py
  probe=current-host-multi-probe.mjs
  mounted_probe=multi-probe.mjs
  shift
fi
case "${1:-}" in
  '') commit=$(git rev-parse HEAD)
      mkdir "$root/source"
      git archive "$commit" | tar -xf - -C "$root/source"
      cd "$root/source" ;;
  --working-tree) commit=working-tree ;;
  *) echo 'Usage: npm run gate:current-host [-- --working-tree]' >&2; exit 2 ;;
esac
mkdir "$root/package"
archive=$(npm pack --silent --offline --ignore-scripts --pack-destination "$root")
tar -xzf "$root/$archive" -C "$root/package" --strip-components=1
# npm omits the development host peer but installs the distinct worker alias.
# Use the checkout lock only for provisioning; the code exercised is the tarball.
cp package-lock.json "$root/package/"
npm ci --prefix "$root/package" --offline --omit=dev --ignore-scripts --no-audit --no-fund >&2
test ! -e "$root/package/node_modules/@earendil-works/pi-coding-agent"
sha=$(sha256sum "$root/$archive" | cut -d' ' -f1)
# The child sees neither the checkout nor the user's home, config or network.
# The PID namespace dies with its owner, including on timeout/error.
timeout -k 5 200 bwrap --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  --proc /proc --dev /dev --tmpfs /tmp --dir /gate --ro-bind "$root/package" /gate/package \
  --ro-bind "$PWD/test/fixtures/$probe" "/gate/$mounted_probe" \
  --ro-bind "$PWD/test/fixtures/$driver" /gate/driver.py \
  --setenv PATH /usr/bin:/bin --setenv LANG C.UTF-8 --setenv TERM xterm-256color \
  --setenv HOME /tmp/home --setenv PI_OFFLINE 1 --setenv PI_SKIP_VERSION_CHECK 1 \
  --setenv PI_TELEMETRY 0 --chdir /tmp -- /usr/bin/python3 /gate/driver.py "$commit" "$sha"
