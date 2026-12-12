"""USB-CDC text frames. CRC covers payload only. Single outstanding request."""


def crc(data):
    value = 0xFFFF
    for byte in data:
        value ^= byte << 8
        for _ in range(8):
            value = ((value << 1) ^ (0x1021 if value & 0x8000 else 0)) & 0xFFFF
    return value


def frame(body):
    data = body.encode()
    return data + ("*%04X\n" % crc(data)).encode()


def decode(raw):
    data, number = raw.rstrip(b"\r\n").rsplit(b"*", 1)
    if len(number) != 4 or crc(data) != int(number, 16):
        raise ValueError("CRC")
    return data.decode()


class Receiver:
    def __init__(self):
        self.last = -1
        self.session = ""

    def read(self, raw):
        session, seq, permit, cmd = decode(raw).split(",", 3)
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
