"""Author-only Linux replay. From pi-clankers, with a fresh parent grant:
python3 test/fixtures/stage9-restore-reviewed.py --parent-approved CURRENT_TAGGED_COMMIT
Requires local ~/git/pi release objects, public npm, modern Node and bwrap.
Keeps evidence outside the checkout. Nonzero if either wrapper fails any mode.
"""
import hashlib
import json
from pathlib import Path
import re
import subprocess as sp
import sys
import tempfile
import urllib.request

OLD = '48a40809485bb1009d1da197ffb18fa6cbcc8308'
HOST = '7c10bd4337495ee613f2224843ecdf349b80d1df'
SDK = 'a13d35a742c6ef8462812a28fbe1d8c8b7431c32'
BASE = '/home/marcm/git/pi-zerg-swarm'
C = BASE + '/.agents/stage9/isolation/release-v1.1.21-qolgn2mi'
H = '/home/marcm/.pi/agent/install/releases/1.0.4/node_modules'
PKG = '/@earendil-works/pi-coding-agent'
MAN = '.release-candidate-manifest.json'
PIN = '2e9ea3e178365b12af84ba2ae2ee191d5b28609546af7746641f06a8ab8e354a'
FIX = 'test/fixtures/'
TEST = 'test/stage9-integration.test.ts'
WRAPPER = [TEST, 'package.json'] + [FIX + 'stage9-activity-' + suffix for suffix in
                                  ('host-fixture.ts', 'sdk-acceptance.mjs', 'host-pty.py')]
REG = 'https://registry.npmjs.org/'


def need(condition, why):
    if not condition:
        raise ValueError(why)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(*args, repo='.'):
    return sp.check_output(['git', '--no-replace-objects', '-C', repo, *args])


def blob(commit, path, repo='.'):
    return git('cat-file', 'blob', commit + ':' + path, repo=repo)


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def restore(w):
    roots = json.loads(blob(OLD, 'package.json'))['files'] + ['package.json', 'package-lock.json',
        'test/activity.test.ts', 'test/workflow-activity.test.ts', 'test/management-shortcut-catalog.test.ts',
        'test/ui/preferences.test.ts', 'test/ui/management-shortcut.test.ts', 'test/ui/background-activity.test.ts',
        'test/ui/background-activity-performance.test.ts']
    rows = []
    for name in sorted(git('ls-tree', '-r', '--name-only', OLD, '--', *roots).decode().splitlines()):
        data = blob(OLD, name)
        rows.append(dict(path=name, sha256=digest(data)))
        put(w/'candidate'/name, data)
    manifest = dict(version=1, root=C, files=rows, purpose='corrected exact runtime candidate v2; no execution authority',
                    previousManifestSha256='b15006f76e4dbf0043116e355a6cb96e73c4b27874849ebbca8487ddae0cfff5')
    data = (json.dumps(manifest, indent=2) + '\n').encode()
    need(len(rows) == 61 and digest(data) == PIN, 'Incorrect candidate or manifest')
    put(w/'candidate'/MAN, data)
    (w/'candidate/node_modules').mkdir()
    # The reviewed parent directory is distinct from the candidate and wrapper.
    reviewed = [FIX + 'host-fixture-safety.mjs', FIX + 'fixture-safety.mjs']
    for name in reviewed + [p for p in WRAPPER if p.startswith(FIX)]:
        put(w/'guards'/Path(name).name, blob(OLD, name))


def provision(w, lane, repo, commit, prefix, version, publisher, sri_pin):
    dest = w/lane
    put(dest/'package.json', blob(commit, prefix + 'package.json', repo))
    lock = json.loads(blob(commit, prefix + 'package-lock.json', repo))
    # Some same-release first-party tarballs had no SRI at lock creation.
    # Fill *only* those fields; pin the complete supplemental SRI map as well.
    extra = {}
    for key, row in lock['packages'].items():
        if not key:
            continue
        need(row['resolved'].startswith(REG), 'Non-public registry dependency')
        if not row.get('integrity'):
            name = key.rsplit('node_modules/', 1)[-1]
            need(name.startswith('@earendil-works/') and row['version'] == version, key)
            with urllib.request.urlopen(REG + name + '/' + version, timeout=30) as response:
                release = json.load(response)
            need(release['gitHead'] == publisher and release['dist']['tarball'] == row['resolved'], key)
            extra[key] = row['integrity'] = release['dist']['integrity']
    need(digest(json.dumps(extra, sort_keys=True).encode()) == sri_pin, 'Release integrity set changed')
    put(dest/'package-lock.json', json.dumps(lock, indent=2).encode())
    sp.run(['/usr/bin/npm', 'ci', '--ignore-scripts', '--no-audit', '--no-fund', '--registry=' + REG],
           cwd=dest, env={'PATH': '/usr/bin', 'HOME': str(w/'npm-home'), 'NPM_CONFIG_USERCONFIG': '/dev/null'}, check=True)


