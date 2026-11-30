"""Run inside the gate's private PID/network/mount namespaces."""
import errno
import fcntl
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import signal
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


def serve(work):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            with (work / 'requests').open('a') as log:
                print(self.path, file=log, flush=True)
            if self.path != '/v1/chat/completions' or self.headers.get('Authorization') != 'Bearer gate-only':
                self.send_error(400)
                return
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(b': hold until host exits\\n\\n')
            self.wfile.flush()
            (work / 'stream').touch()
            if not self.connection.recv(1):
                (work / 'closed').touch()
    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        (work / 'port.tmp').write_text(str(server.server_port))
        (work / 'port.tmp').rename(work / 'port')
        server.serve_forever()


def recovery(mode):
    work = Path('/tmp') / (mode + '-recovery')
    work.mkdir()
    with subprocess.Popen([sys.executable, __file__, '--provider', str(work)]) as provider:
        try:
            deadline = time.monotonic() + 5
            while not (work / 'port').exists() and time.monotonic() < deadline:
                time.sleep(.02)
            agent = work / 'agent'
            agent.mkdir()
            (agent / 'models.json').write_text(json.dumps({'providers': {'gate': {
                'api': 'openai-completions', 'baseUrl': 'http://127.0.0.1:' + (work / 'port').read_text() + '/v1',
                'apiKey': 'gate-only', 'models': [{'id': 'hold', 'reasoning': False, 'input': ['text'],
                    'contextWindow': 8192, 'maxTokens': 64}]}}}))
            original = exercise(mode, restart='interrupt')
            (work / 'startup.json').unlink()
            checkpoint = (work / 'state.json').read_bytes()
            old, = json.loads(checkpoint)['state']['extensions']['workflows']['runs']
            held, = old['steps'][0]['units']
            assert held['status'] == 'running' and old['workflowRunId'] == original['workflowRunId']
            recovered = exercise(mode, restart='recover')
            assert recovered['workflowRunId'] == original['workflowRunId'] and recovered['native'] == held['native']
            assert recovered['sourceHash'] == old['definition']['authoring']['sourceHash']
            assert (work / 'state.json').read_bytes() == checkpoint, 'inspection rewrote the interrupted snapshot'
            assert (work / 'closed').exists() and (work / 'requests').read_text().splitlines() == ['/v1/chat/completions']
            return dict(mode=mode, activityStrip=True, requests=1, **recovered)
        finally:
            provider.kill()


def exercise(mode, discovery=False, restart=None):
    work = Path('/tmp') / (mode + ('-discovery' if discovery else '-recovery' if restart else ''))
    work.mkdir(exist_ok=bool(restart))
    agent = work / 'agent'
    agent.mkdir(exist_ok=bool(restart))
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
        if restart:
            wait_for('new compiled host', lambda: read('startup'))
            assert os.path.realpath(f'/proc/{pid}/exe') == '/usr/lib/pi-coding-agent/pi'
            send('/gate-' + restart)
            if restart == 'interrupt':
                original = wait_for('ordinary workflow start', lambda: read('original'))
                assert 'workflowRunId' in original, original
                wait_for('real provider stream', lambda: (work / 'stream').exists())
                wait_for('active workflow widget', lambda: b'Workflow attempt' in tail and b'agents working' in tail)
                os.kill(pid, signal.SIGKILL)
                _, status = os.waitpid(pid, 0)
                assert os.waitstatus_to_exitcode(status) == -signal.SIGKILL
                return original
            evidence = wait_for('inert assessment', lambda: read('recovered'))
            assert evidence.get('noReplay'), evidence
        elif discovery:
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


if sys.argv[1] == '--provider':
    serve(Path(sys.argv[2]))
    sys.exit(0)

Path(os.environ['HOME']).mkdir(mode=0o700)
version = subprocess.check_output([HOST, '--version'], text=True, timeout=5).strip()
assert version == '1.7.0', f'Expected the current-host target Pi 1.7.0, found {version}'
print(json.dumps(dict(gate='current-host', status='passed', host=HOST, hostVersion=version,
                      sourceCommit=None if sys.argv[1] == 'working-tree' else sys.argv[1], archiveSha256=sys.argv[2],
                      recovery=[recovery(m) for m in ('regular', 'fullscreen')],
                      discovery=[exercise(m, discovery=True) for m in ('regular', 'fullscreen')],
                      modes=[exercise(m) for m in ('regular', 'fullscreen')])))
