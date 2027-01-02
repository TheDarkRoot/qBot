"""Where a device fetches its moving pictures: a tiny web server for this one device. It listens only on the address by
which the device is reached, answers nobody else, and holds nothing but the pictures laid down for it."""

from __future__ import annotations

import json
import logging
import secrets
import socket
import threading
from collections.abc import Callable

LOG = logging.getLogger("qbot.divoom")
WAIT = 10.0   # a device that neither asks nor takes anything on is not waited for any longer


class Shelf:
    def __init__(self, ip: str) -> None:
        self._ip = ip
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as way:
            way.connect((ip, 9))   # sends nothing: it only tells by which of our addresses the device is reached
            self._host = str(way.getsockname()[0])
        self._door = socket.create_server((self._host, 0), backlog=4)
        self._port = int(self._door.getsockname()[1])
        self._files: dict[str, tuple[int, bytes]] = {}   # the path, and for which screen it is
        self._taken: set[str] = set()
        self._told: dict[str, tuple[str, Callable[[], str]]] = {}   # the path, and what is to be said there
        self._open = True
        threading.Thread(target=self._serve, name="qbot-divoom-shelf", daemon=True).start()

    def put(self, screen: int, data: bytes) -> str:
        """Lay a picture down and get its address. The address is new every time, so that the device does not show an
        older one; of a screen only the last one is kept."""
        path = f"/{secrets.token_hex(6)}.gif"
        files = {k: v for k, v in self._files.items() if v[0] != screen}
        self._files = {**files, path: (screen, data)}
        self._taken &= set(self._files)
        return f"http://{self._host}:{self._port}{path}"

    def tell(self, name: str, say: Callable[[], str]) -> str:
        """An address under which the device can ask for a short text again and again; one for each name."""
        path = next((k for k, v in self._told.items() if v[0] == name), f"/{secrets.token_hex(6)}")
        self._told[path] = name, say
        return f"http://{self._host}:{self._port}{path}"

    def taken(self, address: str) -> bool:
        return "/" + address.rsplit("/", 1)[-1] in self._taken

    def close(self) -> None:
        self._open = False
        try:
            self._door.shutdown(socket.SHUT_RDWR)   # wakes the thread that waits at it
        except OSError:
            pass
        self._door.close()

    def _serve(self) -> None:
        while self._open:
            try:
                guest, who = self._door.accept()
            except OSError:
                return
            with guest:
                if who[0] != self._ip:
                    continue
                try:
                    guest.settimeout(WAIT)
                    self._answer(guest)
                except OSError as exc:
                    LOG.debug("the device broke a picture off: %s", exc)

    def _answer(self, guest: socket.socket) -> None:
        asked = b""
        while b"\r\n\r\n" not in asked and len(asked) < 8192:
            more = guest.recv(2048)
            if not more:
                return
            asked += more
        method, path, *_rest = [*asked.split(b"\r\n", 1)[0].decode("latin-1").split(" "), "", ""]
        told = self._told.get(path.split("?", 1)[0])
        if told is not None and method == "GET":
            text = json.dumps({"DispData": told[1]()}).encode()
            guest.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(text) + text)
            return
        found = self._files.get(path.split("?", 1)[0])
        if method not in ("GET", "HEAD") or found is None:
            guest.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        data = found[1]
        guest.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/gif\r\nContent-Length: %d\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n" % len(data))
        if method == "GET":
            guest.sendall(data)
            self._taken.add(path.split("?", 1)[0])
