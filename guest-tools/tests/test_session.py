"""Integration with a real POSIX pseudo-terminal and a simulated SPICE peer."""
import contextlib
import os
import pty
import select
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from utmguest import device, local, session
from test_spice import packet, words

PROGRAM = os.environ.get('UTM_TEST_PROGRAM', str(Path(__file__).resolve().parents[1] / 'utm-guest'))


def read_exact(fd, n):
    value = bytearray()
    while len(value) < n:
        if not select.select([fd], [], [], 4)[0]:
            raise TimeoutError('no message from tested agent')
        b = os.read(fd, n - len(value))
        if not b:
            raise ConnectionError('EOF')
        value.extend(b)
    return bytes(value)


def receive(fd):
    hdr = read_exact(fd, 8)
    port, size = struct.unpack('<II', hdr)
    if port != 1 or size > 2048:
        raise ValueError(f'bad chunk {port} {size}')
    return hdr + read_exact(fd, size)


class PollTests(unittest.TestCase):
    def test_x_selection_beats_late_spice_data_in_same_poll(self):
        serial, watch = 13, 14
        desktop = Mock(event_fd=watch, has_selection_owner=True)
        desktop.read.return_value = b'new local'
        io = Mock()
        io.read.side_effect = [
            packet(6, words(0, 0x60)) + packet(7, words(0, 1)),
            packet(4, words(0, 1) + b'stale host'),
            packet(8, words(0, 1)),
        ]
        io.write.side_effect = lambda fd, data: len(data)
        events = iter([
            [(serial, select.POLLOUT)],
            [(serial, select.POLLIN)],
            [(serial, select.POLLOUT)],
            [(serial, select.POLLIN), (watch, select.POLLIN)],
            [(serial, select.POLLOUT)],
            [(serial, select.POLLIN)],
            [(serial, select.POLLOUT)],
            [(serial, select.POLLHUP)],
        ])

        def ready(timeout):
            batch = next(events)
            desktop.changed.return_value = watch in dict(batch)
            return batch

        poller = Mock()
        poller.poll.side_effect = ready
        with patch('utmguest.desktop.Clipboard', return_value=desktop), \
                patch.object(local, 'listener', return_value=contextlib.nullcontext()), \
                patch.object(session, 'channel', return_value=contextlib.nullcontext(serial)), \
                patch.object(session, 'os', io), patch.object(select, 'poll', return_value=poller):
            with self.assertRaisesRegex(ConnectionError, 'disconnected'):
                session.session('unused', backend='x11')
        desktop.write.assert_not_called()
        self.assertEqual(io.write.call_args.args[1], packet(4, words(0, 1) + b'new local'))

    def test_watcher_reads_only_changes_and_disconnect_precedes_writes(self):
        serial, watch = 13, 14
        desktop = Mock(event_fd=watch, reliable_empty=True, has_selection_owner=False)
        desktop.read.return_value = b'guest'
        io = Mock()
        io.read.side_effect = [
            packet(6, words(1, 0x35077)),
            packet(7, words(0, 1)),
            packet(4, words(0, 1)+b'host'),
            packet(8, words(0, 1)),
            packet(13, b'', port=2),
        ]
        io.write.side_effect = lambda fd, data: len(data)
        events = iter([
            (serial, select.POLLOUT),  # Initial CAPS
            (serial, select.POLLIN),
            (serial, select.POLLOUT),  # CAPS reply
            (serial, select.POLLIN),   # Host GRAB
            (watch, select.POLLIN),    # Ignore changes while waiting for DATA
            (serial, select.POLLOUT),  # REQUEST
            (serial, select.POLLIN),   # Host DATA
            (watch, select.POLLIN),    # Local copy
            (serial, select.POLLOUT),  # GRAB
            (serial, select.POLLIN),   # Host requests guest text
            (serial, select.POLLIN | select.POLLOUT),  # Disconnect before reply
        ])

        def ready(timeout):
            event = next(events)
            desktop.changed.return_value = event[0] == watch
            return [event]

        poller = Mock()
        poller.poll.side_effect = ready
        with patch('utmguest.desktop.Clipboard', return_value=desktop), \
                patch.object(local, 'listener', return_value=contextlib.nullcontext()), \
                patch.object(session, 'channel', return_value=contextlib.nullcontext(serial)), \
                patch.object(session, 'os', io), patch.object(select, 'poll', return_value=poller):
            with self.assertRaisesRegex(ConnectionError, 'mid-write'):
                session.session('unused', backend='x11')
        poller.register.assert_any_call(watch, select.POLLIN)
        desktop.read.assert_called_once_with()
        desktop.write.assert_called_once_with(b'host')
        desktop.shutdown.assert_called_once_with()
        self.assertEqual([call.args[1] for call in io.write.call_args_list], [
            packet(6, words(1, 0x12560)), packet(6, words(0, 0x12560)),
            packet(8, words(0, 1)), packet(7, words(0, 1)),
        ])


