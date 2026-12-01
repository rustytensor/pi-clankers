// Loaded only by the isolated compiled-host PTY gate. Use the public package
// entry with opt-in persistence; no replacement command handler or fake UI.
import assert from 'node:assert/strict';
import { isDeepStrictEqual } from 'node:util';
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
  // Only the fresh positive-case process receives the driver's attestation,
  // via execve after the old PID is reaped and its one held stream closed.
  const binding = process.env.GATE_SETTLED_NATIVE && JSON.parse(process.env.GATE_SETTLED_NATIVE);
  const inspectNativeSettlement = request => binding && isDeepStrictEqual(request, binding) ? 'settled' : 'unknown';
  const owner = register(pi, { persistence: { enabled: true, snapshotFile: process.cwd() + '/state.json' },
    recovery: { enabled: true, ...(binding ? { inspectNativeSettlement } : {}) } });
  pi.on('session_start', (event, ctx) => {
    assert.equal(ctx.mode, 'tui');
    assert(ctx.hasUI && process.stdin.isTTY && process.stdout.isTTY);
    const executable = realpathSync('/proc/self/exe');
    assert.equal(executable, '/usr/lib/pi-coding-agent/pi');
    record(event.reason, { executable, automation: owner.control.getState().mode.automation });
  });
  const execute = async action => {
    const reply = await owner.control.execute(action);
    assert(reply.ok, JSON.stringify(reply));
    return reply.data;
  };
  pi.registerCommand('gate-interrupt', { description: 'Start a real native workflow for the crash gate', async handler() {
    try {
      await execute({action:'agents.create', id:'gate-reader', model:'gate/hold:off', prompt:'Read only.', tools:['read']});
      const source = `workflow({id:'restart',label:'Restart proof',inputSchema:{type:'object',properties:{},additionalProperties:false}},()=>{
        const held=native('held',{agentId:'gate-reader',prompt:'Return a JSON string.',inputs:{},outputSchema:{type:'string',maxLength:64}});
      });`;
      await execute({action:'workflows.scripts.save', source});
      const {view} = await execute({action:'workflows.start', definitionId:'restart', inputs:{}});
      record('original', {workflowRunId:view.workflowRunId});
    } catch (err) { record('original', {error:String(err)}); }
  } });
  pi.registerCommand('gate-recover', { description: 'Inspect the interrupted workflow without authorizing work', async handler() {
    try {
      const {workflowRunId} = JSON.parse(readFileSync('original.json','utf8'));
      const runs = () => owner.control.getState().extensions.workflows.runs;
      const recovered = runs().find(r => r.workflowRunId === workflowRunId);
      assert(recovered?.recovered && recovered.status === 'needs-attention' && !recovered.cleanupSettled);
      const unit = recovered.steps[0].units.find(unit => unit.status === 'unverified' && unit.native);
      assert(unit, 'Expected the interrupted native unit');
      await execute({action:'workflows.recovery.inspect', workflowRunId});
      const {assessment} = await execute({action:'workflows.recovery.prepare', workflowRunId});
      assert(assessment.blocked.some(reason => reason.includes('native-settlement-unknown')), JSON.stringify(assessment));
      const exact = await execute({action:'workflows.recovery.prepare', workflowRunId,
        selections:{reuseUnitIds:[], rerunUnitIds:[unit.id]}});
      assert.equal(exact.assessment.plan.status, 'blocked');
      assert(exact.assessment.blocked.some(reason => reason.includes('native-settlement-unknown')));
      for (const action of ['workflows.resume','workflows.retry']) assert.equal((await owner.control.execute({action, workflowRunId})).ok, false);
      assert.deepEqual(owner.control.workflowApprovals.inspect(), []);
      assert.equal(runs().length, 1);
      record('recovered', {workflowRunId, status:recovered.status, native:unit.native, sourceHash:recovered.definition.authoring.sourceHash, cleanupSettled:false, noReplay:true});
    } catch (err) { record('recovered', {error:String(err)}); }
  } });
  pi.registerCommand('gate-plan', { description: 'Inspect the exact positive recovery case; never authorize', async handler() {
    try {
      assert(binding);
      for (const key of Object.keys(binding)) assert.equal(inspectNativeSettlement({...binding, [key]: null}), 'unknown');
      assert.equal(inspectNativeSettlement({...binding, native:{...binding.native, taskId:'different'}}), 'unknown');
      const { workflowRunId } = binding;
      const source = owner.control.getState().extensions.workflows.runs.find(run => run.workflowRunId === workflowRunId);
      assert(source.recovered && !source.cleanupSettled && source.status === 'needs-attention');
      const prepare = selections => execute({action:'workflows.recovery.prepare', workflowRunId, ...(selections && { selections })});
      const suggested = (await prepare()).assessment;
      const selections = suggested.plan.recommendedSelections;
      assert.deepEqual(selections, { reuseUnitIds: [], rerunUnitIds: [binding.unitId] });
      const prepared = (await prepare(selections)).assessment;
      assert.equal(prepared.plan.status, 'prepared', JSON.stringify(prepared.blocked));
      assert.notEqual(prepared.fingerprint, suggested.fingerprint);
      record('plan', { fingerprint:prepared.fingerprint, selections, workflowRunId,
        history:{ steps:source.steps, original:source.recoveryOriginal, operations:source.recovery.operations } });
    } catch (err) { record('plan', {error:String(err)}); }
  } });
  pi.registerCommand('gate-script', { description: 'Compile, save and run a bounded aggregate script', async handler() {
    try {
      const exec = execute;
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
