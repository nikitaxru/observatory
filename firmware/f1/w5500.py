"""Two polled TCP channels using the W5500 hardware stack. Static IPv4."""

COMMON = 0
BUFFER = 2048


def ipv4(text):
    return bytes(int(part) for part in text.split(".")) if text.count(".") == 3 else bytes()


class Chip:
    def __init__(self, spi, cs, reset, clock, cfg, mac):
        self.spi, self.cs, self.reset, self.clock = spi, cs, reset, clock
        ip, mask, gateway, peer = (
            ipv4(cfg[key]) for key in ("ip", "netmask", "gateway", "lan_peer")
        )
        if not all(len(value) == 4 for value in (ip, mask, gateway, peer)) or peer == ip:
            raise ValueError("W5500 requires static IPv4 and a separate configured peer")
        self.peer = peer
        self.settings = gateway + mask + mac + ip
        self.retry, self.blank = 0, True
        self.restart()
        # R81 and C39 delay RSTn by about 10 ms, then the PLL locks within 1 ms.
        for _ in range(30):
            if self.answers():
                break
            clock.sleep_ms(1)

    def answers(self):
        return self.read(COMMON, 0x39, 1) == b"\x04"

    def restart(self):
        # Open drain: only R81 pulls RSTn up, so the chip answers after the C39 delay.
        self.reset(0)
        self.clock.sleep_ms(2)
        self.reset(1)
        self.blank = True

    def recover(self, now):
        # The loop must not wait out the RC delay: later cycles see the chip once it answers.
        if now >= self.retry:
            self.retry = now + 1000
            self.write(COMMON, 0x00, b"\x80")
            self.blank = True
            if self.answers():
                return
            self.restart()
        raise OSError("W5500 VERSIONR")

    def configure(self):
        self.write(COMMON, 0x01, self.settings)
        self.write(COMMON, 0x19, b"\x07\xd0\x02")
        self.blank = False

    @staticmethod
    def header(block, address, write):
        return bytes((address >> 8, address & 255, (block << 3) | (4 if write else 0)))

    def read(self, block, address, length):
        self.cs(0)
        try:
            self.spi.write(self.header(block, address, False))
            return self.spi.read(length)
        finally:
            self.cs(1)

    def write(self, block, address, data):
        self.cs(0)
        try:
            self.spi.write(self.header(block, address, True))
            self.spi.write(data)
        finally:
            self.cs(1)

    def linked(self, now):
        if not self.answers():
            self.recover(now)
        if self.blank:
            self.configure()
        return bool(self.read(COMMON, 0x2E, 1)[0] & 1)


class Channel:
    MODE, CR, IR, STATE = 0, 1, 2, 3
    PORT, PEER = 4, 0x0C
    TX_FREE, TX_PTR, RX_USED, RX_PTR = 0x20, 0x24, 0x26, 0x28
    CLOSED, INIT, LISTEN, OPENED = 0x00, 0x13, 0x14, 0x17
    OPEN, LISTEN_CMD, CLOSE, SEND, RECV = 0x01, 0x02, 0x10, 0x20, 0x40

    def __init__(self, chip, index, port):
        self.chip, self.reg, self.port = chip, 1 + 4 * index, port
        self.connected = self.waiting = False
        self.epoch = 0
        self.chip.write(self.reg, 0x1E, b"\x02\x02")

    def get(self, address):
        return self.chip.read(self.reg, address, 1)[0]

    def put(self, address, value):
        self.chip.write(self.reg, address, bytes((value,)))

    def word(self, address):
        return int.from_bytes(self.chip.read(self.reg, address, 2), "big")

    def set_word(self, address, value):
        self.chip.write(self.reg, address, (value & 0xFFFF).to_bytes(2, "big"))

    def consistent(self, address):
        first = self.word(address)
        return first if first == self.word(address) else 0

    def close(self):
        self.put(self.CR, self.CLOSE)
        if self.connected:
            self.epoch += 1
        self.connected = self.waiting = False

    def poll(self, linked):
        if self.get(self.CR):
            return
        state = self.get(self.STATE)
        if state == self.OPENED and linked:
            if not self.connected:
                if self.chip.read(self.reg, self.PEER, 4) != self.chip.peer:
                    self.close()
                    return
                self.put(self.IR, 0x1F)
                self.connected = True
                self.epoch += 1
            elif self.waiting:
                irq = self.get(self.IR)
                if irq & 0x08:
                    self.close()
                elif irq & 0x10:
                    self.put(self.IR, 0x10)
                    self.waiting = False
        elif self.connected:
            self.close()
        elif state == self.CLOSED and linked:
            self.put(self.IR, 0x1F)
            self.put(self.MODE, 0x21)
            self.set_word(self.PORT, self.port)
            self.put(self.CR, self.OPEN)
        elif state == self.INIT and linked:
            self.put(self.CR, self.LISTEN_CMD)
        elif state not in (self.CLOSED, self.LISTEN):
            self.close()

    def read(self, limit):
        if not self.connected or self.get(self.CR):
            return b""
        length = min(limit, self.consistent(self.RX_USED), BUFFER)
        if not length:
            return b""
        pointer = self.word(self.RX_PTR)
        offset = pointer % BUFFER
        first = min(length, BUFFER - offset)
        data = self.chip.read(self.reg + 2, offset, first)
        if first < length:
            data += self.chip.read(self.reg + 2, 0, length - first)
        self.set_word(self.RX_PTR, pointer + length)
        self.put(self.CR, self.RECV)
        return data

    def send(self, data):
        if not self.connected or self.waiting or self.get(self.CR):
            return False
        if len(data) > min(BUFFER, self.consistent(self.TX_FREE)):
            return False
        pointer = self.word(self.TX_PTR)
        offset = pointer % BUFFER
        first = min(len(data), BUFFER - offset)
        self.chip.write(self.reg + 1, offset, data[:first])
        if first < len(data):
            self.chip.write(self.reg + 1, 0, data[first:])
        self.set_word(self.TX_PTR, pointer + len(data))
        self.waiting = True
        self.put(self.CR, self.SEND)
        return True
