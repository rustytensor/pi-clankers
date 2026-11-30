import assert from 'node:assert/strict';
import test from 'node:test';

import { createClankersCommandHandler } from '../index.js';
import { createClankersState, createClankersStateContainer, getAgentDefinition, upsertAgentDefinition } from '../state.js';
import type { ClankersSubagentControlAdapter, ClankersSubagentLaunchRequest } from '../types.js';

function fixture() {
  const container = createClankersStateContainer(upsertAgentDefinition(createClankersState(), {
    id: 'helper', label: 'Helper', prompt: 'Original prompt', source: 'runtime',
    model: 'provider/default', fallbackModels: ['provider/backup'], maxTurns: 7,
    result_schema: { type: 'object' }, may_write: ['docs/**'],
  }));
  const launches: ClankersSubagentLaunchRequest[] = [];
  const recordLaunch = (request: ClankersSubagentLaunchRequest) => {
    launches.push(request);
    return { ok: true, runId: request.runId ?? 'run', taskId: request.taskId, message: 'accepted' };
  };
  const subagentAdapter: ClankersSubagentControlAdapter = { kind: 'pi-native', launch: recordLaunch };
  const options = { subagentAdapter, getTmuxControl: () => ({ start: recordLaunch }) };
  return { container, launches, command: createClankersCommandHandler(container, options) };
}

test('explicit result selectors never fall back to an unfiltered lookup', () => {
  const { command } = fixture();
  for (const action of ['result', 'results']) {
    for (const name of ['--run-id', '--member-run-id']) {
      for (const suffix of ['', '=', ' --full', ' ""']) {
        const response = command(`/clankers agents ${action} helper ${name}${suffix}`);
        assert.equal(response.ok, false);
        assert.equal(response.output, `${name} requires a value.`);
      }
    }
  }
});

const maxTurnsOptions = ['--max-turns', '--maxTurns'];
const emptyValues = ['', '=', ' ""', ' "   "'];

for (const option of [...maxTurnsOptions, '--model', '--fallback', '--fallback-models']) {
  const trailingTask = ` "" ${maxTurnsOptions.includes(option) ? '2' : 'provider/override'} inspect files`;
  const cases = [...emptyValues, ' --bg', trailingTask];
  if (option.startsWith('--fallback')) cases.push('=, ,');

  for (const value of cases) {
    test(`run rejects ${option}${value} without launching`, () => {
      const { container, command, launches } = fixture();
      const before = container.snapshot();
      const task = value === trailingTask || value === '' ? '' : ' inspect files';
      const result = command(`/clankers run helper${task} ${option}${value}`);
      assert.equal(launches.length, 0);
      assert.deepEqual(container.snapshot(), before);
      assert.equal(result.ok, false);
      assert.ok(result.output.includes(option), result.output);
      if (maxTurnsOptions.includes(option)) assert.match(result.output, /positive integer/);
    });
  }
}

for (const action of ['create', 'update']) {
  const id = action === 'create' ? 'new-helper' : 'helper';
  const cases = [
    ...maxTurnsOptions.flatMap((option) => [...emptyValues, ' --label New', ' "" 2'].map((value) => ({ option, value }))),
    { option: '--prompt', value: ' --model example' },
    { option: '--prompt', value: ' ""' },
    { option: '--tools', value: '' },
    { option: '--result-schema', value: ' "" \'{}\'' },
    { option: '--may-write', value: ' "" \'[]\'' },
    ...['--result-schema', '--may-write'].flatMap((option) =>
      [...emptyValues, ' --label New', ' not-json', '=null'].map((value) => ({ option, value }))),
    { option: '--result-schema', value: ' \'{"type":"invalid"}\'' },
    { option: '--may-write', value: ' \'["../outside"]\'' },
    { option: '--result-schema', value: ' \'{}\' --result-schema' },
    { option: '--may-write', value: ' \'[]\' --may-write' },
    { option: '--maxTurns', value: '=2 --maxTurns' },
  ];

  for (const { option, value } of cases) {
    test(`agents ${action} rejects ${option}${value} without saving`, () => {
      const { container, command, launches } = fixture();
      const before = container.snapshot();
      const result = command(`/clankers agents ${action} ${id} --prompt "Changed prompt" ${option}${value}`);
      assert.deepEqual(container.snapshot(), before);
      assert.equal(launches.length, 0);
      assert.equal(result.ok, false);
      assert.ok(result.output.includes(option), result.output);
      if (maxTurnsOptions.includes(option)) assert.match(result.output, /positive integer/);
    });
  }
}

test('valid definition and run values keep their existing syntax and semantics', () => {
  const { container, command, launches } = fixture();
  const created = command(`/clankers agents create new-helper --prompt 'Inspect files' --result-schema='{"type":"object"}' --may-write '["./docs/**"]' --maxTurns 2 --max-turns=1e2`);
  assert.equal(created.ok, true, created.output);
  const updated = command(`/clankers agents update new-helper --label 'New helper' --description '--result-schema' --may-write='[]'`);
  assert.equal(updated.ok, true, updated.output);
  const definition = getAgentDefinition(container.read(), 'new-helper');
  assert.equal(definition?.label, 'New helper');
  assert.equal(definition?.prompt, 'Inspect files');
  assert.equal(definition?.description, '--result-schema');
  assert.deepEqual(definition?.result_schema, { type: 'object' });
  assert.deepEqual(definition?.may_write, []);
  assert.equal(definition?.maxTurns, 100);
  assert.equal(launches.length, 0);

  const run = command(`/clankers run new-helper --model=provider/model --fallback 'provider/a, provider/b' --maxTurns=1e2 'inspect files'`);
  assert.equal(run.ok, true, run.output);
  assert.equal(launches.length, 1);
  assert.equal(launches[0]?.task, 'inspect files');
  assert.equal(launches[0]?.model, 'provider/model');
  assert.deepEqual(launches[0]?.fallbackModels, ['provider/a', 'provider/b']);
  assert.equal(launches[0]?.maxTurns, 100);
});

test('tmux validates the header but leaves option-looking text in the literal task unchanged', () => {
  const { container, command, launches } = fixture();
  const before = container.snapshot();
  const missingModel = command('/clankers run helper --backend tmux --model -- inspect files');
  assert.equal(missingModel.ok, false);
  assert.match(missingModel.output, /--model/);
  assert.equal(launches.length, 0);
  assert.deepEqual(container.snapshot(), before);

  const task = 'inspect "--max-turns"\n--model --fallback= \\file';
  const run = command(`/clankers run helper --backend=tmux --model provider/model -- ${task}`);
  assert.equal(run.ok, true, run.output);
  assert.equal(launches.length, 1);
  assert.equal(launches[0]?.backend, 'tmux');
  assert.equal(launches[0]?.task, task);
});
