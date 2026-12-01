"""Bwrap entry: python3 /gate/multi-pty.py <packed-source-commit> <tarball-sha256>."""
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HOST = '/usr/bin/pi'


def provider(work, case):
    class Server(HTTPServer):
        def handle_error(self, request, client_address):
            (work / 'provider-error').touch()
            super().handle_error(request, client_address)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == '/v1/chat/completions' and self.headers['Authorization'] == 'Bearer gate-only'
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert body['model'] == 'hold' and body['stream'] is True
            text = body['messages'][-1]['content']
            if isinstance(text, list):
                text = '\n'.join(p['text'] for p in text if p['type'] == 'text')
            data, = re.findall(r'\nWORKFLOW_DATA_JSON\n([^\n]+)\nEND_WORKFLOW_DATA_JSON', text)
            inputs = json.loads(data)['inputs']
            confirmed = (work / 'confirmed').exists()
            with (work / 'calls').open('a') as f:
                print(json.dumps([confirmed, inputs]), file=f)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            if not confirmed and (case == 'fanout' or inputs == {'state': 1}):
                self.wfile.write(b': holding real request\n\n'); self.wfile.flush()
                (work / 'peer.tmp').write_text(str(self.client_address[1]))
                (work / 'peer.tmp').rename(work / 'peer')
                if not self.connection.recv(1):
                    (work / 'closed').touch()
                return
            result = inputs['item'] if case == 'fanout' else inputs['state'] + 1
            for delta, finish in [({'role':'assistant','content':str(result)},None), ({},'stop')]:
                packet = dict(id='proof',object='chat.completion.chunk',created=1,model='hold',
                              choices=[dict(index=0,delta=delta,finish_reason=finish)])
                self.wfile.write(('data: '+json.dumps(packet)+'\n\n').encode())
            self.wfile.write(b'data: [DONE]\n\n')
    with Server(('127.0.0.1', 0), Handler) as http:
        (work / 'port.tmp').write_text(str(http.server_port)); (work / 'port.tmp').rename(work / 'port')
        http.serve_forever()


def pids():
    return {p.name for p in Path('/proc').iterdir() if p.name.isdecimal()}


class Host:
    def __init__(self, work, case, mode, binding=None):
        self.work = work
        self.tail = b''
        self.cols = 300
        (work / 'ready.json').unlink(missing_ok=True)
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.chdir(work)
            fcntl.ioctl(1, termios.TIOCSWINSZ, struct.pack('HHHH', 60, self.cols, 0, 0))
            env = dict(os.environ, PI_CODING_AGENT_DIR=str(work/'agent'), MULTI_CASE=case)
            if binding:
                env['MULTI_SETTLED'] = json.dumps(binding)
            os.execve(HOST, [HOST,'--offline','--no-approve','--no-tools','--no-mcp','--no-session',
                      '--no-context-files','--no-skills','--no-themes','--no-prompt-templates','--no-extensions',
                      '--tui-mode',mode,'-e','/gate/multi-probe.mjs'], env)
        self.json('ready')
        assert os.path.realpath(f'/proc/{self.pid}/exe') == '/usr/lib/pi-coding-agent/pi'

    def wait(self, label, check):
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            result = check()
            if result:
                return result
            if select.select([self.fd], [], [], .04)[0]:
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        break
                    raise
                if not chunk:
                    break
                self.tail = (self.tail + chunk)[-65536:]
        raise RuntimeError(f'{self.work}: missing {label}: {self.tail[-5000:]!r}')

    def json(self, key):
        path = self.work / (key+'.json')
        data = self.wait(key, lambda: path.exists() and json.loads(path.read_text()))
        assert not isinstance(data,dict) or 'error' not in data, data
        return data

    def key(self, key):
        self.tail = b''
        os.write(self.fd,key)

    def command(self, text):
        self.key(text.encode() + b'\r')

    def rendered(self, *parts):
        self.wait(parts, lambda: all(p.encode() in self.tail for p in parts))

    def repaint(self):
        self.tail = b''
        self.cols = 601-self.cols
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', 60, self.cols, 0, 0))

    def exit(self, killed=False):
        pd = os.pidfd_open(self.pid)
        try:
            if killed:
                signal.pidfd_send_signal(pd, signal.SIGKILL)
            else:
                self.command('/multi-exit')
            deadline = time.monotonic() + 10
            while not select.select([pd],[],[],.02)[0]:
                assert time.monotonic() < deadline, 'host did not exit'
                if select.select([self.fd],[],[],0)[0]:
                    try: os.read(self.fd,65536)
                    except OSError as e:
                        if e.errno != errno.EIO: raise
            _, status = os.waitpid(self.pid, 0)
            assert os.waitstatus_to_exitcode(status) == (-signal.SIGKILL if killed else 0)
        finally:
            os.close(pd); os.close(self.fd)


