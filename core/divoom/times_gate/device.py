"""The commands of the Times Gate. Divoom has no full description of them; they were checked on a device of hardware 400
(port 80) and follow what other open projects found for 402 (port 9000)."""

from __future__ import annotations

import base64
import calendar
import json
import math
import random
import time
from typing import Any

from core.divoom.link import DivoomError, Link, checked

DOORS = ((80, "/post"), (9000, "/divoom_api"))
SCREENS = 5
FLOOR = 100   # our pictures have higher numbers; a lower one says that the clock has started anew since


class Clock:
    def __init__(self, ip: str, token: str) -> None:
        self.ip, self._link = ip, Link(ip, token)
        self._door: tuple[int, str] | None = None
        self._number = 0
        self._least = FLOOR   # the number that the clock must have reached when it was on all the time
        self.pace = 0.5   # seconds that the clock needs for a picture, measured while sending

    def send(self, command: str, **values: Any) -> dict[str, Any]:
        body = json.dumps({"Command": command, "LocalToken": self._link.token, **values}, separators=(",", ":")).encode()
        answer: dict[str, Any] = {}
        for door in (self._door,) if self._door else DOORS:
            try:
                answer = self._link.post(*door, body)
            except DivoomError as exc:
                if self._door or door == DOORS[-1] or str(exc) != "unreachable":
                    raise
                continue
            self._door = door
            break
        return checked(answer)

    def open(self, all_screens: bool) -> None:
        """Start to count the pictures anew. The page for own pictures is opened only when all screens are ours."""
        self.send("Draw/ResetHttpGifId")
        self._number = FLOOR + random.randrange(400)   # noqa: S311 - a clock skips a number that it has just shown, and gets stuck on "Loading" with very large ones
        self._least = 0   # until the first picture has arrived
        if all_screens:
            self.send("Channel/SetIndex", SelectIndex=3)

    def restarted(self) -> bool:
        """Whether the clock counts from the beginning again, as it does after a power cut."""
        number = self.send("Draw/GetHttpGifId").get("PicId")
        if not isinstance(number, int):
            return False
        if number < self._least:
            return True
        self._number = max(self._number, number)   # somebody else has sent pictures too: go on behind them
        return False

    def power(self, on: bool) -> None:
        """The screens, and when they go off the lamps as well. Whoever switches on sends the light again."""
        if not on:
            self.send("Channel/SetRGBInfo", OnOff=0, KeyOnOff=0, Brightness=0, Color="#000000", ColorCycle=0, SelectLightIndex=0,
                      LightList=[{"SelectEffect": 5}] * 3)
        self.send("Channel/OnOffScreen", OnOff=int(on))

    def show(self, screen: int, picture: bytes) -> None:
        """A picture at rest. Sent in one piece it appears without the loading sign; one in many parts never does."""
        self._number += 1
        started = time.monotonic()
        self.send("Draw/SendHttpGif", LcdArray=[int(n == screen) for n in range(SCREENS)], PicNum=1, PicWidth=128, PicOffset=0,
                  PicID=self._number, PicSpeed=1000, PicData=base64.b64encode(picture).decode())
        self._least = self._number
        self.pace += (time.monotonic() - started - self.pace) * .3

    def play(self, screen: int, address: str) -> None:
        """The clock fetches a moving picture from there and repeats it by itself."""
        self.send("Device/PlayGif", LcdArray=[int(n == screen) for n in range(SCREENS)], FileName=[address])

    def tell_time(self, screen: int, items: list[dict[str, Any]], address: str = "") -> None:
        """The clock writes its own time over a picture that it fetches; without an address only the writing changes.
        An empty list would make the clock start anew, so there is always something in it."""
        if address:
            self.send("Draw/SendHttpItemList", LcdIndex=screen, NewFlag=1, BackgroudGif=address, ItemList=items)   # the name is written like this
        else:
            self.send("Draw/SendHttpItemList", LcdIndex=screen, NewFlag=0, ItemList=items)

    def wipe(self, screen: int) -> None:
        """Take the writing away, before something else comes to this screen: otherwise it gets stuck on "Loading"."""
        try:
            self.send("Draw/ClearHttpText", LcdId=screen, TextId=-1)
        except DivoomError as exc:
            if str(exc) != "refused":   # nothing was written there
                raise

    def time(self) -> int | None:
        """The seconds of the epoch that it has, or None when it does not tell them or is in another time zone than we are."""
        try:
            answer = self.send("Device/GetDeviceTime")
        except DivoomError as exc:
            if str(exc) != "refused":
                raise
            return None
        now = answer.get("UTCTime")
        if not isinstance(now, int):
            return None
        try:
            zone = calendar.timegm(time.strptime(str(answer.get("LocalTime")), "%Y-%m-%d %H:%M:%S")) - now
        except ValueError:
            return now
        return now if abs(zone - time.localtime(now).tm_gmtoff) < 60 else None

    def set_time(self, ahead: float) -> bool:
        """Give it our time and so many seconds more, just when a second begins."""
        now = time.time() + ahead
        second = math.ceil(now + .1)
        time.sleep(max(0.0, second - now - .05))
        try:
            self.send("Device/SetUTC", Utc=second)
        except DivoomError as exc:
            if str(exc) != "refused":
                raise
            return False
        return True

    def settle(self) -> None:
        """After a fetched picture: whatever number the clock has now is no sign of a power cut."""
        number = self.send("Draw/GetHttpGifId").get("PicId")
        if isinstance(number, int):
            self._least, self._number = min(self._least, number), max(self._number, number)

    def bright(self, value: int) -> None:
        """All five screens."""
        self.send("Channel/SetBrightness", Brightness=value)

    def how_bright(self) -> int:
        value = self.send("Channel/GetAllConf").get("Brightness")
        return value if isinstance(value, int) else 0

    def light(self, color: str, bright: int) -> None:
        """Both groups of lamps in one steady colour (effect 5)."""
        self.send("Channel/SetRGBInfo", OnOff=1, KeyOnOff=1, Brightness=bright, Color=color, ColorCycle=0, SelectLightIndex=0,
                  LightList=[{"SelectEffect": 5}] * 3)

    def leave(self) -> None:
        """Back to the clock faces chosen in the Divoom app."""
        self.send("Channel/SetIndex", SelectIndex=0)
