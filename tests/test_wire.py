"""Firmware, controller and host share a single CRC and one outstanding USB request."""

import binascii
import unittest

from firmware.wire import crc, decode
from host.links import Board
from sim.simulator import EmulatedPort, Plant


class UsbTest(unittest.TestCase):
    def test_table_matches_independent_ccitt(self):
        for data in (b"", bytes(range(256)), bytes(range(255, -1, -1)) * 8):
            self.assertEqual(crc(data), binascii.crc_hqx(data, 0xFFFF))
        for i in range(256):
            self.assertEqual(crc(bytes([i])), binascii.crc_hqx(bytes([i]), 0xFFFF))

    def test_boot_timeout_applies_to_first_disarmed_handshake_only(self):
        port = EmulatedPort(Plant())
        send = port.write
        sent = []

        def record(data):
            sent.append((port.timeout, decode(data).split(",")[1:]))
            return send(data)

        port.write = record
        board = Board(port)
        board.exchange(False)
        self.assertEqual(sent, [(3, ["0", "0", ""]), (0.5, ["1", "0", ""])])
        read = port.read_until
        # Even an intact CRC does not finish a frame without its terminator.
        port.read_until = lambda size: read(size).rstrip(b"\n")
        with self.assertRaises(TimeoutError):
            board.exchange(False, "CLOSE")
        self.assertEqual(len(sent), 3)
        self.assertEqual(sent[-1], (0.5, ["2", "0", "CLOSE"]))

    def test_failed_handshake_does_not_leave_long_timeout(self):
        port = EmulatedPort(Plant())
        port.write = lambda data: len(data) - 1
        with self.assertRaisesRegex(OSError, "incomplete controller request"):
            Board(port)
        self.assertEqual(port.timeout, Board.REPLY_S)