def units(run, fan):
    step, = run['steps']
    return step['units'] if fan else [u for it in step['iterations'] for s in it['steps'] for u in s['units']]


def run_case(work, mode, case):
    fan = case == 'fanout'
    deadline = time.monotonic() + 5
    while not (work/'port').exists():
        assert time.monotonic() < deadline
        time.sleep(.02)
    agent = work/'agent'; agent.mkdir()
    port = int((work/'port').read_text())
    (agent/'models.json').write_text(json.dumps({'providers':{'gate':{'api':'openai-completions',
        'baseUrl':f'http://127.0.0.1:{port}/v1','apiKey':'gate-only','models':[{'id':'hold','reasoning':False,
        'input':['text'],'contextWindow':8192,'maxTokens':64}]}}}))
    baseline = pids()
    h = Host(work, case, mode); h.command('/multi-start'); original = h.json('start')
    h.wait('held stream',lambda:(work/'peer').exists())
    peer = int((work/'peer').read_text())
    inode, = [r.split()[9] for r in Path('/proc/net/tcp').read_text().splitlines()[1:]
              if r.split()[1:4] == [f'0100007F:{peer:04X}',f'0100007F:{port:04X}','01']]
    assert any(os.path.realpath(fd).endswith(f'socket:[{inode}]') for fd in Path(f'/proc/{h.pid}/fd').iterdir() if fd.exists() or fd.is_symlink())
    h.exit(killed=True)
    assert pids() == baseline
    snapshot = work/'state.json'; checkpoint = snapshot.read_bytes()
    old, = json.loads(checkpoint)['state']['extensions']['workflows']['runs']
    assert old['workflowRunId'] == original and old['status'] == 'running'
    held, = [u for u in units(old,fan) if u['status'] == 'running']
    if not fan:
        first, second = old['steps'][0]['iterations']
        assert first['feedback'] == 1 and first['decision'] is False and second['index'] == 1
    op, = [op for op in old['recovery']['operations'] if not op.get('result')]
    assert op['kind'] == 'native' and op['unitId'] == held['id']
    binding = dict(workflowRunId=original,familyId=old['familyId'],unitId=held['id'],operationId=op['id'],
                   native=held['native'],**{k:op[k] for k in ('inputHash','dependencyHash','policyHash')})
    calls = lambda: [json.loads(line) for line in (work/'calls').read_text().splitlines()]
    prior = [[False,{'item':11}]] if fan else [[False,{'state':0}],[False,{'state':1}]]
    def inert():
        assert snapshot.read_bytes() == checkpoint and calls() == prior
    h = Host(work,case,mode); h.command('/multi-plan'); assert h.json('plan') == {'blocked':True}; h.exit()
    inert(); assert (work/'closed').exists()
    (work/'plan.json').unlink()
    h = Host(work,case,mode,binding); h.command('/multi-plan'); plan = h.json('plan')
    addresses = ([dict(stepId='fan',unitId=f'fan:{i}') for i in range(3)] if fan else
                 [dict(stepId=f'loop@{i}/next',unitId=f'loop@{i}/next:0',blockId='loop',iterationNo=i+1) for i in range(3)])
    assert plan['addresses'] == addresses, plan['addresses']
    ids = [a['unitId'] for a in addresses]
    assert plan['selections'] == {'reuseUnitIds':[], 'rerunUnitIds':ids}
    assert plan['history']['operations'] == old['recovery']['operations']
    if not fan:
        assert plan['history']['steps'][0]['iterations'][0] == first
    h.command('/clankers workflows monitor '+original); h.rendered(original+' · attempt 1')
    h.key(b'n'); h.rendered('RECOMMENDATION ONLY'); h.key(b's'); h.rendered('Prepared proof source '+original)
    selections = plan['selections']; fp = plan['fingerprint']
    exact = ['Exact '+name+' selections: '+json.dumps(selections[name+'UnitIds'],separators=(',',':')) for name in ('reuse','rerun')]
    h.repaint(); h.rendered(fp,*exact); inert()
    h.key(b'a'); h.rendered('CONFIRM source '+original); h.repaint(); h.rendered('CONFIRM source '+original,fp,*exact); inert()
    (work/'confirmed').touch(); h.key(b'\r')
    def completed():
        runs = json.loads(snapshot.read_bytes())['state']['extensions']['workflows']['runs']
        if len(runs) == 1: return False
        source, child = runs
        assert child['status'] not in ('failed','cancelled','needs-attention'), (child['status'],child.get('error'),child['steps'])
        return runs if child['status'] == 'completed' and child['cleanupSettled'] else False
    source, child = h.wait('settled child',completed)
    assert source['workflowRunId'] == child['recoveryOf'] == original and child['attemptNo'] == 2
    assert source['supersededBy'] == child['workflowRunId'] != original and child['familyId'] == old['familyId']
    assert source['status'] == 'needs-attention' and not source['cleanupSettled']
    assert plan['history'] == dict(steps=source['steps'],original=source['recoveryOriginal'],operations=source['recovery']['operations'])
    selection = source['recovery']['selection']
    assert selection['assessmentFingerprint'] == fp and all(selection[k] == v for k,v in selections.items())
    # Potential addresses are not admissions. Cross-check the actual provider calls,
    # per-attempt native intents, materialized units and cumulative family budget.
    inputs = [{'item':11},{'item':22}] if fan else [{'state':0},{'state':1}]
    new_calls = [[True, data] for data in inputs]
    assert calls() == prior + new_calls
    old_ids = ids[:len(prior)]
    def ledger(run, admitted, total):
        ops = run['recovery']['operations']
        assert [(op['kind'],op['unitId']) for op in ops] == [('native',uid) for uid in admitted]
        assert run['admissions'] == run['recovery']['budget']['usedAdmissions'] == total
        return ops
    ledger(source, old_ids, len(prior))
    new_ops = ledger(child, ids[:2], len(prior)+2)
    assert all(op['result']['status'] == 'completed' for op in new_ops)
    new_units = units(child,fan)
    assert [u['id'] for u in new_units] == ids[:2]
    assert [u['inputs'] for u in new_units] == inputs
    assert all(u['status'] == 'completed' and u['cleanupSettled'] for u in new_units)
    for key in ('runId','taskId'):
        before = {u['native'][key] for u in units(old,fan) if 'native' in u}
        after = {u['native'][key] for u in new_units}
        assert len(after) == 2 and before.isdisjoint(after)
    if fan:
        expected = [dict(cleanupSettled=True,id=ids[i],index=i,inputs=inputs[i],native=u['native'],
                         result=n,status='completed',stepId='fan')
                    for i,(n,u) in enumerate(zip((11,22),new_units,strict=True))]
    else:
        expected = 2
        assert [(it['index'],it['state'],it['feedback'],it['decision']) for it in child['steps'][0]['iterations']] == [
            (0,0,1,False),(1,1,2,True)]
    assert child['report'] == expected
    h.key(b'\x03'); h.exit()
    assert calls() == prior + new_calls and not (work/'provider-error').exists()
    return dict(mode=mode,case=case,source=original,child=child['workflowRunId'],addresses=addresses,
                fingerprint=fp,selections=selections,report=expected,admissions=child['admissions'],
                admittedSource=old_ids,admittedChild=ids[:2],calls=calls())


def main():
    if sys.argv[1] == '--provider':
        provider(Path(sys.argv[2]),sys.argv[3]); return
    Path(os.environ['HOME']).mkdir(exist_ok=True,mode=0o700)
    version = subprocess.check_output([HOST,'--version'],text=True).strip(); assert version == '1.7.0'
    cases = []
    for mode in ('regular','fullscreen'):
        for case in ('fanout','repeat'):
            work = Path('/tmp')/('multi-'+mode+'-'+case); work.mkdir()
            with subprocess.Popen([sys.executable,__file__,'--provider',str(work),case]) as proc:
                try: cases.append(run_case(work,mode,case))
                finally: proc.kill()
    print(json.dumps(dict(gate='current-host-multi',status='passed',hostVersion=version,source=sys.argv[1],archiveSha256=sys.argv[2],cases=cases)))


if __name__ == '__main__':
    main()
