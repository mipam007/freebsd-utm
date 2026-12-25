"""Use libxcb against a small socketpair X11 peer. Never access a real clipboard."""
import ctypes as C
import select
import socket
import struct
import threading
import unittest
from unittest.mock import patch

from utmguest import x11watch as xw


def receive(sock, size):
    data = bytearray()
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise EOFError()
        data.extend(part)
    return bytes(data)


def respond(sock, seq, payload=b""):
    sock.sendall((struct.pack("=BBHI", 1, 0, seq, 0) + payload).ljust(32, b"\x00"))


def x_server(sock, subscriptions):
    # Minimal 11.0 setup, one screen. Deliberately omit all real display data.
    setup = receive(sock, 12)
    lengths = struct.unpack_from("=HH", setup, 6)
    receive(sock, sum((n + 3) & ~3 for n in lengths))
    info = struct.pack("=IIIIHH8B4x", 1, 0x200000, 0x1fffff, 0, 0, 65535,
                       1, 0, 0, 0, 32, 32, 8, 255)
    screen = struct.pack("=5I6HI4B", 75, 0, 0xffffff, 0, 0, 1920, 1200, 400,
                         250, 1, 1, 0, 0, 0, 24, 0)
    sock.sendall(struct.pack("=BBHHH", 1, 0, 11, 0, (len(info) + len(screen)) // 4) + info + screen)
    seq = 0
    while True:
        try:
            op, minor, n = struct.unpack("=BBH", receive(sock, 4))
        except EOFError:
            return
        body = receive(sock, n * 4 - 4)
        seq += 1
        if op == 98:  # QueryExtension
            assert body[4:].rstrip(b"\0") == b"XFIXES"
            respond(sock, seq, bytes([1, 138, 88, 140]))
        elif op == 138 and minor == 0:
            respond(sock, seq, struct.pack("=II", 1, 0))
        elif op == 16:  # InternAtom
            assert body[4:].rstrip(b"\0") == b"CLIPBOARD"
            respond(sock, seq, struct.pack("=I", 202))
        elif op == 138 and minor == 2:  # SelectSelectionInput
            subscriptions.append(struct.unpack("=III", body))
        elif op == 43:  # GetInputFocus, round trip after a checked void request
            respond(sock, seq)
        else:
            raise AssertionError((op, minor))


def notice(owner, selection=202, kind=88):
    return struct.pack('=BBHIIIII8x', kind, 0, 5, 75, owner, selection, 1, 1)


class SelectionMonitorTests(unittest.TestCase):
    def test_real_xcb_with_synthetic_x_server(self):
        try:
            api = xw._Bindings()
        except xw.Unavailable as exc:
            self.skipTest(str(exc))
        c, s = socket.socketpair()
        self.addCleanup(c.close)
        self.addCleanup(s.close)
        s.settimeout(4)
        connect = xw._func(C.CDLL("libxcb.so.1"), "xcb_connect_to_fd", xw.P, xw.I, xw.P)
        api.connect = lambda name, screen: connect(c.detach(), None)
        subscriptions, failures = [], []

        def serve():
            try:
                x_server(s, subscriptions)
            except Exception as exc:
                failures.append(exc)
                s.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            with patch.object(xw, "_Bindings", return_value=api):
                monitor = xw.SelectionMonitor()
            self.addCleanup(monitor.close)
            self.assertEqual(subscriptions, [(75, 202, 7)])
            self.assertFalse(monitor.changed())
            s.sendall(notice(1, selection=1) + notice(3, kind=88 | 128))
            self.assertFalse(monitor.changed())
            s.sendall(notice(11) + notice(12))
            self.assertTrue(select.select([monitor.fd], [], [], 1)[0])
            self.assertTrue(monitor.changed())
            self.assertEqual(monitor.owner, 12)
            self.assertFalse(monitor.changed())
            s.sendall(notice(0))
            self.assertTrue(monitor.changed())
            self.assertEqual(monitor.owner, 0)
            s.shutdown(socket.SHUT_WR)
            with self.assertRaises(ConnectionError):
                monitor.changed()
            monitor.close()
            thread.join(2)
            self.assertFalse(thread.is_alive())
        finally:
            if failures:
                raise failures[0]

    def test_bad_display(self):
        try:
            api = xw._Bindings()
        except xw.Unavailable as exc:
            self.skipTest(str(exc))
        api.connect = lambda *a: None
        with patch.object(xw, "_Bindings", return_value=api):
            with self.assertRaisesRegex(ConnectionError, "DISPLAY"):
                xw.SelectionMonitor()
