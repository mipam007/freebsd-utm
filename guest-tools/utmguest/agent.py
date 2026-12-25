"""Small single-user SPICE agent. Never execute commands received over SPICE."""
import logging
import struct
import time

from .wire import MAX_TEXT, CLIENT, SERVER, ProtocolError, encode

DATA, CAPS, GRAB, REQUEST, RELEASE = 4, 6, 7, 8, 9
DISCONNECTED, MAX_CLIPBOARD = 13, 14
DEMAND, SELECTION = 1 << 5, 1 << 6
LF, LIMIT_CAP, NO_FILES, NO_RELEASE = 1 << 8, 1 << 10, 1 << 13, 1 << 16
U32 = struct.Struct('<I')
PAIR = struct.Struct('<II')
TEXT, NONE = U32.pack(1), U32.pack(0)
_UNKNOWN = object()
log = logging.getLogger('utm-guest')


def validate(data):
    if len(data) > MAX_TEXT:
        raise ValueError('text exceeds the 1 MiB limit')
    if b'\0' in data:
        raise ValueError('NUL is not supported in clipboard text')
    try:
        data.decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError('clipboard content is not UTF-8') from None
    return data


class Agent:
    def __init__(self, desktop=None, probe=False):
        self.desktop = desktop
        self.probe = probe
        self.ours = NO_FILES
        if not probe:
            self.ours |= DEMAND | SELECTION | LF | LIMIT_CAP | NO_RELEASE
        self.out = bytearray()
        self.evented = isinstance(getattr(desktop, 'event_fd', None), int)
        self.published = False
        self.reset()
        self.baseline()
        self.send(CAPS, PAIR.pack(1, self.ours))

    def reset(self):
        self.peer = None
        self.limit = MAX_TEXT
        self.revision = 0
        self.pending = None
        self.owner = None
        self.value = None
        self.release_desktop()
        self.last = _UNKNOWN

    def baseline(self):
        # A watcher only needs to discard old notifications. Do not fetch
        # pre-existing text (which might be a one-time password) from X11.
        if self.desktop is None:
            return
        if self.evented:
            self.desktop.changed()
            self.last = None
            return
        try:
            self.last = self.desktop.read()
        except (OSError, RuntimeError):
            self.last = _UNKNOWN
            log.debug('Waiting for a reliable desktop clipboard baseline')

    def release_desktop(self):
        # Drop only the helper we started. Never clear another application's
        # clipboard owner, even if it replaced our helper since the last poll.
        if self.published:
            self.desktop.close()
            self.published = False

    def end_peer(self):
        # A partially written frame must not be resumed on a new connection.
        queued = bool(self.out)
        self.out.clear()
        self.reset()
        if queued:
            raise ConnectionError('SPICE disconnected mid-write, restart the session')

    @property
    def waiting_for_text(self):
        # A canceled request is retained only to consume its untagged reply.
        return self.owner == 'host' and self.pending is not None

    @property
    def enabled(self):
        return not self.probe and bool((self.peer or 0) & DEMAND)

    @property
    def prefix(self):
        return NONE if (self.peer or 0) & self.ours & SELECTION else b''

    def send(self, kind, body, port=CLIENT):
        log.debug('tx port=%d type=%d bytes=%d', port, kind, len(body))
        packet = b''.join(encode(port, kind, body))
        if len(self.out) + len(packet) > 3 * MAX_TEXT:
            raise ProtocolError('SPICE output queue full')
        self.out.extend(packet)

    def report(self):
        if self.peer is None:
            return 'Waiting for SPICE capabilities'
        return (f'SPICE peer=0x{self.peer:08x} '
                f'clipboard-by-demand={"yes" if self.peer & DEMAND else "no"} '
                f'selection={"yes" if self.peer & SELECTION else "no"} '
                f'owner={self.owner or "none"}')

    def receive(self, port, kind, body):
        log.debug('rx port=%d type=%d bytes=%d', port, kind, len(body))
        if kind == DISCONNECTED and port == SERVER:
            self.end_peer()
            log.info('SPICE client disconnected')
            return
        if port != CLIENT:
            return
        if kind == CAPS:
            if len(body) < 4 or len(body) % 4:
                raise ProtocolError('invalid capabilities')
            request = U32.unpack_from(body)[0]
            peer = U32.unpack_from(body, 4)[0] if len(body) >= 8 else 0
            # A request announces a new client, even if the mask is identical.
            # A response to our own announcement can follow without a reset.
            if self.peer is not None and (request or self.peer != peer):
                self.end_peer()
            if self.last is _UNKNOWN and self.desktop:
                self.baseline()
            self.peer = peer
            if request:
                self.send(CAPS, PAIR.pack(0, self.ours))
            log.info(self.report())
            return
        if not self.enabled:
            return
        if kind == MAX_CLIPBOARD and len(body) == 4:
            limit = struct.unpack('<i', body)[0]
            self.limit = MAX_TEXT if limit < 0 else min(MAX_TEXT, limit)
            if self.owner == 'guest' and len(self.value) > self.limit:
                self.clear()
            return
        if kind not in (DATA, GRAB, REQUEST, RELEASE):
            return
        if self.prefix:
            if len(body) < 4 or body[0] != 0:
                log.debug('Ignoring non-CLIPBOARD or truncated selection, type=%d bytes=%d',
                          kind, len(body))
                return  # Ignore other selections, e.g. X11 PRIMARY.
            body = body[4:]
        if kind == GRAB and len(body) % 4 == 0:
            # No serial field: GRAB_SERIAL is not advertised by this agent.
            waiting = self.waiting_for_text
            self.release_desktop()
            self.revision += 1
            self.owner = None
            self.value = None
            if any(t == 1 for (t,) in struct.iter_unpack('<I', body)):
                self.owner = 'host'
                if self.pending is not None and not waiting:
                    # The old request was canceled. Bound the wait for its
                    # late reply from the time the new text is actually wanted.
                    self.requested_at = time.monotonic()
                self.request()
        elif kind == REQUEST and len(body) == 4:
            payload = NONE
            if body == TEXT and self.owner == 'guest':
                payload = TEXT + self.value
            self.send(DATA, self.prefix + payload)
        elif kind == DATA and self.pending is not None:
            revision, self.pending = self.pending, None
            if self.owner != 'host':
                return
            if revision != self.revision:
                self.request()
                return
            if body[:4] != TEXT:
                self.owner = None
                return
            try:
                self.value = validate(body[4:])
            except ValueError as exc:
                self.owner = None
                log.warning('Rejected host text: %s', exc)
                return
            self.write_desktop(self.value)
        elif kind == RELEASE and not body and self.owner == 'host':
            self.clear()

    def request(self):
        # Serialize requests. A late reply cannot overwrite a newer local copy.
        if self.pending is None:
            self.pending = self.revision
            self.requested_at = time.monotonic()
            self.send(REQUEST, self.prefix + TEXT)

    def check_timeout(self, now):
        if self.waiting_for_text and now - self.requested_at > 20:
            # No request ID in vdagent. A retry in the same stream could
            # attribute a late reply to a different copy operation.
            raise TimeoutError('no clipboard reply for 20 s, restart the session')

    def write_desktop(self, data):
        if self.desktop:
            try:
                self.desktop.write(data)
                self.published = True
                self.last = data
            except (OSError, RuntimeError):
                log.warning('Desktop clipboard write failed')

    def copy(self, data, from_desktop=False):
        if not self.enabled:
            raise RuntimeError('SPICE clipboard is not negotiated')
        validate(data)
        if len(data) > self.limit:
            raise ValueError('text exceeds the limit set by the host')
        self.send(GRAB, self.prefix + TEXT)
        self.revision += 1
        self.value = data
        self.owner = 'guest'
        if not from_desktop:
            self.write_desktop(data)
        else:
            self.release_desktop()

    def clear(self):
        if self.owner == 'guest' and self.enabled:
            self.send(RELEASE, self.prefix)
        self.release_desktop()
        self.revision += 1
        self.owner = None
        self.value = None

    def poll_desktop(self):
        if not self.desktop:
            return
        # A new owner while awaiting host data is a newer local operation.
        # Owner=0 can just mean our helper exited after the host's GRAB.
        if self.waiting_for_text and not (
                self.evented and self.desktop.has_selection_owner is True):
            return
        try:
            data = self.desktop.read()
        except (OSError, RuntimeError):
            log.debug('Desktop clipboard temporarily unavailable')
            return
        if data is None:
            # xclip can also return no text on timeout. A subsequent read of
            # the previous value must not announce it as a new local copy.
            if getattr(self.desktop, 'reliable_empty', False) is True:
                self.last = None
            if self.owner == 'guest':
                self.clear()
            return
        if self.last is _UNKNOWN:
            self.last = data
            return
        if data == self.last and (not self.evented or self.owner is not None):
            return
        self.last = data
        if not self.enabled:
            return
        if len(data) > self.limit:
            if self.owner == 'guest':
                self.clear()
        else:
            self.copy(data, from_desktop=True)
