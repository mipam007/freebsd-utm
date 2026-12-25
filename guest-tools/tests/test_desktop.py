"""Desktop tests only use temporary executable stubs, never the real clipboard."""

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from utmguest import desktop


class ClipboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"DISPLAY": ":1", "PATH": tmp.name,
                                     "XDG_RUNTIME_DIR": tmp.name, "TEST": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        watch = patch.object(desktop, "SelectionMonitor", side_effect=desktop.Unavailable("test fallback"))
        self.monitor = watch.start()
        self.addCleanup(watch.stop)
        self.helper("xclip", """
if "-out" in sys.argv:
    data = path.read_bytes()
    sys.stdout.buffer.write(data)
    if os.getenv("FAIL"):
        sys.exit(1)
else:
    if os.getenv("FAIL"):
        sys.exit(1)
    path.write_bytes(sys.stdin.buffer.read())
    time.sleep(20)
""")

    def helper(self, name, script):
        executable = self.root / name
        executable.write_text(
            f"#!{sys.executable}\n"
            "import os, sys, time, pathlib\n"
            "path = pathlib.Path(os.environ['TEST']) / 'data'\n"
            "path.with_name('args').write_text(' '.join(sys.argv[1:]))\n"
            + script
        )
        executable.chmod(0o700)

    def clipboard(self, backend="x11"):
        clip = desktop.Clipboard(backend)
        self.addCleanup(clip.shutdown)
        return clip

    def test_event_backend_reads_only_selections_with_owner(self):
        self.monitor.side_effect = None
        watcher = self.monitor.return_value
        watcher.fd = 53
        watcher.owner = 0
        watcher.changed.return_value = True
        clip = self.clipboard()
        self.assertTrue(clip.reliable_empty)
        self.assertEqual(clip.event_fd, 53)
        self.assertTrue(clip.changed())
        self.assertIsNone(clip.read())
        self.assertFalse((self.root / 'args').exists())
        (self.root / 'data').write_bytes(b'local')
        watcher.owner = 1234
        self.assertEqual(clip.read(), b'local')
        os.environ["FAIL"] = "1"
        with self.assertRaisesRegex(RuntimeError, "could not read X11 selection"):
            clip.read()
        clip.close()
        watcher.close.assert_not_called()
        clip.shutdown()
        watcher.close.assert_called_once_with()
        self.assertIsNone(clip.event_fd)

    def wait_for_owner(self, text):
        # A cold VM may take longer than the initial process failure check.
        path = self.root / "data"
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if path.exists() and path.read_bytes() == text:
                return
            time.sleep(0.01)
        self.fail("clipboard helper did not publish data")

    def test_requirements(self):
        with self.assertRaises(RuntimeError):
            self.clipboard("unsupported")
        del os.environ["DISPLAY"]
        with self.assertRaisesRegex(RuntimeError, "DISPLAY"):
            self.clipboard()

    def test_utf8_foreground_owner_and_cleanup(self):
        clip = self.clipboard()
        text = "Příliš žluťoučký kůň\r\n$(uname)\n".encode()
        clip.write(text)
        self.wait_for_owner(text)
        owner = clip._owner
        self.assertIn("-quiet", (self.root / "args").read_text())
        self.assertIsNone(owner.poll())
        self.assertEqual(clip.read(), text)
        self.assertIn("-selection clipboard -target UTF8_STRING", (self.root / "args").read_text())
        clip.write(b"x" * 1048576)
        self.wait_for_owner(b"x" * 1048576)
        self.assertIsNotNone(owner.poll())
        self.assertEqual(clip.read(), b"x" * 1048576)
        replacement = clip._owner
        clip.close()
        clip.close()
        self.assertIsNotNone(replacement.poll())

    def test_invalid_unavailable_and_empty_are_distinct(self):
        clip = self.clipboard()
        self.assertIsNone(clip.read())
        path = self.root / "data"
        path.write_bytes(b"")
        self.assertEqual(clip.read(), b"")
        for data in (b"\xff", b"hello\0", b"x" * 1048577):
            path.write_bytes(data)
            self.assertIsNone(clip.read())
            with self.assertRaises(RuntimeError):
                clip.write(data)
        path.write_bytes(b"prefix of failed command")
        os.environ["FAIL"] = "1"
        self.assertIsNone(clip.read())
        with self.assertRaises(RuntimeError):
            clip.write(b"x" * 1048576)

    def test_frozen_helpers_timeout(self):
        self.helper("xclip", "time.sleep(20)\n")
        clip = self.clipboard()
        with patch.object(desktop, "_TIMEOUT", 0.1):
            self.assertIsNone(clip.read())
            with self.assertRaises(RuntimeError):
                clip.write(b"x" * 1048576)
