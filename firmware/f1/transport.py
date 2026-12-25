"""Bounded streams around the shared command framing; AudioStar is a raw serial channel."""

import json

from firmware.wire import LanReceiver, Receiver, Reply, frame

# A host gone without FIN or RST would hold the only dome port. Three missed polls of a closed
# dome, one a minute, close the connection so the next host can get in.
SILENT_MS = 180000
# A write to a full USB buffer holds the loop this long. One such wait ends the reply.
STALLED_MS = 500


class Lines:
    def __init__(self, limit):
        self.limit = limit
        self.partial = bytearray()
        self.discard = False
        self.interrupt = False

    def feed(self, chunk):
        lines = []
        for byte in chunk:
            if byte == 3:
                self.interrupt = True
                self.partial = bytearray()
                self.discard = True
            elif byte == 10:
                if not self.discard and self.partial:
                    lines.append(bytes(self.partial))
                self.partial = bytearray()
                self.discard = False
            elif not self.discard:
                if len(self.partial) >= self.limit:
                    self.partial = bytearray()
                    self.discard = True
                else:
                    self.partial.append(byte)
        return lines


class Usb:
    def __init__(self, stdin, stdout, select, service=False):
        self.stdin = stdin
        self.service = service
        self.poller = select.poll()
        self.poller.register(stdin, select.POLLIN)
        self.tx = Reply(stdout)
        self.lines = Lines(112)
        self.ready = []

    def read(self):
        for _ in range(24):
            if self.ready or not self.poller.poll(0):
                break
            # Bytes: a text read waits for the rest of a UTF-8 character and stops the loop.
            data = self.stdin.read(1)
            if not data:
                break
            self.ready.extend(self.lines.feed(b"\n" if self.service and data == b"\r" else data))
        return self.ready.pop(0) if self.ready else None

    def interrupt(self):
        pending, self.lines.interrupt = self.lines.interrupt, False
        return pending


class Framed:
    def __init__(self, clock, random_bytes, board_id=None):
        self.clock, self.random_bytes, self.board_id = clock, random_bytes, board_id
        self.epoch = self.heard = None
        self.reset()

    def reset(self):
        self.rx = (
            LanReceiver(self.clock, self.random_bytes) if self.board_id is not None else Receiver()
        )
        self.lines = Lines(80)
        self.pending = self.since = None

    def request(self, site, raw):
        try:
            command, permit = self.rx.read(raw)
        except (ValueError, UnicodeError):
            return None
        reply = site.receive(command, permit)
        packet = site.snapshot()
        packet.update(seq=self.rx.last, session=self.rx.session, reply=reply)
        if self.board_id is not None:
            packet.update(board_id=self.board_id, token=self.rx.challenge())
        return frame(json.dumps(packet))

    def poll(self, channel, site, now):
        self.rx.expired()
        if self.epoch != channel.epoch:
            # Counted per connection from its last valid frame: an SPI error does not restart it.
            self.epoch, self.heard = channel.epoch, now
        elif now - self.heard >= SILENT_MS:
            channel.close()
            self.reset()
            site.link_lost()
            return
        if self.pending is not None:
            if channel.send(self.pending):
                self.pending = None
            elif now - self.since >= 200:
                channel.close()
                self.reset()
                site.link_lost()
            return
        lines = self.lines.feed(channel.read(80))
        if self.lines.interrupt or len(lines) > 1:
            channel.close()
            self.reset()
            site.link_lost()
        elif lines:
            self.pending = self.request(site, lines[0])
            self.since = now
            if self.pending is not None:
                self.heard = now


def usb_step(usb, service, site, protocol, now):
    waiting = usb.tx.started
    if waiting is not None and now - waiting >= STALLED_MS:
        usb.tx.drop()
        if site is not None:
            site.link_lost()
            protocol.reset()
        else:
            service.stop(now, cut=True)
    if usb.tx.data is None:
        raw = usb.read()
        if usb.interrupt():
            if service is not None:
                service.stop(now, cut=True)
                service.clock_on = False
            else:
                site.link_lost()
                protocol.reset()
        if raw:
            if service is not None:
                try:
                    response = service.command(raw.decode(), now)
                except (ValueError, UnicodeError):
                    response = "invalid"
                packet = (json.dumps(response) + "\n").encode()
            else:
                packet = protocol.request(site, raw)
            if packet:
                usb.tx.queue(packet, now)


class AudioStar:
    def __init__(self, uart, baud):
        self.uart = uart
        self.spacing = 1 + (40000 + baud - 1) // baud
        self.next_write = 0
        self.epoch = None
        self.to_uart = self.to_client = b""

    def poll(self, stream, now):
        if self.epoch != stream.epoch:
            self.epoch = stream.epoch
            self.to_uart = self.to_client = b""
            if self.uart.any():
                self.uart.read(min(512, self.uart.any()))
        if not stream.connected:
            if self.uart.any():
                self.uart.read(min(64, self.uart.any()))
            return
        if not self.to_uart:
            self.to_uart = stream.read(32)
        if self.to_uart and now >= self.next_write:
            count = self.uart.write(self.to_uart[:4]) or 0
            self.to_uart = self.to_uart[count:]
            self.next_write = now + self.spacing
        if not self.to_client and self.uart.any():
            self.to_client = self.uart.read(min(64, self.uart.any())) or b""
        if self.to_client and stream.send(self.to_client):
            self.to_client = b""