class PseudoTerminalTests(unittest.TestCase):
    def setUp(self):
        self.master, self.slave = pty.openpty()
        self.addCleanup(os.close, self.slave)
        self.addCleanup(os.close, self.master)
        self.path = os.ttyname(self.slave)
        self.attrs = termios.tcgetattr(self.slave)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = patch.dict(os.environ, {'HOME': self.tmp.name})
        home.start()
        self.addCleanup(home.stop)

    def test_device_raw_full_byte_range_and_restore_on_exception(self):
        data = bytes(range(256))
        with self.assertRaisesRegex(ValueError, 'intentional'):
            with device.channel(self.path) as fd:
                os.write(self.master, data)
                self.assertEqual(read_exact(fd, len(data)), data)
                os.write(fd, data)
                self.assertEqual(read_exact(self.master, len(data)), data)
                raise ValueError('intentional')
        self.assertEqual(termios.tcgetattr(self.slave), self.attrs)

    def start(self, action, *options):
        process = subprocess.Popen([sys.executable, PROGRAM, action, '--device', self.path, *options],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)

        def finish():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

        self.addCleanup(finish)
        return process

    def test_probe_with_real_cli(self):
        proc = self.start('probe', '--verbose')
        self.assertEqual(receive(self.master), packet(6, words(1, 0x2000)))
        response = packet(6, words(1, 0x35077))
        os.write(self.master, response[:9])
        time.sleep(0.01)
        os.write(self.master, response[9:] + packet(7, words(0, 1)))
        self.assertEqual(receive(self.master), packet(6, words(0, 0x2000)))
        out, err = proc.communicate(timeout=4)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn(b'clipboard-by-demand=yes', out)
        self.assertEqual(termios.tcgetattr(self.slave), self.attrs)
        self.assertFalse((Path.home()/'.utm-guest').exists())

    def test_probe_timeout_and_restore(self):
        proc = self.start('probe', '--timeout', '1')
        receive(self.master)
        out, err = proc.communicate(timeout=4)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(b'no SPICE capabilities', err)
        self.assertEqual(termios.tcgetattr(self.slave), self.attrs)

    def test_control_and_real_tty_using_socketpairs(self):
        # Use paired UNIX streams for local IPC, without a filesystem bind.
        notification, notify = socket.socketpair()
        pending = []
        errors = []

        class FakeListener:
            def fileno(self):
                return notification.fileno()

            def accept(self):
                if notification.recv(1) == b'!':
                    raise KeyboardInterrupt
                return pending.pop(0), None

        def command(op, content=b''):
            sock, conn = socket.socketpair()
            pending.append(conn)
            with sock:
                sock.settimeout(4)
                notify.sendall(b'+')
                sock.sendall(op + content)
                sock.shutdown(socket.SHUT_WR)
                return local._read(sock)

        def serve():
            try:
                session.session(self.path)
            except KeyboardInterrupt:
                pass
            except BaseException as exc:
                errors.append(exc)

        with notification, notify, patch.object(local, 'listener',
                                               return_value=contextlib.nullcontext(FakeListener())):
            worker = threading.Thread(target=serve, daemon=True)
            worker.start()
            try:
                self.assertEqual(receive(self.master), packet(6, words(1, 0x12560)))
                os.write(self.master, packet(6, words(1, 0x35077)))
                self.assertEqual(receive(self.master), packet(6, words(0, 0x12560)))
                self.assertIn(b'clipboard-by-demand=yes', command(b'S'))
                self.assertTrue(command(b'P').startswith(b'-'))
                os.write(self.master, packet(7, words(0, 1)))
                self.assertEqual(receive(self.master), packet(8, words(0, 1)))
                text = 'Příliš žluťoučký kůň\n'.encode() + b'\x11\x13\r'
                os.write(self.master, packet(4, words(0, 1) + text))
                for _ in range(10):
                    result = command(b'P')
                    if result.startswith(b'+'):
                        break
                    time.sleep(0.01)
                self.assertEqual(result, b'+' + text)
                self.assertEqual(command(b'C', b'back'), b'+')
                self.assertEqual(receive(self.master), packet(7, words(0, 1)))
                os.write(self.master, packet(8, words(0, 1)))
                self.assertEqual(receive(self.master), packet(4, words(0, 1) + b'back'))
                self.assertIn(b'backend=cli', command(b'S'))
                self.assertEqual(command(b'X'), b'+')
                self.assertEqual(receive(self.master), packet(9, words(0)))
                self.assertTrue(command(b'P').startswith(b'-'))
                self.assertEqual(command(b'Q'), b'+')
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
            finally:
                if worker.is_alive():
                    notify.sendall(b'!')
                worker.join(timeout=3)
                for conn in pending:
                    conn.close()
                if errors:
                    raise errors[0]
                self.assertFalse(worker.is_alive())
        self.assertEqual(termios.tcgetattr(self.slave), self.attrs)

    def test_full_cli_with_named_socket(self):
        try:
            socket.socket(socket.AF_UNIX).close()
        except PermissionError:
            self.skipTest('environment prohibits named UNIX sockets')
        proc = self.start('run')
        receive(self.master)
        os.write(self.master, packet(6, words(1, 0x20)))
        receive(self.master)
        path = Path.home()/'.utm-guest'/'clipboard.sock'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for args, content, expected in [('copy', b'guest', b''), ('paste', b'', b'guest')]:
            output = subprocess.run([sys.executable, PROGRAM, args], input=content,
                                    capture_output=True, check=True, timeout=5)
            self.assertEqual(output.stdout, expected)
        self.assertEqual(receive(self.master), packet(7, words(1)))
        os.write(self.master, packet(8, words(1)))
        self.assertEqual(receive(self.master), packet(4, words(1) + b'guest'))
        proc.terminate()
        proc.communicate(timeout=4)
        self.assertFalse(path.exists())
        self.assertEqual(termios.tcgetattr(self.slave), self.attrs)

    def test_reject_unsafe_socket_parent(self):
        d = Path.home()/'.utm-guest'
        d.mkdir()
        d.chmod(0o755)
        with self.assertRaises(PermissionError):
            local.directory()
        d.rmdir()
        d.symlink_to(Path.home())
        with self.assertRaises(PermissionError):
            local.directory()
