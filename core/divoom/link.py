"""The way to a Divoom device. Commands go over plain HTTP, and only to an address of the home network."""

from __future__ import annotations

import http.client
import ipaddress
import json
from typing import Any


class DivoomError(Exception):
    """`unreachable`, `token` (the device wants the right Local Token) or `refused`."""


def good_address(value: str) -> bool:
    """Only an address of the home network: the token is not sent anywhere else."""
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved)


def checked(answer: dict[str, Any]) -> dict[str, Any]:
    """Newer devices answer with ReturnCode, older ones with error_code; anything but 0 is a refusal."""
    problem = answer.get("ReturnCode", answer.get("error_code", 0))
    if str(problem) != "0":
        told = f"{problem} {answer.get('ReturnMessage', '')}".lower()
        raise DivoomError("token" if "token" in told else "refused")
    return answer


class Link:
    TIMEOUT = 8.0

    def __init__(self, ip: str, token: str) -> None:
        self._ip, self.token = ip, int(token) if token.isdigit() else 0

    def post(self, port: int, path: str, body: bytes, kind: str = "application/json", wait: float = 0) -> dict[str, Any]:
        link = http.client.HTTPConnection(self._ip, port, timeout=wait or self.TIMEOUT)
        try:
            link.request("POST", path, body, {"Content-Type": kind})
            answer = link.getresponse()
            data = json.loads(answer.read(262144).decode("utf-8", "replace") or "{}")
            if answer.status != 200 or not isinstance(data, dict):
                raise DivoomError("refused")
            return data
        except (OSError, http.client.HTTPException) as exc:
            raise DivoomError("unreachable") from exc
        except ValueError as exc:
            raise DivoomError("refused") from exc
        finally:
            link.close()