def run_mode(w, lane, mode):
    temp = (w/(lane + '-' + mode)); temp.mkdir(mode=0o700)
    env = {'HOME': '/tmp/home', 'LANG': 'C.UTF-8', 'PATH': '/usr/bin:/bin'}
    prefix = ('ZERG' if lane == 'original' else 'CLANKERS') + '_BACKGROUND_ACTIVITY_'
    for k, v in dict(ACCEPTANCE='parent-approved', CANDIDATE_ROOT=C, MANIFEST=C+'/'+MAN,
                     GUARDS_ROOT=BASE+'/test/fixtures', SDK_ROOT=BASE+'/node_modules'+PKG, HOST_ROOT=H+PKG).items():
        env[prefix+k] = v
    cmd = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--ro-bind', '/usr', '/usr',
           '--tmpfs', '/usr/local', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
           '--symlink', 'usr/bin', '/bin', '--proc', '/proc', '--dev', '/dev', '--bind', str(temp), '/tmp', '--dir', '/tmp/home']
    for src, dst in [('/etc/passwd', '/etc/passwd'), ('/etc/group', '/etc/group'), (w/lane, '/wrapper'),
                     (w/'sdk/node_modules', BASE+'/node_modules'), (w/'host/node_modules', H),
                     (w/'guards', BASE+'/test/fixtures'), (w/'candidate', C), (w/'sdk/node_modules', C+'/node_modules')]:
        cmd.extend(['--ro-bind', str(src), dst])
    for k, v in env.items():
        cmd.extend(['--setenv', k, v])
    cmd.extend(['--chdir', '/wrapper', '/usr/bin/node', '--test', '--test-reporter=tap',
                '--test-name-pattern=^Stage 9 actual isolated ' + mode + '$', TEST])
    with (temp/'wrapper.tap').open('wb') as output:
        rc = sp.run(cmd, env={'PATH': '/usr/bin'}, stdout=output, stderr=sp.STDOUT, timeout=220).returncode
    # Never count a skip/empty selection as a pass.
    tap = (temp/'wrapper.tap').read_text()
    ok = rc == 0 and all(re.search('^# ' + line + '$', tap, re.M) for line in ('tests 1', 'pass 1', 'fail 0', 'skipped 0'))
    print(lane, mode, 'PASS' if ok else 'FAIL', temp, flush=True)
    return ok


def main():
    need(len(sys.argv) == 3 and sys.argv[1] == '--parent-approved' and re.fullmatch('[0-9a-f]{40}', sys.argv[2]), __doc__)
    current = sys.argv[2]
    need(git('tag', '--points-at', current).strip(), 'Provide an explicitly reviewed release commit')
    w = Path(tempfile.mkdtemp(prefix='stage9-restore-', dir='/tmp'))
    print('Evidence:', w, 'current:', current, flush=True)
    restore(w)
    for lane, commit in [('current', current), ('original', OLD)]:
        for name in WRAPPER:
            put(w/lane/name, blob(commit, name))
    provision(w, 'sdk', '.', OLD, '', '1.0.0', SDK, '0653e4287c6127004d4daa64b930e4052acddb1e682c727f0d43e68bbcc6f6dc')
    provision(w, 'host', str(Path.home()/'git/pi'), HOST, 'packages/coding-agent/install-lock/', '1.0.4', HOST,
              '9ad36026e7d9455c08726622015e0dd8a7224d8671bb84e149b98864e6383f9e')
    outcomes = [run_mode(w, lane, mode) for lane in ('current', 'original') for mode in ('sdk', 'regular', 'fullscreen')]
    return 0 if all(outcomes) else 1


if __name__ == '__main__':
    sys.exit(main())
