"""FreeBSD-specific diagnostics with simulated fstat, real ptys and socketpairs."""
import contextlib
import io
import os
from pathlib import Path
import pty
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from utmguest import device, local


HEADER = b'USER     CMD          PID   FD MOUNT      INUM MODE         SZ|DV R/W NAME\n'


class DoctorTests(unittest.TestCase):
    def test_fstat_distinguishes_idle_busy_and_unknown(self):
        target = '/dev/ttyV0.2'
        row = b'mipam    python3    10342    4 /dev        112 crw------- ttyV0.2 rw /dev/ttyV0.2\n'
        with patch.object(device.subprocess, 'run') as run:
            for status, output, error, expected in (
                (0, HEADER, b'', False),
                (0, HEADER + row, b'', True),
                (0, HEADER, b'partial results', None),
                (0, b'', b'', None),
                (1, HEADER, b'', None),
            ):
                run.return_value = subprocess.CompletedProcess([], status, output, error)
                self.assertIs(device._spice_busy(target), expected)
            self.assertEqual(run.call_args.args[0], ['/usr/bin/fstat', target])
            for exc in (FileNotFoundError(), subprocess.TimeoutExpired('fstat', 2)):
                run.side_effect = exc
                self.assertIsNone(device._spice_busy(target))

    def test_doctor_follows_symlink_and_never_opens_port(self):
        with tempfile.TemporaryDirectory() as root:
            port = Path(root) / 'com.redhat.spice.0'
            port.symlink_to('/dev/null')
            output = io.StringIO()
            with patch.object(device, 'SPICE', str(port)), \
                    patch.object(device, 'sys', platform='freebsd15', version='3.12'), \
                    patch.object(device, '_spice_busy', return_value=True) as busy, \
                    patch.object(device.os, 'access', side_effect=lambda _, mode: mode == os.R_OK), \
                    patch.object(device.shutil, 'which', return_value=None), \
                    patch.dict(os.environ, {}, clear=True), \
                    patch.object(device.os, 'open', side_effect=AssertionError('opened a device')), \
                    contextlib.redirect_stdout(output):
                device.doctor()
            busy.assert_called_once_with('/dev/null')
            text = output.getvalue()
            self.assertIn('read and write access', text)
            self.assertIn('already open', text)
            self.assertIn('without DISPLAY', text)
            self.assertNotIn('Use probe', text)

    def test_display_printed_without_control_sequences(self):
        output = io.StringIO()
        with patch.dict(os.environ, {'DISPLAY': ':1\x1b'}), \
                patch.object(device, '_spice_busy', return_value=None), \
                contextlib.redirect_stdout(output):
            device.doctor()
        self.assertIn(r"DISPLAY=':1\x1b'", output.getvalue())


class ChannelTests(unittest.TestCase):
    def test_refuse_qga_and_webdav_by_name_or_target_before_open(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ('DAV', 'QGA'):
                other = Path(root) / name
                other.symlink_to('/dev/null')
                with patch.object(device, name, str(other)), \
                        patch.object(device.os, 'open', side_effect=AssertionError('opened a device')):
                    for target in (str(other), '/dev/null'):
                        with self.subTest(name=name, target=target), self.assertRaises(ValueError):
                            with device.channel(target):
                                self.fail('accepted unrelated channel')

    def test_closed_stdin_can_be_reused_but_active_terminal_remains_protected(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        code = '''
import os, sys
from utmguest.device import channel
try:
    with channel(sys.argv[1]):
        raise AssertionError("current terminal accepted")
except ValueError as exc:
    assert "current terminal" in str(exc)
os.close(0)
with channel(sys.argv[1]) as fd:
    assert fd == 0
'''
        subprocess.run([sys.executable, '-c', code, os.ttyname(slave)],
                       cwd=Path(__file__).resolve().parents[1], stdin=slave, check=True, timeout=5)


class LocalReadTests(unittest.TestCase):
    def test_trickling_bytes_have_one_deadline(self):
        sock = Mock()
        sock.gettimeout.return_value = 1.0
        sock.recv.side_effect = [b'C', b'x', b'']
        with patch.object(local, 'monotonic', side_effect=[10, 10, 10.75, 11]):
            with self.assertRaisesRegex(TimeoutError, 'deadline'):
                local._read(sock)
        self.assertEqual(sock.recv.call_count, 2)
        self.assertEqual(sock.settimeout.call_args_list, [call(1), call(.25), call(1)])

    def test_socket_timeout_restored_for_reply(self):
        writer, reader = socket.socketpair()
        with writer, reader:
            reader.settimeout(1)
            writer.sendall(b'Chello')
            writer.shutdown(socket.SHUT_WR)
            self.assertEqual(local._read(reader), b'Chello')
            self.assertEqual(reader.gettimeout(), 1)
            reader.sendall(b'+')
            self.assertEqual(writer.recv(1), b'+')
