import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import test from 'node:test';
import { tmuxProcessScopeGone } from '../tmux-runner.js';

test('a reaped tmux group leader does not prove its group is empty', { skip: process.platform !== 'linux', timeout: 10_000 }, async () => {
  // The fixture is parent of both processes, so it can reap them even on failure.
  const fixture = spawn('python3', ['-c', `
import os, subprocess, sys
with subprocess.Popen(['sleep', '10'], preexec_fn=os.setpgrp) as leader:
    with subprocess.Popen(['sleep', '10'], preexec_fn=lambda: os.setpgid(0, leader.pid)) as member:
        leader.terminate()
        leader.wait()
        print(leader.pid, flush=True)
        sys.stdin.readline()
        member.terminate()
`], { stdio: ['pipe', 'pipe', 'inherit'] });
  const exited = once(fixture, 'exit');
  const lines = createInterface({ input: fixture.stdout });
  try {
    const first = await lines[Symbol.asyncIterator]().next();
    assert(!first.done);
    const group = Number(first.value);
    assert(Number.isSafeInteger(group) && group > 1);
    const deadLeader = { pid: group, group, parent: fixture.pid!, start: 'exited' };
    assert.equal(tmuxProcessScopeGone(deadLeader), false);
    fixture.stdin.end();
    assert.deepEqual(await exited, [0, null]);
    assert.equal(tmuxProcessScopeGone(deadLeader), true);
  } finally { fixture.stdin.end(); lines.close(); await exited; }
});
