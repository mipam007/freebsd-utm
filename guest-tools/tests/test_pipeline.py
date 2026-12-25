"""SPICE peer over a pty, real session loop and an isolated xclip subprocess."""
import contextlib
import os
import pty
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_session import receive
from test_spice import packet, words
from utmguest import desktop, local, session, wire


class ClipboardPipelineTests(unittest.TestCase):
    def test_x11_roundtrip_without_echo(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        clip = root / 'clipboard'
        clip.write_bytes(b'pre-existing selection')
        helper = root / 'xclip'
        helper.write_text('''#!/bin/sh
set -eu
case "$*" in
    '-selection clipboard -target UTF8_STRING -out')
        /bin/cat "$CLIP" > "$CLIP.seen"
        exec /bin/cat "$CLIP.seen" ;;
    '-selection clipboard -target UTF8_STRING -in -quiet')
        /bin/cat > "$CLIP"
        exec /bin/sleep 30 ;;
    *) exit 1 ;;
esac
''')
        helper.chmod(0o700)
        env = {'DISPLAY': ':99', 'PATH': tmp.name, 'CLIP': str(clip)}
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        with patch.dict(os.environ, env, clear=True), \
                patch.object(desktop, 'SelectionMonitor', side_effect=desktop.Unavailable('test')), \
                patch.object(local, 'listener', return_value=contextlib.nullcontext()), \
                ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(session.session, os.ttyname(slave), backend='x11')
            try:
                self.assertEqual(receive(master), packet(6, words(1, 0x12560)))
                text = words(0, 1)
                os.write(master, packet(6, words(0, 0x60)) + packet(7, text))
                self.assertEqual(receive(master), packet(8, text))
                host = 'Mac žluťoučký kůň\n'.encode()
                os.write(master, packet(4, text + host))

                # Wait until xclip has actually read back our own publication.
                deadline = time.monotonic() + 4
                while (root / 'clipboard.seen').read_bytes() != host:
                    if time.monotonic() > deadline:
                        self.fail('host text did not reach the simulated X11 clipboard')
                    time.sleep(0.01)
                self.assertEqual(clip.read_bytes(), host)
                # No guest GRAB should precede this rejection of a spurious request.
                os.write(master, packet(8, text))
                self.assertEqual(receive(master), packet(4, words(0, 0)))

                guest = 'FreeBSD česká řeka\nřádek 2'.encode()
                (root / 'new').write_bytes(guest)
                (root / 'new').replace(clip)
                self.assertEqual(receive(master), packet(7, text))
                os.write(master, packet(8, text))
                self.assertEqual(receive(master), packet(4, text + guest))
            finally:
                # A bad port stops the loop deterministically on either BSD
                # or Linux without relying on pty hangup behaviour.
                os.write(master, words(99, 0))
                with self.assertRaisesRegex(wire.ProtocolError, 'port=99'):
                    worker.result(timeout=4)
