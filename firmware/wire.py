"""USB CDC and serial bridge frames. CRC covers payload only. One outstanding request."""


def _entry(byte):
    value = byte << 8
    for _ in range(8):
        value = ((value << 1) ^ (0x1021 if value & 0x8000 else 0)) & 0xFFFF
    return value


# Compute the CCITT-FALSE table once, before any drive can be armed. A bit
# loop per telemetry byte delays sampling of the motor and contact inputs.
_TABLE = tuple(_entry(i) for i in range(256))
# Even if only the newline is missing, never complete a stale valid CRC.
ABORT = b"!\n"


def crc(data):
    value = 0xFFFF
    for byte in data:
        value = ((value & 255) << 8) ^ _TABLE[(value >> 8) ^ byte]
    return value


def frame(body):
    data = body.encode()
    return data + ("*%04X\n" % crc(data)).encode()


def decode(raw):
    data, number = raw.rstrip(b"\r\n").rsplit(b"*", 1)
    if len(number) != 4 or crc(data) != int(number, 16):
        raise ValueError("CRC")
    return data.decode()


class Reply:
    """One paced RP2 CDC response. The control loop must never wait for the host."""

    def __init__(self, output, select):
        self.output = output
        self.poll = select.poll()
        self.writable = select.POLLOUT
        self.poll.register(output, self.writable)
        self.data = None
        self.started = None
        self.offset = 0

    def queue(self, data, now):
        self.data = data
        self.started = now
        self.offset = 0

    def pump(self):
        if self.data is None:
            return
        # POLLOUT on RP2 guarantees only ONE free byte. A larger write can
        # block in TinyUSB even if the previous poll reported writable.
        end = min(len(self.data), self.offset + 128)
        try:
            for i in range(self.offset, end):
                for event in self.poll.ipoll(0):
                    if event[1] != self.writable or self.output.write(self.data, i, 1) != 1:
                        return
                    break
                else:
                    return
                self.offset += 1
        except OSError:
            # A disconnected reader gets the same finite timeout as a full FIFO.
            return
        if self.offset == len(self.data):
            self.data = self.started = None


class Receiver:
    def __init__(self):
        self.last = -1
        self.session = ""

    def read(self, raw):
        session, seq, permit, cmd = decode(raw).split(",", 3)
        return self.accept(session, seq, permit, cmd)

    def accept(self, session, seq, permit, cmd):
        if len(session) != 8 or permit not in ("0", "1") or len(cmd) > 28:
            raise ValueError("format")
        num = int(seq)
        if session != self.session:
            if num != 0 or permit != "0" or cmd:
                raise ValueError("handshake")
            self.session, self.last = session, -1
        if num <= self.last:
            raise ValueError("order")
        self.last = num
        return cmd, permit == "1"


class LanReceiver(Receiver):
    """A reconnect or a delayed TCP buffer must not renew an observation lease."""

    def __init__(self, clock, random_bytes):
        super().__init__()
        self.clock = clock
        self.random_bytes = random_bytes
        self.token = None

    def read(self, raw):
        session, seq, permit, body = decode(raw).split(",", 3)
        if seq == "0" and permit == "0" and not body:
            result = self.accept(session, seq, permit, "")
        else:
            token, cmd = body.split(",", 1)
            if token != self.token or self.session != session or int(seq) != self.last + 1:
                raise ValueError("unexpected LAN request")
            # The scheduler polls a secured dome only once a minute. A late
            # disarmed status read may revoke a lease, never renew or move.
            if self.expired() and (permit != "0" or cmd):
                raise ValueError("expired LAN request")
            result = self.accept(session, seq, permit, cmd)
        self.token = None
        return result

    def expired(self):
        if self.token is None:
            return False
        if not self.stale:
            age = self.clock.ticks_diff(self.clock.ticks_ms(), self.issued)
            self.stale = not 0 <= age < 1500
        return self.stale

    def challenge(self):
        self.token = self.random_bytes(4).hex()
        self.issued = self.clock.ticks_ms()
        self.stale = False
        return self.token
