"""In the new Bwrap namespaces only: no checkout, host home or external network."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

version = subprocess.check_output(['/usr/bin/pi', '--version'], text=True).strip()
assert version == '1.7.0', version
assert [name for _, name in socket.if_nameindex()] == ['lo']
for mode in ('regular', 'fullscreen'):
    root = Path('/tmp') / mode
    root.mkdir(mode=0o700)
    evidence = root / 'evidence'
    evidence.mkdir()
    st = root.stat()
    (evidence / 'parent-approval.json').write_text(json.dumps(dict(
        guard='parent-approved', root=str(root), uid=os.getuid(), dev=st.st_dev, ino=st.st_ino)))
    subprocess.run(['/usr/bin/node', '/gate/package/test/fixtures/workflow-recovery-sdk-acceptance.mjs',
                    str(root), mode, '/usr/lib/pi-coding-agent'], check=True)
    read = lambda name: json.loads((evidence / (name + '.json')).read_text())
    result, transport, pty = read('result'), read('transport'), read('pty-result')
    assert result['ok'] and transport['ok'] and pty['ok'] and pty['freshExit'] == 0
    print(json.dumps(dict(commit=sys.argv[1], tarballSha256=sys.argv[2], version=version, mode=mode,
                          source=result['old'], child=result['child'], exit=transport['oldProof']['processExit'],
                          bindingHash=transport['oldProof']['bindingHash'], requests=len(transport['requests']),
                          implementation=read('implementation')['requestHash'], application=read('application')['app']['requestHash'],
                          publication=pty['publication'],
                          remaining=pty['remaining'])), flush=True)
