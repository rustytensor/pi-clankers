"""Specialize the historical workflow acceptance fixtures in a disposable copy.
Keep their crash attestation, negative tests, real TUI input and sealed SDK
assertions in one place. Refuse unrecognized fixture shapes.
"""
from pathlib import Path
import sys

folder = Path(sys.argv[1])


def replace(old, new, count=1):
    global text
    assert text.count(old) == count, (path, old)
    text = text.replace(old, new)


def replace_between(first, after, replacement):
    # Use recognizable section boundaries, not source line numbers.
    assert text.count(first) == 1 and text.count(after) == 1
    replace(text[text.index(first):text.index(after, text.index(first))], replacement)


path = folder / 'workflow-recovery-host-fixture.ts'
text = path.read_text()
replace("[await import(sdkUrl), await import('@earendil-works/pi-coding-agent')]", "[await import('@earendil-works/pi-coding-agent')]")
replace('executable: process.execPath', "executable: '/usr/bin/node'", 2)
replace("import { join }", "import { realpathSync } from 'node:fs';\nimport { join }")
replace('  await watchSDK();\n  let clankersCommand', "  assert.equal(realpathSync('/proc/self/exe'), '/usr/lib/pi-coding-agent/pi');\n  assert(process.stdin.isTTY && process.stdout.isTTY);\n  await watchSDK();\n  let clankersCommand")
replace("const sdkUrl = process.env.WORKFLOW_RECOVERY_SDK!;", '')
# No standalone SDK entry point (the CLI extension loader disallows top-level await).
marker = "\nif (process.argv.includes('--sdk')) {"
assert text.count(marker) == 1
text = text[:text.index(marker)]
path.write_text(text)

path = folder / 'workflow-recovery-host-pty.py'
text = path.read_text()
replace_between('    args = [\n        config["node"]', '        master, slave = pty.openpty()', '    assert mode in ("regular", "fullscreen")\n    if mode in ("regular", "fullscreen"):\n')
replace('        args += [\n            config["cli"],', '        args = [\n            "/usr/bin/pi", "--no-mcp",')
replace('        "WORKFLOW_RECOVERY_SDK": config["sdk"],\n', '')
replace('    launch("old")', '    from project_writes import ProjectWrites\n    writes = ProjectWrites(root)\n    launch("old")')
replace('        key(b"\\r", "HOST separate application approval only now")', '        writes.before_approval()\n        key(b"\\r", "HOST separate application approval only now")')
replace('    report["ok"] = True', '    report["publication"] = writes.finish()\n    report["ok"] = True')
path.write_text(text)

path = folder / 'workflow-recovery-sdk-acceptance.mjs'
text = path.read_text()
replace("import { workflowHash } from '../../workflow-model.ts';", "import { createJiti } from 'jiti';\nconst {workflowHash} = createJiti(import.meta.url)('../../workflow-model.ts');")
replace("assert(['sdk', 'regular', 'fullscreen'].includes(mode));", "assert(['regular', 'fullscreen'].includes(mode));")
replace("'1.0.2'", "'1.7.0'", 3)
replace_between('const require = createRequire', 'const fixture = ', '')
replace_between('const sdk = pathToFileURL', 'const sourceRoot = ', '')
replace_between('  // Fixture-local preload', "  put('source-fingerprint.json'", '')
replace('root, mode, origin, sdk, cli, fixture, python, loader, node: process.execPath', 'root, mode, origin, fixture, python')
replace("if (controllerClosed) throw Error('Controller closed before ' + label);", "if (controllerClosed) throw Error('Controller closed before ' + label + ': ' + JSON.stringify(read('pty-result.json')));")
path.write_text(text)
