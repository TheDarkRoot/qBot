"""The commands of the Times Frame, as Divoom's own open project for it describes them (DivoomDevelop/mcp-divoom-lan).
The frame shows a clock face of our own: our picture is its background, and the time on it is written by the frame itself.

None of this was tried on a real frame yet."""

from __future__ import annotations

import json
import time
from typing import Any

from core.divoom.link import DivoomError, Link, checked

PORT = 9000
FACE = 60000   # the number that Divoom's own tool uses for faces made on the home network
TIME_FONT = 110   # DS-Digital Bold, the digits of the Up Time panel


def _time_item(color: str) -> dict[str, Any]:
    return {"item_id": "time_main", "disp": 4, "font": TIME_FONT, "size": 130, "x": 100, "y": 450, "w": 600, "h": 114, "alig": 3, "sep": 0, "angle": 0, "hier": 0,
            "transp": 100, "animation": 0, "image_id": 0, "image_addr": "", "color_1": color, "color_2": "#000000"}


class Frame:
    SLOW = 45.0   # seconds to wait while the frame takes a picture

    def __init__(self, ip: str, token: str) -> None:
        self._link = Link(ip, token)
        self._before: int | None = None   # the face that was shown before ours

    def _values(self, command: str, values: dict[str, Any]) -> bytes:
        token = {"LocalToken": self._link.token} if self._link.token else {}
        return json.dumps({"Command": command, "ReturnCode": 0, **token, **values}, separators=(",", ":")).encode()

    def send(self, command: str, **values: Any) -> dict[str, Any]:
        return checked(self._link.post(PORT, "/divoom_api", self._values(command, values)))

    def _upload(self, path: str, command: str, values: dict[str, Any], picture: bytes) -> None:
        """Exactly two parts, each with its own length: first the command, then the file."""
        mark, order = f"----qBotDivoom{time.time_ns():x}", self._values(command, values)
        body = b"".join((
            f'--{mark}\r\nContent-Disposition: form-data; name="json"; filename="cmd.json"\r\nContent-Type: application/json\r\nContent-Length: {len(order)}\r\n\r\n'.encode(), order,
            f'\r\n--{mark}\r\nContent-Disposition: form-data; name="file"; filename="clock_bg.jpg"\r\nContent-Type: application/octet-stream\r\nContent-Length: {len(picture)}\r\n\r\n'.encode(),
            picture, f"\r\n--{mark}--\r\n".encode()))
        checked(self._link.post(PORT, path, body, f"multipart/form-data; boundary={mark}", self.SLOW))

    def _known(self) -> bool:
        """Whether the face is on the frame already. A frame that does not know it answers with an error."""
        answer = self._link.post(PORT, "/divoom_api", self._values("Device/GetLocalClockInfo", {"ClockId": FACE}))
        if str(answer.get("ReturnCode", 0)) == "0":
            return answer.get("ClockId") == FACE and bool(answer.get("ItemList"))
        if "token" in str(answer.get("ReturnMessage", "")).lower():
            raise DivoomError("token")
        return False

    def open(self, picture: bytes, color: str) -> None:
        """Make the face, or renew it, and show it."""
        try:
            shown = self.send("Device/GetLocalClockInfo", UseCurrentDisplayClock=1).get("ClockId")
            if isinstance(shown, int) and shown != FACE:
                self._before = shown
        except DivoomError as exc:
            if str(exc) != "refused":
                raise
        face = {"ClockId": FACE, "ClockName": "qBot", "ItemList": [_time_item(color)], "ItemIdList": ["time_main"], "DialAssets": "image"}
        known = self._known()
        self._upload("/patch_local_clock" if known else "/create_local_clock", "Device/PatchLocalClockInfo" if known else "Device/CreateLocalClock", face, picture)
        self._select(FACE)

    def _select(self, face: int) -> None:
        for _ in range(2):   # asked for twice, a face also stays when the frame changes its faces by a timetable
            self.send("Channel/SetClockSelectId", ClockId=face)

    def show(self, picture: bytes) -> None:
        self._upload("/replace_clock_dial_bg", "Device/ReplaceClockDialBgFile", {"ClockId": FACE}, picture)

    def bright(self, value: int) -> None:
        self.send("Channel/SetBrightness", Brightness=value)

    def how_bright(self) -> int:
        value = self.send("Sys/GetBrightness").get("Brightness")
        return value if isinstance(value, int) else 0

    def power(self, on: bool) -> None:
        self.send("Channel/OnOffScreen", OnOff=int(on))

    def there(self) -> None:
        """Only asks for a sign of life; what the answer says does not matter."""
        self._link.post(PORT, "/divoom_api", self._values("Device/GetLocalClockInfo", {"UseCurrentDisplayClock": 1}))

    def leave(self) -> None:
        """Back to the face that was there before."""
        if self._before is not None:
            self._select(self._before)
