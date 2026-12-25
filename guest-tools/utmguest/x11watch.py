"""XFIXES clipboard notifications via libxcb. The X server handles authorization.

Keep a private connection for events only. xclip handles the ICCCM selection
transfer, including INCR. Starting the watcher never requests clipboard bytes.
"""
import ctypes as C
import struct
from contextlib import contextmanager


class Unavailable(RuntimeError):
    """The desktop can still fall back to periodic xclip queries."""


class _Iterator(C.Structure):
    _fields_ = [('data', C.c_void_p), ('rem', C.c_int), ('index', C.c_int)]


class _Cookie(C.Structure):
    _fields_ = [('sequence', C.c_uint)]


P, I, U = C.c_void_p, C.c_int, C.c_uint32


def _func(lib, name, result, *args):
    f = getattr(lib, name)
    f.restype = result
    f.argtypes = args
    return f


class _Bindings:
    def __init__(self):
        try:
            core = C.CDLL('libxcb.so.1')
            fixes = C.CDLL('libxcb-xfixes.so.0')
            self.free = _func(C.CDLL(None), 'free', None, P)
            self.connect = _func(core, 'xcb_connect', P, C.c_char_p, C.POINTER(I))
            self.disconnect = _func(core, 'xcb_disconnect', None, P)
            self.error = _func(core, 'xcb_connection_has_error', I, P)
            self.fd = _func(core, 'xcb_get_file_descriptor', I, P)
            self.setup = _func(core, 'xcb_get_setup', P, P)
            self.screens = _func(core, 'xcb_setup_roots_iterator', _Iterator, P)
            self.next_screen = _func(core, 'xcb_screen_next', None, C.POINTER(_Iterator))
            self.atom = _func(core, 'xcb_intern_atom', _Cookie, P, C.c_uint8, C.c_uint16, C.c_char_p)
            self.atom_reply = _func(core, 'xcb_intern_atom_reply', P, P, _Cookie, P)
            self.ext = _func(core, 'xcb_get_extension_data', P, P, P)
            self.ext_id = C.c_ubyte.in_dll(fixes, 'xcb_xfixes_id')
            self.version = _func(fixes, 'xcb_xfixes_query_version', _Cookie, P, U, U)
            self.version_reply = _func(fixes, 'xcb_xfixes_query_version_reply', P, P, _Cookie, P)
            self.subscribe = _func(fixes, 'xcb_xfixes_select_selection_input_checked', _Cookie, P, U, U, U)
            self.check = _func(core, 'xcb_request_check', P, P, _Cookie)
            self.poll = _func(core, 'xcb_poll_for_event', P, P)
        except (OSError, ValueError, AttributeError) as exc:
            raise Unavailable('libxcb or libxcb-xfixes missing') from exc

    @contextmanager
    def reply(self, ptr):
        if not ptr:
            raise RuntimeError('X11 request failed')
        try:
            yield C.string_at(ptr, 32)
        finally:
            self.free(ptr)


class SelectionMonitor:
    def __init__(self):
        self.api = _Bindings()
        screen = I()
        self.conn = self.api.connect(None, C.byref(screen))
        try:
            self._check()
            self._subscribe(screen.value)
            self.fd = self.api.fd(self.conn)
            self.owner = None
        except BaseException:
            self.close()
            raise

    def _check(self):
        if not self.conn or self.api.error(self.conn):
            raise ConnectionError('cannot communicate with X11, check DISPLAY and XAUTHORITY')

    def _subscribe(self, screen):
        a, conn = self.api, self.conn
        screens = a.screens(a.setup(conn))
        if not 0 <= screen < screens.rem:
            raise RuntimeError('invalid X11 screen')
        for _ in range(screen):
            a.next_screen(C.byref(screens))
        root = U.from_address(screens.data).value
        # The extension reply is owned by XCB. A private connection avoids
        # consuming any other application's events or changing its event masks.
        ext = a.ext(conn, C.byref(a.ext_id))
        if not ext or not C.c_uint8.from_address(ext + 8).value:
            self._check()
            raise Unavailable('XFIXES extension unavailable')
        self.event = C.c_uint8.from_address(ext + 10).value
        with a.reply(a.version_reply(conn, a.version(conn, 1, 0), None)) as reply:
            if struct.unpack_from('=I', reply, 8)[0] < 1:
                raise Unavailable('XFIXES 1.0 required')
        with a.reply(a.atom_reply(conn, a.atom(conn, 0, 9, b'CLIPBOARD'), None)) as reply:
            self.atom = struct.unpack_from('=I', reply, 8)[0]
        if not self.atom:
            raise RuntimeError('cannot resolve X11 CLIPBOARD atom')
        # SetSelectionOwner | SelectionWindowDestroy | SelectionClientClose
        error = a.check(conn, a.subscribe(conn, root, self.atom, 1 | 2 | 4))
        if error:
            a.free(error)
            raise Unavailable('XFIXES selection subscription failed')
        self._check()

    def changed(self):
        """Coalesce rapid changes; ignore synthetic events and other selections."""
        changed = False
        while True:
            ptr = self.api.poll(self.conn)
            if not ptr:
                self._check()
                return changed
            with self.api.reply(ptr) as event:
                if event[0] == 0:
                    raise RuntimeError(f'X11 returned error {event[1]}')
                if event[0] != self.event:
                    continue
                owner, selection = struct.unpack_from('=II', event, 8)
                if selection == self.atom:
                    self.owner = owner
                    changed = True

    def close(self):
        if self.conn:
            self.api.disconnect(self.conn)
            self.conn = None
