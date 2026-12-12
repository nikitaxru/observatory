"""One-shot direction hint. Only for a commissioned Raspberry Pi Pico RP2040.

Watchdog SCRATCH0..3, never flash. A hint is NOT an absolute position.
SCRATCH4..7 belong to the SDK/boot ROM. A cold start never authorizes a search.
"""

REASON = 0x40058008
MARK = REASON + 4
REV = MARK + 4
PHASE = MARK + 8
CHECK = MARK + 12
MAGIC = 0x44535742


class Ticket:
    def __init__(self, mem):
        self.mem = mem
        self.last = None

    def clear(self):
        self.mem[MARK] = 0
        self.last = None

    def take(self, ticks, wdt):
        m = self.mem
        marker = m[MARK]
        self.clear()  # consume even if corrupt, before enabling any output
        if m[MARK] or not wdt or m[REASON] != 1 or marker != MAGIC:
            return None
        phase = m[PHASE]
        if m[REV] != ticks or not 0 <= phase < ticks:
            return None
        if m[CHECK] != (0x3FFFFFFF ^ ticks ^ (phase << 12) ^ phase):
            return None
        return phase

    def save(self, c):
        if c.error or c.recovering or c.needs_review or not c.qualified or c.zero is None:
            if self.last is not None:
                self.clear()
            return
        phase = (c.count - c.zero) % c.rev
        if self.last != phase:
            m = self.mem
            self.clear()
            m[REV] = c.rev
            m[PHASE] = phase
            m[CHECK] = 0x3FFFFFFF ^ c.rev ^ (phase << 12) ^ phase
            m[MARK] = MAGIC
            self.last = phase
