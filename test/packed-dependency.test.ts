import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
// @ts-expect-error JavaScript-only acceptance fixture
import { locatePackage, packedFilename } from './fixtures/locate-packed-package.mjs';

test('pack accepts one exact archive record from npm 11 or 12, never a different package or path', () => {
  const meta = { name:'pi-clankers', version:'1.2.3' };
  const record = { ...meta, filename:'pi-clankers-1.2.3.tgz' };
  for (const output of [[record], { [meta.name]: record }]) assert.equal(packedFilename(JSON.stringify(output), meta), record.filename);
  for (const output of [[], [record,record], { other:record }, { [meta.name]:record, other:record },
    [{ ...record, name:'other' }], [{ ...record, version:'other' }], [{ ...record, filename:'../outside.tgz' }]]) {
    assert.throws(() => packedFilename(JSON.stringify(output), meta));
  }
});

test('packed closure resolves the installed worker SDK by its declared npm alias', () => {
  const repo = fileURLToPath(new URL('../', import.meta.url));
  assert.equal(locatePackage(repo, 'pi-clankers-worker-sdk'), realpathSync(join(repo, 'node_modules/pi-clankers-worker-sdk')));
});

test('packed closure never treats a mismatched installed alias as absent', () => {
  const root = mkdtempSync(join(tmpdir(), 'clankers-packed-alias-'));
  try {
    writeFileSync(join(root, 'package.json'), JSON.stringify({optionalDependencies: {worker: 'npm:@example/sdk@1.2.3'}}));
    assert.equal(locatePackage(root, 'worker', true), undefined);
    const dir = join(root, 'node_modules/worker'); mkdirSync(dir, { recursive: true });
    for (const [name, version, error] of [['worker', '1.2.3', /identity/], ['@example/sdk', '1.2.4', /alias version/]] as const) {
      writeFileSync(join(dir, 'package.json'), JSON.stringify({name, version}));
      assert.throws(() => locatePackage(root, 'worker', true), error);
    }
  } finally { rmSync(root, {recursive: true, force: true}); }
});
