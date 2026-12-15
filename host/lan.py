"""Point-to-point TCP link to the dome UART. Meade owns the other channel."""

import re
import socket
import time
from ipaddress import IPv4Address, IPv4Network

from .links import Board

DOME_PORT = 4001
NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def validate_lan(site):
    cfg = site["lan"]
    if "usb" in site:
        raise ValueError("select either LAN or USB")
    if not isinstance(cfg, dict) or set(cfg) != {"ip", "board_id"}:
        raise ValueError("expected LAN station IP and board ID")
    if not isinstance(cfg["ip"], str) or not any(IPv4Address(cfg["ip"]) in n for n in NETWORKS):
        raise ValueError("expected an isolated private IPv4 network")
    board_id = cfg["board_id"]
    if not isinstance(board_id, str) or not re.fullmatch("[0-9a-f]{16}", board_id):
        raise ValueError("read the board ID from the F1 LAN id line at boot")
    if board_id in ("0" * 16, "f" * 16):
        raise ValueError("invalid board ID")
    if site["telescope"] != "http://127.0.0.1:11111/api/v1/telescope/0":
        raise ValueError("the Windows server must own the local Meade driver")


class TcpPort:
    """One connection, no retries. Bound the entire line, including fragmented replies."""

    def __init__(self, sock):
        self.sock = sock
        self.timeout = Board.REPLY_S

    def write(self, data):
        self.sock.settimeout(Board.REPLY_S)
        self.sock.sendall(data)
        return len(data)

    def read_until(self, size):
        end = time.monotonic() + self.timeout
        line = bytearray()
        while len(line) < size:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("LAN frame deadline")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(size - len(line))
            if not chunk:
                raise ConnectionError("station disconnected")
            line.extend(chunk)
            if b"\n" in chunk:
                if line.find(b"\n") != len(line) - 1:
                    raise IOError("unexpected queued LAN data")
                return bytes(line)
        raise IOError("oversize LAN frame")


def connect(stack, site):
    validate_lan(site)
    cfg = site["lan"]
    sock = stack.enter_context(
        socket.create_connection((cfg["ip"], DOME_PORT), timeout=Board.STARTUP_S)
    )
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return Board(TcpPort(sock), board_id=cfg["board_id"])
