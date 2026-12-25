"""Foreground event loop. Device and local control data use separate protocols."""
import contextlib
import logging
import os
import select
import time

from . import local
from .agent import Agent, DISCONNECTED
from .device import channel
from .wire import Decoder, CLIENT, SERVER

log = logging.getLogger('utm-guest')


def session(device, backend='cli', probe=False, timeout=8):
    with contextlib.ExitStack() as stack:
        desktop = server = None
        if not probe:
            if backend != 'cli':
                from .desktop import Clipboard
                desktop = Clipboard(backend)
                stack.callback(desktop.shutdown)
            server = stack.enter_context(local.listener())
        agent = Agent(desktop, probe=probe)
        event_fd = desktop.event_fd if agent.evented else None
        fd = stack.enter_context(channel(device))
        decoder = Decoder()
        last_rx = time.monotonic()
        deadline = last_rx + timeout
        next_check = time.monotonic() + 0.6
        log.info('Opening SPICE session on %s', device)
        warned = False
        while True:
            now = time.monotonic()
            if (decoder.raw or any(decoder.streams.values())) and now - last_rx > 10:
                raise TimeoutError('truncated SPICE message, check virtio_console and restart')
            agent.check_timeout(now)
            if now >= deadline and agent.peer is None:
                if probe:
                    raise TimeoutError('no SPICE capabilities received, check UTM sharing and port')
                if not warned:
                    log.warning('No SPICE handshake yet. Check UTM sharing and the named channel.')
                    warned = True
            poll = select.poll()
            poll.register(fd, select.POLLIN | (select.POLLOUT if agent.out else 0))
            if server:
                poll.register(server, select.POLLIN)
            if event_fd is not None:
                poll.register(event_fd, select.POLLIN)
            wait = 500
            if desktop and event_fd is None:
                wait = max(1, int((next_check - now) * 1000))
            if probe:
                wait = min(wait, max(1, int((deadline - now) * 1000)))
                if now >= deadline:
                    raise TimeoutError('SPICE handshake did not finish in time')
            ready = dict(poll.poll(wait))
            events = ready.get(fd, 0)
            if event_fd is not None:
                if ready.get(event_fd, 0) & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
                    raise ConnectionError('Desktop clipboard watcher disconnected')
                # If both the selection and a pending DATA reply are ready,
                # record the more recent local copy before processing the reply.
                if desktop.changed() and agent.enabled:
                    agent.poll_desktop()
            # Consume disconnects and new-client announcements before sending
            # any buffered reply, even if POLLOUT arrives in the same poll.
            if events & select.POLLIN:
                with contextlib.suppress(BlockingIOError):
                    block = os.read(fd, 16384)
                    if not block:
                        raise ConnectionError('SPICE port closed')
                    last_rx = time.monotonic()
                    for port, kind, body in decoder.feed(block):
                        if port == SERVER and kind == DISCONNECTED:
                            decoder.streams[CLIENT].clear()
                        agent.receive(port, kind, body)
            elif events & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
                raise ConnectionError('SPICE port disconnected')
            if events & select.POLLOUT and agent.out:
                with contextlib.suppress(BlockingIOError):
                    written = os.write(fd, agent.out[:16384])
                    if not written:
                        raise ConnectionError('SPICE port stalled')
                    del agent.out[:written]
            if server and server.fileno() in ready and local.serve_one(server, agent):
                return
            if desktop and event_fd is None and time.monotonic() >= next_check:
                if not agent.waiting_for_text:
                    agent.poll_desktop()
                next_check = time.monotonic() + 0.6
            if probe and agent.peer is not None and not agent.out:
                print(agent.report())
                return
