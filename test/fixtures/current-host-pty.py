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
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert body['model'] == 'hold' and body['stream'] is True
            count = len((work / 'requests').read_text().splitlines())
            assert count == 1 or (count == 2 and (work / 'confirming').exists()), 'unexpected provider request'
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            if count == 2:
                for delta, finish in [({'role': 'assistant', 'content': '"fresh-proof"'}, None), ({}, 'stop')]:
                    packet = dict(id='new', object='chat.completion.chunk', created=1, model='hold',
                                  choices=[dict(index=0, delta=delta, finish_reason=finish)])
                    self.wfile.write(('data: ' + json.dumps(packet) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')
                return
            self.wfile.write(b': hold until host exits\n\n')
            self.wfile.flush()
            (work / 'peer.tmp').write_text(str(self.client_address[1]))
            (work / 'peer.tmp').rename(work / 'peer')
            if not self.connection.recv(1):
                (work / 'closed').touch()
    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        (work / 'port.tmp').write_text(str(server.server_port))
        (work / 'port.tmp').rename(work / 'port')
        server.serve_forever()


def recovery(mode):
    work = Path('/tmp') / (mode + '-recovery')
    work.mkdir()
    # Compiled Pi resolves its Node interpreter on PATH. Observe compiler
    # launches at that process boundary, then exec the real Node unchanged.
    observer = work / 'bin'
    observer.mkdir()
    launches = work / 'compiler-launches'
    launches.touch()
    node = observer / 'node'
    node.write_text('#!/bin/sh\nfor arg do\n'
                    '  case "$arg" in */workflow-script-compiler.mjs) '
                    f'echo "$$" >> "{launches}" || exit 1; break;; esac\n'
                    'done\nexec /usr/bin/node "$@"\n')
    node.chmod(0o700)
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
            ref, = json.loads(checkpoint)['state']['agents'][held['native']['runId']]['metadata']['nativeSessions']
            assert ref['memberRunId'] == held['native']['runId'] and ref['parentRunId'] == held['native']['runId']
            assert ref['piSessionId'] and ref['sessionFile']
            authored = launches.read_bytes()
            assert re.fullmatch(rb'[1-9][0-9]*\n', authored), 'expected one real compiler launch during save'
            recovered = exercise(mode, restart='recover')
            assert launches.read_bytes() == authored, 'recovery inspection launched the workflow compiler'
            recovered['compilerLaunches'] = 0
            assert recovered['workflowRunId'] == original['workflowRunId'] and recovered['native'] == held['native']
            assert recovered['sourceHash'] == old['definition']['authoring']['sourceHash']
            assert (work / 'state.json').read_bytes() == checkpoint, 'inspection rewrote the interrupted snapshot'
            assert (work / 'closed').exists() and (work / 'requests').read_text().splitlines() == ['/v1/chat/completions']
            # Exactly one open native intent corresponds to the interrupted unit.
            op, = [op for op in old['recovery']['operations'] if op['kind'] == 'native']
            assert op['unitId'] == held['id'] and not op.get('result')
            binding = dict(workflowRunId=old['workflowRunId'], familyId=old['familyId'], unitId=held['id'],
                           operationId=op['id'], native=held['native'],
                           **{key: op[key] for key in ('inputHash', 'dependencyHash', 'policyHash')})
            (work / 'startup.json').unlink()
            child = exercise(mode, restart='authorize', binding=binding)
            assert (work / 'requests').read_text().splitlines() == ['/v1/chat/completions'] * 2
            final = json.loads((work / 'state.json').read_bytes())['state']
            source, new = final['extensions']['workflows']['runs']
            assert source['supersededBy'] == new['workflowRunId'] == child['workflowRunId']
            fresh_native = new['steps'][0]['units'][0]['native']
            fresh_ref, = final['agents'][fresh_native['runId']]['metadata']['nativeSessions']
            assert fresh_ref['attachment'] == 'disposed' and fresh_ref['memberRunId'] == fresh_native['runId']
            assert fresh_ref['piSessionId'] != ref['piSessionId'] and fresh_ref['sessionFile'] != ref['sessionFile']
            return dict(mode=mode, activityStrip=True, inertRecovery=recovered, authorizedChild=child, requests=2)
        finally:
            provider.kill()


def exercise(mode, discovery=False, restart=None, binding=None):
    work = Path('/tmp') / (mode + ('-discovery' if discovery else '-recovery' if restart else ''))
    work.mkdir(exist_ok=bool(restart))
    agent = work / 'agent'
    agent.mkdir(exist_ok=bool(restart))
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(agent))
    if restart:
        env['PATH'] = str(work / 'bin') + ':' + env['PATH']
    if binding is not None:
        assert restart == 'authorize'
        checkpoint = (work / 'state.json').read_bytes()
        env['GATE_SETTLED_NATIVE'] = json.dumps(binding)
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
    namespace_pids = lambda: {p.name for p in Path('/proc').iterdir() if p.name.isdecimal()}
    baseline = namespace_pids() if restart == 'interrupt' else None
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
            send('/gate-' + ('plan' if restart == 'authorize' else restart))
            if restart == 'interrupt':
                original = wait_for('ordinary workflow start', lambda: read('original'))
                assert 'workflowRunId' in original, original
                wait_for('real provider stream', lambda: (work / 'peer').exists())
                wait_for('active workflow widget', lambda: b'Workflow attempt' in tail and b'agents working' in tail)
                # Match the actual client side of the one accepted connection to
                # an open socket of this host, not just the existence of a PID.
                local = '0100007F:%04X' % int((work / 'peer').read_text())
                remote = '0100007F:%04X' % int((work / 'port').read_text())
                inode, = [row.split()[9] for row in Path('/proc/net/tcp').read_text().splitlines()[1:]
                          if row.split()[1:4] == [local, remote, '01']]
                assert any(os.path.realpath(p).endswith('socket:[' + inode + ']')
                           for p in Path('/proc/%d/fd' % pid).iterdir())
                pd = os.pidfd_open(pid)
                try:
                    signal.pidfd_send_signal(pd, signal.SIGKILL)
                    assert select.select([pd], [], [], 5)[0], 'host exit not observed'
                    _, status = os.waitpid(pid, 0)
                finally:
                    os.close(pd)
                assert os.waitstatus_to_exitcode(status) == -signal.SIGKILL
                assert namespace_pids() == baseline, 'crashed host left descendants in the gate namespace'
                return original
            if restart == 'recover':
                evidence = wait_for('inert assessment', lambda: read('recovered'))
                assert evidence.get('noReplay'), evidence
            else:
                plan = wait_for('prepared assessment', lambda: read('plan'))
                assert 'fingerprint' in plan, plan
                original = plan['workflowRunId']
                def no_work():
                    assert (work / 'state.json').read_bytes() == checkpoint
                    assert (work / 'requests').read_text().splitlines() == ['/v1/chat/completions']
                def rendered(*parts):
                    return all(part.encode() in tail for part in parts)
                def key(data):
                    nonlocal tail
                    tail = b''
                    os.write(fd, data)
                send('/clankers workflows monitor ' + original)
                wait_for('source monitor', lambda: rendered('clankers workflows', original + ' · attempt 1'))
                fingerprint = plan['fingerprint']
                rerun = 'Exact rerun selections: ' + json.dumps([binding['unitId']])
                def prepare():
                    key(b'n')
                    wait_for('recommendation', lambda: rendered('RECOMMENDATION ONLY'))
                    key(b's')
                    wait_for('exact selections', lambda: rendered('Prepared proof source ' + original,
                             fingerprint, 'Exact reuse selections: []', rerun))
                def arm():
                    nonlocal tail
                    key(b'a')
                    wait_for('armed proof', lambda: rendered('CONFIRM source ' + original))
                    # Changing columns forces a complete repaint, including lines
                    # that did not change between preparation and confirmation.
                    tail = b''
                    cols = struct.unpack('HHHH', fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8)))[1]
                    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 44, 255 if cols == 256 else 256, 0, 0))
                    wait_for('exact armed proof', lambda: rendered('CONFIRM source ' + original,
                             'Exact fingerprint: ' + fingerprint, 'Exact reuse selections: []', rerun))
                    no_work()
                prepare()
                arm()
                key(b'q')
                wait_for('withdrawn confirmation', lambda: rendered('Recovery confirmation cancelled'))
                no_work()
                arm()
                key(b'\x1b[B')
                wait_for('revoked proof after Down', lambda: rendered('Navigation invalidated recovery confirmation'))
                no_work()
                key(b'\r')
                # Wait for the ordinary navigation caused by *this* Enter.
                # Merely sampling the snapshot after writing the key races Pi.
                wait_for('unarmed Enter navigated', lambda: rendered('clankers workflows · result'))
                no_work()
                prepare()
                arm()
                (work / 'confirming').touch()
                key(b'\r')
                def done():
                    runs = read('state')['state']['extensions']['workflows']['runs']
                    if len(runs) == 1:
                        return None
                    source, new = runs
                    assert new['status'] not in ('failed','cancelled','needs-attention'), new
                    return (source, new) if new['status'] == 'completed' and new['cleanupSettled'] else None
                source, new = wait_for('one completed new attempt', done)
                assert source['workflowRunId'] == original and source['status'] == 'needs-attention'
                assert not source['cleanupSettled'] and new['workflowRunId'] != original
                assert source['supersededBy'] == new['workflowRunId'] and new['recoveryOf'] == original
                assert new['familyId'] == source['familyId'] and new['attemptNo'] == 2
                assert new['report'] == 'fresh-proof'
                selection = source['recovery']['selection']
                assert selection['assessmentFingerprint'] == fingerprint
                assert {k: selection[k] for k in plan['selections']} == plan['selections']
                assert plan['history'] == dict(steps=source['steps'], original=source['recoveryOriginal'],
                                               operations=source['recovery']['operations'])
                unit, = new['steps'][0]['units']
                assert all(binding['native'][k] != unit['native'][k] for k in ('runId', 'taskId'))
                key(b'\x03')
                evidence = dict(workflowRunId=new['workflowRunId'], recoveryOf=original,
                                navigationRevoked=True, fingerprint=fingerprint, report=new['report'], cleanupSettled=True)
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
