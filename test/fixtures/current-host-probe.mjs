// Loaded only by the isolated compiled-host PTY gate. Use the public package
// entry with opt-in persistence; no replacement command handler or fake UI.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { setTimeout as delay } from 'node:timers/promises';
import { readFileSync, realpathSync, renameSync, writeFileSync } from 'node:fs';
import register from './package/index.ts';
import { resolveWorkerSdk } from './package/tmux-control.ts';
import { createTmuxWorker } from './package/tmux-runner.ts';
import { preflightTmuxWorkerPolicy } from './package/tmux-worker-policy.ts';

function record(key, data) {
  const dest = `${process.cwd()}/${key}.json`;
  writeFileSync(dest + '.tmp', JSON.stringify(data));
  renameSync(dest + '.tmp', dest);
}

export default function probe(pi) {
  const owner = register(pi, { persistence: { enabled: true, snapshotFile: process.cwd() + '/state.json' } });
  pi.on('session_start', (event, ctx) => {
    assert.equal(ctx.mode, 'tui');
    assert(ctx.hasUI && process.stdin.isTTY && process.stdout.isTTY);
    const executable = realpathSync('/proc/self/exe');
    assert.equal(executable, '/usr/lib/pi-coding-agent/pi');
    record(event.reason, { executable, automation: owner.control.getState().mode.automation });
  });
  pi.registerCommand('gate-script', { description: 'Compile, save and run a bounded aggregate script', async handler() {
    try {
      const exec = async action => {
        const reply = await owner.control.execute(action);
        assert(reply.ok, JSON.stringify(reply));
        return reply.data;
      };
      const source = `workflow({id:'host-script',label:'Host script',inputSchema:{type:'object',properties:{},additionalProperties:false}},()=>{
        const proof=aggregate('proof',{operation:'collect',inputs:{answer:value(42)}});
      });`;
      const compiled = await exec({ action: 'workflows.scripts.compile', source });
      await exec({ action: 'workflows.scripts.save', source });
      const saved = await exec({ action: 'workflows.scripts.inspect', definitionId: 'host-script' });
      assert.deepEqual(saved.definition, compiled.definition);
      const { view } = await exec({ action: 'workflows.start', definitionId: 'host-script', inputs: {} });
      await owner.control.drain();
      const { report } = await exec({ action: 'workflows.report', workflowRunId: view.workflowRunId });
      assert.deepEqual(report, { answer: 42 });
      record('script', { completed: true, report, workflowRunId: view.workflowRunId });
    } catch (error) { record('script', { error: String(error).slice(0, 2000) }); }
  } });
  pi.registerCommand('gate-worker', { description: 'Cancel an isolated worker during one scripted loopback request', async handler() {
    const sdkModulePath = resolveWorkerSdk();
    const root = '/gate/package/node_modules/pi-clankers-worker-sdk';
    assert(realpathSync(sdkModulePath).startsWith(realpathSync(root) + '/'));
    const {name, version} = JSON.parse(readFileSync(root + '/package.json', 'utf8'));
    assert.equal(name, '@earendil-works/pi-coding-agent'); assert.equal(version, '1.6.0');
    let hits = 0, streaming = false;
    const server = createServer((req, res) => {
      if (++hits !== 1 || req.method !== 'POST' || req.url !== '/v1/chat/completions' ||
          req.headers.authorization !== 'Bearer gate-only') { res.writeHead(400).end(); return; }
      req.resume();
      req.once('end', () => {
        res.writeHead(200, { 'Content-Type': 'text/event-stream' });
        res.write(': hold this stream until cancellation\n\n');
        streaming = true;
      });
    });
    await new Promise((ok, fail) => { server.once('error', fail); server.listen(0, '127.0.0.1', ok); });
    try {
      const agentDir = process.env.PI_CODING_AGENT_DIR;
      writeFileSync(agentDir + '/models.json', JSON.stringify({ providers: { gate: {
        api: 'openai-completions', baseUrl: 'http://127.0.0.1:' + server.address().port + '/v1',
        apiKey: 'gate-only', models: [{ id: 'hold', reasoning: false, input: ['text'], contextWindow: 8192, maxTokens: 64 }],
      } } }));
      const options = { sdkModulePath, cwd: process.cwd(), agentDir,
        rootDir: process.cwd() + '/workers', modelSpec: 'gate/hold:off', fallbackModels: [],
        definitionPrompt: 'Isolated lifecycle check', tools: [], disallowedTools: [] };
      const modelSelection = await preflightTmuxWorkerPolicy(sdkModulePath, options);
      const worker = await createTmuxWorker({ ...options, modelSelection });
      try {
        assert.equal((await worker.inspect()).phase, 'idle');
        const jobId = 'gate-job';
        const job = worker.prompt({ jobId, runId: 'gate-run', taskId: 'gate-task', text: 'Wait' });
        void job.catch(() => {}); // Observe rejection even while waiting for transport readiness.
        const deadline = performance.now() + 10_000;
        while (!streaming && performance.now() < deadline) await delay(20);
        assert(streaming, 'Worker never reached the scripted provider');
        assert.equal((await worker.cancel(jobId)).status, 'requested');
        const result = await job;
        assert(result.settled && result.cancelRequested && result.outcome === 'aborted');
      } finally { assert.deepEqual(await worker.close(), { closed: true, errors: [] }); }
      assert.equal(hits, 1);
    } finally {
      server.closeAllConnections();
      await new Promise(resolve => server.close(resolve));
    }
    record('worker', { sdkVersion: version, loopbackRequests: hits, aborted: true, closed: true });
  } });
  pi.registerCommand('gate-finish', { description: 'Exit the isolated host', handler(_args, ctx) { ctx.shutdown(); } });
}
