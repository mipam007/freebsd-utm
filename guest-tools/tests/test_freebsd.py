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
import termios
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
    def tty(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        return slave

    def test_inherited_spice_descriptor_raw_nonblocking_and_cleanup(self):
        slave = self.tty()
        original = termios.tcgetattr(slave)
        fd = os.dup(slave)
        os.set_inheritable(fd, True)
        with patch.object(device, 'SPICE', os.ttyname(slave)), \
                patch.object(device, 'sys', platform='freebsd15'), \
                patch.object(device, '_spice_busy') as busy:
            with device.channel(fd) as opened:
                self.assertEqual(opened, fd)
                self.assertFalse(os.get_inheritable(fd))
                self.assertFalse(os.get_blocking(fd))
                current = termios.tcgetattr(fd)
                self.assertFalse(current[0] & (termios.ICRNL | termios.IXON))
                self.assertFalse(current[3] & (termios.ICANON | termios.ECHO))
                if hasattr(termios, 'B115200') and max(original[4:6]) <= termios.B115200:
                    self.assertEqual(current[4:6], [termios.B115200] * 2)
            busy.assert_not_called()
        self.assertEqual(termios.tcgetattr(slave), original)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_refuse_inherited_stdio_other_tty_file_and_read_only(self):
        with patch.object(os, 'close', side_effect=AssertionError('closed stdio')):
            for fd in (-1, 0, 1, 2):
                with self.subTest(fd=fd), self.assertRaisesRegex(ValueError, 'at least 3'):
                    with device.channel(fd):
                        self.fail('accepted invalid descriptor')
        spice, other = self.tty(), self.tty()
        before = termios.tcgetattr(other)
        with patch.object(device, 'SPICE', os.ttyname(spice)), \
                patch.object(termios, 'tcsetattr', side_effect=AssertionError('changed an unrelated tty')):
            for fd, error in ((os.dup(other), 'not the SPICE tty'),
                              (os.open(os.devnull, os.O_RDWR), 'virtio_console tty'),
                              (os.open(os.ttyname(spice), os.O_RDONLY | os.O_NOCTTY), 'read and write')):
                with self.subTest(reason=error), self.assertRaisesRegex(ValueError, error):
                    with device.channel(fd):
                        self.fail('accepted wrong descriptor')
                with self.assertRaises(OSError):
                    os.fstat(fd)
        self.assertEqual(termios.tcgetattr(other), before)
        self.assertTrue(os.get_blocking(other))

    def test_busy_check_before_path_open_is_only_for_freebsd_spice(self):
        slave = self.tty()
        path = os.ttyname(slave)
        with tempfile.TemporaryDirectory() as root:
            alias = Path(root) / 'com.redhat.spice.0'
            alias.symlink_to(path)
            with patch.object(device, 'SPICE', str(alias)), \
                    patch.object(device, 'sys', platform='freebsd15'), \
                    patch.object(device, '_spice_busy', return_value=True) as busy:
                with patch.object(os, 'open', side_effect=AssertionError('opened busy tty')):
                    with self.assertRaisesRegex(RuntimeError, 'already open'):
                        with device.channel(path):
                            self.fail('accepted busy tty')
                busy.assert_called_once_with(os.path.realpath(path))
                for state in (False, None):
                    busy.return_value = state
                    with device.channel(str(alias)) as fd:
                        self.assertTrue(os.isatty(fd))
                busy.reset_mock()
                with device.channel(os.ttyname(self.tty())):
                    pass
                busy.assert_not_called()

    def test_refuse_failed_raw_mode_and_restore_original_settings(self):
        slave = self.tty()
        original = termios.tcgetattr(slave)
        get = termios.tcgetattr

        def locked(fd):
            attrs = get(fd)
            if not (attrs[3] & termios.ICANON):
                attrs[0] |= termios.IXON
            return attrs

        with patch.object(termios, 'tcgetattr', side_effect=locked):
            with self.assertRaisesRegex(RuntimeError, 'raw mode'):
                with device.channel(os.ttyname(slave)):
                    self.fail('accepted software flow control')
        self.assertEqual(get(slave), original)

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
