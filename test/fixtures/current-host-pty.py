"""Run inside the gate's private PID/network/mount namespaces."""
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import time

HOST = '/usr/bin/pi'


def exercise(mode, discovery=False):
    work = Path('/tmp') / (mode + ('-discovery' if discovery else ''))
    work.mkdir()
    agent = work / 'agent'
    agent.mkdir()
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(agent))
    args = [HOST, '--offline', '--no-approve', '--no-tools', '--no-mcp', '--no-session',
            '--no-context-files', '--no-skills', '--no-themes', '--no-prompt-templates',
            '--tui-mode', mode]
    if discovery:
        (agent / 'settings.json').write_text(json.dumps({'packages': ['/gate/package']}))
        # Observer only: never import Clankers or register its commands here.
        observer = work / 'observer.mjs'
        observer.write_text("import {writeFileSync} from 'node:fs'; export default pi => {"
                            "pi.on('session_start', event => writeFileSync('ready.json',JSON.stringify(event.reason)));"
                            "pi.registerCommand('gate-finish',{description:'Exit',handler:(_,ctx)=>ctx.shutdown()}); }")
        args += ['-e', str(observer)]
    else:
        args += ['--no-extensions', '-e', '/gate/probe.mjs']
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(work)
        fcntl.ioctl(1, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 256, 0, 0))
        os.execve(HOST, args, env)

    tail = b''
    def poll():
        nonlocal tail
        if select.select([fd], [], [], .05)[0]:
            try:
                chunk = os.read(fd, 65536)
            except OSError as err:
                if err.errno == errno.EIO:
                    return False
                raise
            tail = (tail + chunk)[-65536:]
            return bool(chunk)
        return True

    def wait_for(label, check, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            result = check()
            if result:
                return result
            if not poll():
                break
        raise RuntimeError(f'{mode}: missing {label}; terminal tail: {tail[-4096:]!r}')

    def read(name):
        path = work / (name + '.json')
        return json.loads(path.read_text()) if path.exists() else None

    def send(command):
        os.write(fd, command.encode() + b'\r')

    try:
        if discovery:
            wait_for('host startup for package discovery', lambda: read('ready'))
            assert os.path.realpath(f'/proc/{pid}/exe') == '/usr/lib/pi-coding-agent/pi'
            version = json.loads(Path('/gate/package/package.json').read_text())['version']
            tail = b''
            send('/clankers status')
            wait_for('discovered package status', lambda: f'clankers v{version} command surface'.encode() in tail
                     and b'mode automatic' in tail)
            # Mode commands also print status. Drain their redraws before asking
            # for a new status response from the replacement extension.
            reloaded = []
            for choice in ('manual', 'automatic', 'assisted'):
                tail = b''
                send('/clankers mode ' + choice)
                wait_for('mode command', lambda: ('mode set to ' + choice).encode() in tail)
                (work / 'ready.json').unlink()
                send('/reload')
                wait_for('replacement session', lambda: read('ready') == 'reload')
                deadline = time.monotonic() + 5
                while select.select([fd], [], [], .3)[0] and time.monotonic() < deadline:
                    if not poll():
                        raise RuntimeError('host exited during reload')
                tail = b''
                send('/clankers status')
                pattern = rb'clankers v' + re.escape(version.encode()) + rb' command surface[^\r\n]*? \| mode (automatic|assisted|manual) \|'
                matches = wait_for('fresh status after stock reload', lambda: re.findall(pattern, tail))
                assert matches[-1].decode() == choice, (mode, choice, matches)
                reloaded.append(choice)
            (work / 'ready.json').unlink()
            send('/new')
            wait_for('new Pi session', lambda: read('ready') == 'new')
            tail = b''
            send('/clankers status')
            matches = wait_for('new session status', lambda: re.findall(pattern, tail))
            assert matches[-1] == b'automatic', (mode, matches)
            evidence = dict(mode=mode, discoveredStatus='automatic', stockReload=reloaded, newSession='automatic')
        else:
            startup = wait_for('compiled TUI startup', lambda: read('startup'))
            assert startup['automation'] == 'automatic', startup
            send('/gate-script')
            script = wait_for('compiled workflow result', lambda: read('script'))
            assert script.get('completed') and script['report'] == {'answer': 42}, script
            send('/gate-worker')
            worker = wait_for('streaming worker cancellation and clean close', lambda: read('worker'), 50)
            send('/clankers mode manual')
            wait_for('manual snapshot', lambda: (read('state') or {}).get('state', {}).get('mode', {}).get('automation') == 'manual')
            send('/reload')
            reload = wait_for('manual mode after reload', lambda: read('reload'))
            assert reload['automation'] == 'manual', reload
            evidence = dict(mode=mode, **startup, reloaded=reload['automation'], worker=worker, script=script)
        send('/gate-finish')
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and poll():
            pass
        exited, status = os.waitpid(pid, os.WNOHANG)
        if not exited:  # EIO can precede the waitable exit by one scheduler tick.
            while not exited and time.monotonic() < deadline:
                time.sleep(.01)
                exited, status = os.waitpid(pid, os.WNOHANG)
        assert exited and os.waitstatus_to_exitcode(status) == 0, f'{mode}: host did not exit cleanly'
        return evidence
    finally:
        os.close(fd)


Path(os.environ['HOME']).mkdir(mode=0o700)
version = subprocess.check_output([HOST, '--version'], text=True, timeout=5).strip()
assert version == '1.7.0', f'Expected the current-host target Pi 1.7.0, found {version}'
print(json.dumps(dict(gate='current-host', status='passed', host=HOST, hostVersion=version,
                      sourceCommit=None if sys.argv[1] == 'working-tree' else sys.argv[1], archiveSha256=sys.argv[2],
                      discovery=[exercise(m, discovery=True) for m in ('regular', 'fullscreen')],
                      modes=[exercise(m) for m in ('regular', 'fullscreen')])))
