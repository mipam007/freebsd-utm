"""Wire vectors, hostile/fragmented inputs, negotiation and ownership changes."""
import random
import struct
import unittest
from unittest.mock import Mock

from utmguest import wire
from utmguest.agent import Agent, validate


def words(*v):
    return struct.pack('<' + 'I'*len(v), *v)


def packet(kind, data, port=1):
    return struct.pack('<IIIIQI', port, 20+len(data), 1, kind, 0, len(data)) + data


def take(a):
    data = bytes(a.out)
    a.out.clear()
    return data


class WireTests(unittest.TestCase):
    def test_wire_vector(self):
        blob = bytes.fromhex('01000000 18000000 01000000 07000000 '
                             '0000000000000000 04000000 01000000')
        self.assertEqual(list(wire.encode(1, 7, words(1))), [blob])
        dec = wire.Decoder()
        got = []
        for b in blob:
            got.extend(dec.feed(bytes([b])))
        self.assertEqual(got, [(1, 7, words(1))])

    def test_interleaved_and_concatenated(self):
        a = packet(7, words(1))[8:]
        b = packet(4, words(1)+b'hello')[8:]
        dec = wire.Decoder()
        seq = words(1, 7) + a[:7] + packet(2, b'x', 2)
        seq += words(1, len(a)-7+len(b)) + a[7:] + b
        self.assertEqual(list(dec.feed(seq)),
                         [(2, 2, b'x'), (1, 7, words(1)), (1, 4, words(1)+b'hello')])

    def test_maximum_text_in_random_sized_reads(self):
        rng = random.Random(2468)
        text = words(0, 1) + b'X'*wire.MAX_TEXT
        chunks = list(wire.encode(1, 4, text))
        self.assertTrue(all(len(c) <= 2056 for c in chunks))
        stream = b''.join(chunks)
        dec = wire.Decoder()
        result = []
        off = 0
        while off < len(stream):
            n = rng.randint(1, 3000)
            result.extend(dec.feed(stream[off:off+n]))
            off += n
        self.assertEqual(result, [(1, 4, text)])
        self.assertFalse(dec.raw or any(dec.streams.values()))

    def test_reject_invalid_lengths_versions_ports(self):
        for bad in [words(3, 0), words(1, 0xffffffff), words(1, 20, 2, 7, 0, 0, 0),
                    words(1, 20, 1, 4, 0, 0, 0xffffffff)]:
            with self.assertRaises(wire.ProtocolError):
                list(wire.Decoder().feed(bad))

    def test_invalid_text(self):
        for data in (b'a\x00b', b'\x80', b'X'*(wire.MAX_TEXT+1)):
            with self.assertRaises(ValueError):
                validate(data)


