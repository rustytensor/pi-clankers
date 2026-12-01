import assert from 'node:assert/strict';
import { existsSync, lstatSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';

// npm <=11 returns a one-element array. npm 12 keys the record by name.
export function packedFilename(stdout, expected) {
  const output = JSON.parse(stdout);
  if (!Array.isArray(output)) assert.deepEqual(Object.keys(output), [expected.name]);
  const records = Object.values(output);
  assert.equal(records.length, 1);
  const [{ name, version, filename }] = records;
  assert.equal(name, expected.name);
  assert.equal(version, expected.version);
  assert(typeof filename === 'string' && /^[A-Za-z0-9_.-]+\.tgz$/.test(filename));
  return filename;
}

export function locatePackage(base, name, optional = false) {
  // Discover metadata, not an entry point: ESM-only exports need no require main.
  assert(/^(?:@[A-Za-z0-9_.-]+\/)?[A-Za-z0-9_.-]+$/.test(name) && name !== '.' && name !== '..');
  base = realpathSync(base);
  const meta = JSON.parse(readFileSync(join(base, 'package.json'), 'utf8'));
  const deps = { ...meta.dependencies, ...meta.optionalDependencies, ...meta.peerDependencies };
  assert(Object.hasOwn(deps, name), 'Only declared installed dependencies: ' + name);
  const spec = deps[name];
  let expectedName = name, exactVersion;
  if (spec.startsWith('npm:')) {
    // Accept only exact alias declarations. A tag/range is not a reviewed identity.
    const match = /^npm:((?:@[\w.-]+\/)?[\w.-]+)@(\d+\.\d+\.\d+)$/.exec(spec);
    assert(match, 'Expected an exactly pinned npm alias: ' + name);
    [, expectedName, exactVersion] = match;
  }
  const paths = createRequire(join(base, 'package.json')).resolve.paths(name) ?? [];
  // Restrict Node's paths to at most twenty ordinary physical ancestors. Never
  // consult NODE_PATH, global/user-profile paths, scan directories or import code.
  let dir = base;
  for (let i = 0; i < 20; i++, dir = dirname(dir)) {
    const search = join(dir, 'node_modules');
    if (paths.includes(search)) {
      const candidate = join(search, name);
      if (existsSync(candidate)) {
        const root = realpathSync(candidate), metadata = join(root, 'package.json');
        assert(statSync(root).isDirectory() && lstatSync(metadata).isFile() && realpathSync(metadata) === metadata, 'Physical package root/metadata required');
        assert(statSync(metadata).size <= 1024 * 1024, 'Bounded package metadata');
        const installed = JSON.parse(readFileSync(metadata, 'utf8'));
        assert.equal(installed.name, expectedName, 'Nearest installed package metadata identity');
        if (exactVersion) assert.equal(installed.version, exactVersion, 'Pinned npm alias version');
        return root;
      }
    }
    if (dir === dirname(dir)) break;
  }
  if (optional) return undefined;
  throw Error('Installed declared package missing: ' + name);
}
