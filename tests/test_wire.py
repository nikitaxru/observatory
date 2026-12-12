"""Firmware, controller and host share a single CRC and one outstanding USB request."""

import binascii
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from firmware.wire import ABORT, Reply, crc, decode, frame
from host.links import Board
from sim.simulator import EmulatedPort, Plant


class UsbTest(unittest.TestCase):
    def test_partial_writer_never_assumes_more_than_one_free_byte(self):
        output = Mock()
        poll = Mock()
        tx = Reply(output, SimpleNamespace(POLLOUT=4, poll=lambda: poll))
        data = frame("A" * 420)
        tx.queue(data, 0)
        written = bytearray()

        def write(raw, offset, size):
            self.assertEqual(size, 1)
            written.extend(raw[offset : offset + size])
            return size

        output.write.side_effect = write
        poll.ipoll.side_effect = [[], [(output, 12)], OSError(), [(output, 4)], []]
        for expected in (0, 0, 0, 1):
            tx.pump()
            self.assertEqual(len(written), expected)
            self.assertEqual(tx.started, 0)
        poll.ipoll.side_effect = None
        poll.ipoll.return_value = [(output, 4)]
        tx.pump()
        self.assertLessEqual(len(written), 129)
        for _ in range(5):
            tx.pump()
        self.assertIsNone(tx.data)
        self.assertIsNone(tx.started)
        self.assertEqual(written, data)

    def test_cancelling_even_the_last_byte_cannot_complete_a_reply(self):
        packet = frame('{"permit":true}')
        for end in range(len(packet)):
            with self.assertRaises(ValueError):
                decode(packet[:end] + ABORT)

    def test_only_handshake_can_discard_one_cancelled_frame(self):
        port = EmulatedPort(Plant())
        read = port.read_until
        cancelled = b"partial*ACDC" + ABORT
        buffered = [cancelled]
        port.read_until = lambda size: buffered.pop() if buffered else read(size)
        board = Board(port)
        self.assertEqual(board.exchange(False)["seq"], 1)
        buffered.append(cancelled)
        with self.assertRaises(ValueError):
            board.exchange(True, "OPEN")
        buffered.extend([cancelled, cancelled])
        with self.assertRaises(ValueError):
            Board(port)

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