class AgentTests(unittest.TestCase):
    def agent(self, caps=0x35077, **options):
        a = Agent(**options)
        hello = take(a)
        self.assertEqual(hello, packet(6, words(1, a.ours)))
        # GRAB_SERIAL must not be enabled without a corresponding field.
        self.assertFalse(a.ours & 0x20000)
        a.receive(1, 6, words(1, caps))
        self.assertEqual(take(a), packet(6, words(0, a.ours)))
        return a

    def test_host_clipboard(self):
        for caps, prefix in [(0x35077, words(0)), (0x20, b'')]:
            a = self.agent(caps)
            a.receive(1, 7, prefix+words(2, 1))
            self.assertEqual(take(a), packet(8, prefix+words(1)))
            data = 'Příliš žluťoučký kůň\n'.encode()
            a.receive(1, 4, prefix+words(1)+data)
            self.assertEqual(a.value, data)
            self.assertEqual(take(a), b'')
            a.receive(1, 9, prefix)
            self.assertIsNone(a.value)

    def test_guest_by_demand(self):
        for caps, prefix in [(0x35077, words(0)), (0x20, b'')]:
            a = self.agent(caps)
            a.copy(b'local')
            self.assertEqual(take(a), packet(7, prefix+words(1)))
            a.receive(1, 8, prefix+words(2))
            self.assertEqual(take(a), packet(4, prefix+words(0)))
            a.receive(1, 8, prefix+words(1))
            self.assertEqual(take(a), packet(4, prefix+words(1)+b'local'))
            a.clear()
            self.assertEqual(take(a), packet(9, prefix))
            self.assertIsNone(a.value)

    def test_probe_handles_caps_without_payload(self):
        a = self.agent(probe=True)
        self.assertFalse(a.ours & 0x60)
        a.receive(1, 7, words(1))
        a.receive(1, 4, words(1) + b'no')
        self.assertFalse(a.out)
        self.assertIsNone(a.value)
        with self.assertRaises(RuntimeError):
            a.copy(b'no')

    def test_unnegotiated_wrong_port_selection_unsolicited(self):
        a = Agent()
        take(a)
        a.receive(1, 7, words(1))
        a.receive(2, 6, words(1, 0x60))
        self.assertFalse(a.enabled)
        a.receive(1, 6, words(0, 0x60))
        a.receive(2, 7, words(0, 1))
        a.receive(1, 7, words(1, 1))
        a.receive(1, 4, words(0, 1)+b'unsolicited')
        self.assertIsNone(a.value)
        self.assertEqual(take(a), b'')

    def test_request_timeout_and_stale_reply(self):
        a = self.agent()
        a.receive(1, 7, words(0, 1))
        self.assertEqual(take(a), packet(8, words(0, 1)))
        with self.assertRaises(TimeoutError):
            a.check_timeout(a.requested_at + 21)
        a.copy(b'new')
        a.receive(1, 4, words(0, 1)+b'old')
        self.assertEqual(a.value, b'new')
        self.assertEqual(take(a), packet(7, words(0, 1)))

    def test_regrab_without_release_and_two_host_copies(self):
        a = self.agent()
        a.copy(b'initial')
        take(a)
        a.receive(1, 7, words(0, 1))
        a.receive(1, 7, words(0, 1))
        self.assertEqual(take(a), packet(8, words(0, 1)))
        a.receive(1, 4, words(0, 1)+b'first')
        self.assertIsNone(a.value)
        self.assertEqual(take(a), packet(8, words(0, 1)))
        a.receive(1, 4, words(0, 1)+b'second')
        self.assertEqual(a.value, b'second')

    def test_host_limits_and_disconnect(self):
        a = self.agent()
        a.receive(1, 14, words(2))
        with self.assertRaises(ValueError):
            a.copy(b'abc')
        a.copy(b'ab')
        take(a)
        a.receive(2, 13, b'')
        self.assertIsNone(a.peer)
        self.assertIsNone(a.value)
        a.receive(1, 6, words(0, 0x20))
        a.copy(b'private')
        with self.assertRaises(ConnectionError):
            a.receive(2, 13, b'')
        self.assertFalse(a.out)

    def test_same_mask_new_client_forgets_copy_but_caps_reply_preserves_it(self):
        a = self.agent()
        a.receive(1, 14, words(8))
        a.copy(b'previous')
        take(a)
        a.receive(1, 6, words(0, 0x35077))
        a.receive(1, 8, words(0, 1))
        self.assertEqual(take(a), packet(4, words(0, 1)+b'previous'))
        a.receive(1, 6, words(1, 0x35077))
        self.assertEqual(take(a), packet(6, words(0, a.ours)))
        self.assertEqual(a.limit, wire.MAX_TEXT)
        self.assertIsNone(a.value)
        a.receive(1, 8, words(0, 1))
        self.assertEqual(take(a), packet(4, words(0, 0)))

    def test_same_mask_reconnect_refuses_half_written_text(self):
        a = self.agent()
        a.copy(b'previous')
        take(a)
        a.receive(1, 8, words(0, 1))
        del a.out[:7]
        with self.assertRaises(ConnectionError):
            a.receive(1, 6, words(1, 0x35077))
        self.assertFalse(a.out)
        self.assertIsNone(a.value)
        self.assertIsNone(a.peer)

    def test_canceled_host_request_ignores_timeout_and_late_data(self):
        a = self.agent()
        a.receive(1, 7, words(0, 1))
        self.assertEqual(take(a), packet(8, words(0, 1)))
        a.receive(1, 9, words(0))
        a.check_timeout(a.requested_at + 21)
        self.assertFalse(a.waiting_for_text)
        a.receive(1, 7, words(0, 1))
        self.assertFalse(a.out)
        a.receive(1, 4, words(0, 1)+b'late')
        self.assertIsNone(a.value)
        self.assertEqual(take(a), packet(8, words(0, 1)))
        a.receive(1, 4, words(0, 1)+b'latest')
        self.assertEqual(a.value, b'latest')

    def test_reconnect_cancels_pending_request(self):
        a = self.agent()
        a.receive(1, 7, words(0, 1))
        take(a)
        a.receive(1, 6, words(1, 0x35077))
        take(a)
        a.receive(1, 4, words(0, 1)+b'late')
        self.assertIsNone(a.value)
        self.assertIsNone(a.pending)
        a.receive(1, 7, words(0, 1))
        self.assertEqual(take(a), packet(8, words(0, 1)))

    def test_host_release_replacement_and_disconnect_drop_our_helper(self):
        for event in [(1, 9, words(0)), (1, 7, words(0, 2)), (2, 13, b'')]:
            with self.subTest(event=event):
                clipboard = Mock(event_fd=77, reliable_empty=True)
                a = self.agent(desktop=clipboard)
                a.receive(1, 7, words(0, 1))
                take(a)
                a.receive(1, 4, words(0, 1)+b'host')
                a.receive(*event)
                clipboard.close.assert_called_once_with()
                self.assertIsNone(a.value)
                self.assertFalse(a.out)
                clipboard.read.assert_not_called()

    def test_transient_desktop_failure_does_not_readvertise_old_content(self):
        clipboard = Mock(event_fd=None)
        clipboard.read.side_effect = [b'private', None, b'private',
                                      RuntimeError('private'), b'private', b'new']
        with self.assertLogs('utm-guest', level='DEBUG') as lines:
            a = self.agent(desktop=clipboard)
            for _ in range(4):
                a.poll_desktop()
                self.assertFalse(a.out)
            a.poll_desktop()
        self.assertNotIn('private', ''.join(lines.output))
        self.assertEqual(take(a), packet(7, words(0, 1)))
        self.assertEqual(a.value, b'new')

    def test_initially_empty_desktop_sends_first_text(self):
        for event_fd in (None, 42):
            with self.subTest(event_fd=event_fd):
                clipboard = Mock(event_fd=event_fd)
                clipboard.read.return_value = None
                a = self.agent(desktop=clipboard)
                clipboard.read.return_value = b'first'
                a.poll_desktop()
                self.assertEqual(take(a), packet(7, words(0, 1)))
                self.assertEqual(a.value, b'first')

    def test_no_watcher_startup_read_or_host_echo_including_reconnect(self):
        clipboard = Mock(event_fd=77, reliable_empty=True)
        a = self.agent(desktop=clipboard)
        clipboard.read.assert_not_called()
        a.receive(1, 7, words(0, 1))
        take(a)
        a.poll_desktop()
        clipboard.read.assert_not_called()
        a.receive(1, 4, words(0, 1)+b'once')
        clipboard.read.return_value = b'once'
        a.poll_desktop()
        self.assertFalse(a.out)
        clipboard.read.reset_mock()
        a.receive(1, 6, words(1, 0x35077))
        self.assertEqual(take(a), packet(6, words(0, a.ours)))
        clipboard.read.assert_not_called()
        clipboard.close.assert_called_once_with()
        a.poll_desktop()
        self.assertEqual(take(a), packet(7, words(0, 1)))

    def test_desktop_not_resent(self):
        clipboard = Mock()
        clipboard.read.return_value = b'preexisting'
        a = self.agent(desktop=clipboard)
        a.poll_desktop()
        self.assertFalse(a.out)
        a.receive(1, 7, words(0, 1))
        take(a)
        a.receive(1, 4, words(0, 1)+b'host')
        clipboard.write.assert_called_once_with(b'host')
        clipboard.read.return_value = b'host'
        a.poll_desktop()
        self.assertFalse(a.out)
        clipboard.read.return_value = b'guest'
        a.poll_desktop()
        self.assertEqual(take(a), packet(7, words(0, 1)))
        clipboard.read.return_value = None
        a.poll_desktop()
        self.assertEqual(take(a), packet(9, words(0)))
