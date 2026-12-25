"""SPICE VDI chunks and packed VDAgentMessage records. Little-endian, no padding."""
import struct

CLIENT, SERVER = 1, 2
CHUNK = struct.Struct('<II')
HEADER = struct.Struct('<IIQI')
MAX_TEXT = 1024 * 1024
MAX_PAYLOAD = MAX_TEXT + 8
CHUNK_SIZE = 2048
# Accept larger incoming chunks for alternate transports, but never allocate by
# trusting a length from the wire. Device reads are also bounded separately.
MAX_RX_CHUNK = MAX_PAYLOAD + HEADER.size


class ProtocolError(ValueError):
    pass


def encode(port, kind, body=b''):
    if port not in (CLIENT, SERVER) or len(body) > MAX_PAYLOAD:
        raise ProtocolError('invalid outgoing message')
    packet = HEADER.pack(1, kind, 0, len(body)) + body
    for start in range(0, len(packet), CHUNK_SIZE):
        fragment = packet[start:start + CHUNK_SIZE]
        yield CHUNK.pack(port, len(fragment)) + fragment


class Decoder:
    """Independent byte streams can be interleaved by the SPICE server."""
    def __init__(self):
        self.raw = bytearray()
        self.streams = {CLIENT: bytearray(), SERVER: bytearray()}

    def feed(self, data):
        self.raw.extend(data)
        offset = 0
        while len(self.raw) - offset >= CHUNK.size:
            port, n = CHUNK.unpack_from(self.raw, offset)
            if port not in self.streams or n > MAX_RX_CHUNK:
                raise ProtocolError(f'invalid VDI chunk (port={port}, length={n})')
            start = offset + CHUNK.size
            if len(self.raw) < start + n:
                break
            buf = self.streams[port]
            buf.extend(self.raw[start:start + n])
            offset = start + n
            consumed = 0
            while len(buf) - consumed >= HEADER.size:
                version, kind, _, size = HEADER.unpack_from(buf, consumed)
                if version != 1 or size > MAX_PAYLOAD:
                    raise ProtocolError(f'invalid message (version={version}, length={size})')
                pos = consumed + HEADER.size
                if len(buf) < pos + size:
                    break
                consumed = pos + size
                yield port, kind, bytes(buf[pos:consumed])
            del buf[:consumed]
        del self.raw[:offset]
