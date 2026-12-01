"""Independent Linux inotify witness for the two-directory controlled project."""
import ctypes
import hashlib
import os
from pathlib import Path
import re
import struct


class ProjectWrites:
    def __init__(self, root):
        self.work = Path(root) / 'work'
        self.src = self.work / 'src'
        self.assert_tree(b'export const value = 1;\n')
        libc = ctypes.CDLL(None, use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        assert self.fd >= 0
        # MODIFY, ATTRIB, CLOSE_WRITE, MOVED_FROM/TO, CREATE/DELETE, DELETE/MOVE_SELF
        self.wds = {libc.inotify_add_watch(self.fd, os.fsencode(p), 0xfce): p
                    for p in (self.work, self.src)}
        assert len(self.wds) == 2 and min(self.wds) >= 0

    def assert_tree(self, expected):
        assert sorted(self.work.iterdir()) == [self.src]
        assert sorted(p.name for p in self.src.iterdir()) == ['bug.js', 'untouched.txt']
        assert (self.src / 'untouched.txt').read_bytes() == b'UNRELATED_USER_BYTES\n'
        assert (self.src / 'bug.js').read_bytes() == expected

    def events(self):
        events = []
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return events
            pos = 0
            while pos < len(data):
                wd, mask, cookie, n = struct.unpack_from('iIII', data, pos)
                pos += 16
                name = os.fsdecode(data[pos:pos+n].rstrip(b'\0'))
                pos += n
                assert wd in self.wds, 'lost filesystem event (overflow or invalid watch)'
                events.append((self.wds[wd], mask, cookie, name))
                assert len(events) <= 100, 'unexpected project write volume'

    def before_approval(self):
        self.assert_tree(b'export const value = 1;\n')
        events = self.events()
        assert not events, f'project mutation before application approval: {events}'

    def finish(self):
        events = self.events()
        os.close(self.fd)
        assert [e[1] for e in events] == [0x100, 2, 8, 0x40, 0x80], events
        assert all(e[0] == self.src for e in events), events
        tmp = events[0][3]
        assert re.fullmatch(r'\.bug\.js\.coding-\d+-[0-9a-f-]+\.tmp', tmp)
        assert [e[3] for e in events] == [tmp]*4 + ['bug.js']
        assert events[-2][2] == events[-1][2] != 0, 'unpaired publication rename'
        self.assert_tree(b'export const value = 3;\n')
        return {'preApprovalEvents': 0, 'publicationCount': 1, 'path': 'src/bug.js',
                'sha256': hashlib.sha256((self.src / 'bug.js').read_bytes()).hexdigest()}
