// Mounted beside the packed entry point; inspection commands never authorize a child.
import assert from 'node:assert/strict';
import { writeFileSync, renameSync, realpathSync } from 'node:fs';
import { isDeepStrictEqual } from 'node:util';
import register from './package/index.ts';

const fan = process.env.MULTI_CASE === 'fanout';
const inputSchema = {type:'object', additionalProperties:false, properties:fan ? {
  items:{type:'array', maxItems:3, items:{type:'integer'}}} : {}};
const body = fan ? `const f=native('fan',{agentId:'reader',prompt:'Return item as JSON.',
  inputs:{item:ref('item',[])},outputSchema:{type:'integer'},fanout:{from:ref('inputs',['items']),maxItems:3}});`
  : `const num={type:'integer'};
     const r=repeat('loop',{initial:value(0),stateSchema:num,outputSchema:num,maxIterations:3},()=>{
       const n=native('next',{agentId:'reader',prompt:'Increment state and return JSON.',inputs:{state:ref('iteration',[])},outputSchema:num});
       return {feedback:ref(n,[]),until:{op:'gte',left:ref('iteration',[]),right:value(2)},output:ref(n,[])};
     });`;
const source = `workflow({id:'multi',label:'Multi recovery',inputSchema:${JSON.stringify(inputSchema)}},()=>{${body}});`;

function record(key, value) {
  writeFileSync(`${key}.tmp`, JSON.stringify(value));
  renameSync(`${key}.tmp`, `${key}.json`);
}
export default function probe(pi) {
  const binding = process.env.MULTI_SETTLED && JSON.parse(process.env.MULTI_SETTLED);
  const owner = register(pi, { persistence:{enabled:true,snapshotFile:process.cwd()+'/state.json'},
    recovery:{enabled:true,...(binding && {inspectNativeSettlement:req => isDeepStrictEqual(req,binding) ? 'settled' : 'unknown'})} });
  const exec = async action => {
    const reply = await owner.control.execute(action);
    assert(reply.ok, JSON.stringify(reply));
    return reply.data;
  };
  pi.on('session_start', (_,ctx) => {
    assert(ctx.mode === 'tui' && ctx.hasUI && process.stdin.isTTY && process.stdout.isTTY);
    assert.equal(realpathSync('/proc/self/exe'),'/usr/lib/pi-coding-agent/pi');
    record('ready', true);
  });
  function command(name, fn) {
    pi.registerCommand('multi-'+name, {description:name, async handler() {
      try { record(name, await fn()); } catch (err) { record(name, {error:String(err)}); }
    }});
  }
  command('start', async () => {
    await exec({action:'agents.create',id:'reader',model:'gate/hold:off',prompt:'Return only JSON.',tools:['read']});
    await exec({action:'workflows.scripts.save',source});
    const {view} = await exec({action:'workflows.start',definitionId:'multi',concurrency:1,inputs:fan ? {items:[11,22]} : {}});
    return view.workflowRunId;
  });
  command('plan', async () => {
    const [run] = owner.control.getState().extensions.workflows.runs;
    assert(run.recovered && run.status === 'needs-attention' && !run.cleanupSettled);
    const prepare = async selections => (await exec({action:'workflows.recovery.prepare',workflowRunId:run.workflowRunId,...(selections && {selections})})).assessment;
    const suggested = await prepare(undefined);
    const selections = suggested.plan.recommendedSelections;
    const exact = await prepare(selections);
    assert.deepEqual(owner.control.workflowApprovals.inspect(), []);
    if (!binding) {
      assert.equal(exact.plan.status,'blocked');
      assert(exact.blocked.some(x=>x.includes('native-settlement-unknown')));
      return {blocked:true};
    }
    assert.equal(exact.plan.status,'prepared',JSON.stringify(exact.blocked));
    assert.notEqual(exact.fingerprint,suggested.fingerprint);
    return {selections,fingerprint:exact.fingerprint,addresses:exact.plan.executionAddresses,
      history:{steps:run.steps,original:run.recoveryOriginal,operations:run.recovery.operations}};
  });
  pi.registerCommand('multi-exit',{description:'Exit',handler:(_,ctx)=>ctx.shutdown()});
}
