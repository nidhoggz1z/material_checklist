"""Offline fixtures for standalone tests."""
import contextlib
from contextvars import ContextVar
import socket
from dataclasses import dataclass
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx


@dataclass
class FakeClock:
    now_ms: int = 1_800_000_000_000
    elapsed: float = 0.0

    def utc_ms(self) -> int:
        return self.now_ms

    def monotonic(self) -> float:
        return self.elapsed

    def advance(self, seconds: float) -> None:
        self.now_ms += round(seconds * 1000)
        self.elapsed += seconds


def _deny_network(*args, **kwargs):
    raise AssertionError("Standalone tests must inject an offline transport")


@contextlib.contextmanager
def offline():
    # Windows implements asyncio's self-pipe with an internal socketpair.
    in_socketpair = ContextVar("in_socketpair", default=False)
    connect = socket.socket.connect
    socketpair = socket.socketpair

    def guarded_connect(sock, address):
        if in_socketpair.get():
            return connect(sock, address)
        return _deny_network(sock, address)

    def self_pipe(*args, **kwargs):
        token = in_socketpair.set(True)
        try:
            return socketpair(*args, **kwargs)
        finally:
            in_socketpair.reset(token)

    with (patch("socket.socket.connect", guarded_connect),
          patch("socket.socket.connect_ex", _deny_network),
          patch("socket.getaddrinfo", _deny_network),
          patch("socket.socketpair", self_pipe)):
        yield


def offline_transport() -> httpx.MockTransport:
    return httpx.MockTransport(_deny_network)


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(offline())
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
