"""Firmware, controller and host share a single CRC and one outstanding USB request."""

import binascii
import json
import unittest
from unittest.mock import Mock

from firmware.f1.transport import Usb, usb_step
from firmware.wire import ABORT, Receiver, Reply, crc, decode, frame
from host.links import Board


class UsbPort:
    """The controller's end of the USB protocol with an idle dome behind it."""

    def __init__(self):
        self.rx = Receiver()

    def write(self, data):
        self.rx.read(data)
        status = dict(session=self.rx.session, seq=self.rx.last, fault="", reply="ok")
        self.reply = frame(json.dumps(status))
        return len(data)

    def read_until(self, size):
        return self.reply[:size]


class UsbTest(unittest.TestCase):
    def test_reply_leaves_in_short_writes_and_survives_a_partial_one(self):
        output = Mock()
        tx = Reply(output)
        data = frame("A" * 420)
        tx.queue(data, 0)
        written = bytearray()
        room = [0, 1]

        def write(raw, offset, size):
            self.assertLessEqual(size, 64)
            chunk = raw[offset : offset + (room.pop(0) if room else size)]
            written.extend(chunk)
            return len(chunk)

        output.write.side_effect = write
        for expected in (0, 1, 65):
            tx.pump()
            self.assertEqual((len(written), tx.started), (expected, 0))
        for _ in range(6):
            tx.pump()
        self.assertIsNone(tx.data)
        self.assertIsNone(tx.started)
        self.assertEqual(written, data)

    def test_host_that_stops_reading_costs_one_wait_and_the_next_reply_ends_the_cut_one(self):
        for service, site in ((None, Mock()), (Mock(), None)):
            with self.subTest(service=service is not None):
                output, protocol = Mock(), Mock()
                output.write.return_value = 0
                usb = Usb(Mock(), output, Mock())
                usb.poller.poll.return_value = []
                usb.tx.queue(b"first\n", 0)
                usb.tx.pump()
                for now in (500, 1000, 1500):
                    usb_step(usb, service, site, protocol, now)
                    usb.tx.pump()
                output.write.assert_called_once()
                (service.stop if service else site.link_lost).assert_called_once()
                usb.tx.queue(b"next\n", 2000)
                self.assertEqual(usb.tx.data, ABORT + b"next\n")

    def test_cancelling_even_the_last_byte_cannot_complete_a_reply(self):
        packet = frame('{"permit":true}')
        for end in range(len(packet)):
            with self.assertRaises(ValueError):
                decode(packet[:end] + ABORT)

    def test_only_handshake_can_discard_one_cancelled_frame(self):
        port = UsbPort()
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
        port = UsbPort()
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
        port = UsbPort()
        port.write = lambda data: len(data) - 1
        with self.assertRaisesRegex(OSError, "incomplete controller request"):
            Board(port)
        self.assertEqual(port.timeout, Board.REPLY_S)
