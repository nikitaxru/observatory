import json
import socket
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from firmware.wire import LanReceiver, frame
from host.__main__ import controller
from host.lan import DOME_PORT, TcpPort, validate_lan
from host.links import Board

ID = "1234567890abcdef"
SITE = dict(
    lan={"ip": "192.168.12.73", "pico_id": ID},
    telescope="http://127.0.0.1:11111/api/v1/telescope/0",
)


class Lan(unittest.TestCase):
    def setUp(self):
        self.now = 12
        clock = SimpleNamespace(ticks_ms=lambda: self.now, ticks_diff=lambda a, b: a - b)
        self.rx = LanReceiver(clock, lambda n: bytes([self.rx.last + 1]) * n)

    def test_reject_mixed_modes_and_wrong_identity_before_connection(self):
        validate_lan(SITE)
        for update in [
            {"usb": "COM4"},
            {"cabinet": {}},
            {"telescope": "http://elsewhere"},
            {"lan": None},
            {"lan": dict(SITE["lan"], ip="8.8.8.8")},
            {"lan": dict(SITE["lan"], ip="localhost")},
            {"lan": dict(SITE["lan"], pico_id="f" * 16)},
            {"lan": dict(SITE["lan"], pico_id=None)},
            {"lan": dict(SITE["lan"], port=4002)},
        ]:
            with (
                self.subTest(update=update),
                patch("socket.create_connection") as connect,
                patch("serial.Serial") as serial,
                ExitStack() as stack,
                self.assertRaises(ValueError),
            ):
                controller(stack, dict(SITE, **update))
            connect.assert_not_called()
            serial.assert_not_called()

    def test_actual_tcp_loopback_and_lost_reply(self):
        seen = []
        with ExitStack() as stack:
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            client = socket.create_connection(listener.getsockname(), timeout=1)
            bridge = stack.enter_context(listener.accept()[0])
            bridge.settimeout(1)
            stream = stack.enter_context(bridge.makefile("rb"))

            def serve():
                for step in range(3):
                    seen.append(self.rx.read(stream.readline(128)))
                    if step == 2:
                        bridge.shutdown(socket.SHUT_WR)
                        return
                    packet = dict(
                        session=self.rx.session,
                        seq=self.rx.last,
                        fault=None,
                        reply="ok",
                        pico_id=ID,
                        token=self.rx.challenge(),
                    )
                    bridge.sendall(frame(json.dumps(packet)))

            server = stack.enter_context(ThreadPoolExecutor(max_workers=1)).submit(serve)
            with patch("socket.create_connection", return_value=client) as connect:
                board = controller(stack, SITE)
            connect.assert_called_once_with((SITE["lan"]["ip"], DOME_PORT), timeout=Board.STARTUP_S)
            self.assertEqual(board.exchange(True, "OPEN")["seq"], 1)
            with self.assertRaises(ConnectionError):
                board.exchange(True, "AZ 10")
            with self.assertRaisesRegex(OSError, "session lost"):
                board.exchange(True, "AZ 10")
            server.result(timeout=1)
            self.assertEqual(seen, [("", False), ("OPEN", True), ("AZ 10", True)])
        self.assertEqual(client.fileno(), -1)

    def test_delayed_or_queued_requests_cannot_renew_lease(self):
        self.rx.read(frame("abcde123,0,0,"))
        token = self.rx.challenge()
        delayed = frame("abcde123,1,1," + token + ",OPEN")
        for bad in ["1,1,OPEN", "1,1,bad,OPEN", "2,1," + token + ",OPEN"]:
            with self.assertRaises(ValueError):
                self.rx.read(frame("abcde123," + bad))
        self.now += 1500
        with self.assertRaises(ValueError):
            self.rx.read(delayed)
        self.assertEqual(self.rx.last, 0)
        self.assertEqual(self.rx.read(frame("f0123456,0,0,")), ("", False))
        self.rx.challenge()
        with self.assertRaises(ValueError):
            self.rx.read(delayed)

    def test_wrong_board_never_receives_a_permit(self):
        port = Mock()
        port.write.side_effect = len
        packet = dict(session="abcde123", seq=0, pico_id="0" * 16, token="00000000")
        port.read_until.return_value = frame(json.dumps(packet))
        with patch("secrets.token_hex", return_value="abcde123"), self.assertRaises(OSError):
            Board(port, pico_id=ID)
        port.write.assert_called_once_with(frame("abcde123,0,0,"))

    def test_standby_poll_after_a_minute_can_only_revoke(self):
        self.rx.read(frame("abcde123,0,0,"))
        token = self.rx.challenge()
        self.now += 60000
        self.assertTrue(self.rx.expired())
        self.now = 13  # The counter may wrap while waiting between nights.
        for suffix in ["1," + token + ",", "0," + token + ",CLOSE"]:
            with self.assertRaises(ValueError):
                self.rx.read(frame("abcde123,1," + suffix))
        self.assertEqual(self.rx.read(frame("abcde123,1,0," + token + ",")), ("", False))
        token = self.rx.challenge()
        self.assertEqual(self.rx.read(frame("abcde123,2,1," + token + ",")), ("", True))

    def test_fragmented_coalesced_and_slow_frames(self):
        sock = Mock()
        port = TcpPort(sock)
        sock.recv.side_effect = [b"a", b"b\n", b"a\nb\n", b"abcd", b"a"]
        self.assertEqual(port.read_until(4), b"ab\n")
        for _ in range(2):
            with self.assertRaises(OSError):
                port.read_until(4)
        with patch("host.lan.time.monotonic", side_effect=[0, 0.1, 0.51]):
            with self.assertRaises(TimeoutError):
                port.read_until(4)
