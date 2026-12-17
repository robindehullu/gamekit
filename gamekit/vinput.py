"""A virtual keyboard and absolute mouse through /dev/uinput (ported from ~/bench/hzd/vinput.py), for drivers that
steer a game through its menus. Needs write access to /dev/uinput and an active desktop seat: the compositor only
takes input from devices on the active seat. Coordinates are pixels of the screen size given to Input.

Never call this without a screen check first (`gamekit/screen.py`): a click in the wrong menu can start a saved game.
"""
import fcntl
import os
import struct
import time

KEYS = dict(esc=1, enter=28, space=57, up=103, down=108, left=105, right=106, tab=15, q=16, e=18, r=19, f=33, x=45,
            backspace=14, f12=88, lshift=42, rshift=54, pageup=104, pagedown=109)
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3


def _ui(n: int) -> int:
    return 0x40045500 | n        # _IOW('U', n, int)


UI_DEV_CREATE, UI_DEV_DESTROY = 0x5501, 0x5502
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_ABSBIT = _ui(100), _ui(101), _ui(103)


class UnknownKey(ValueError):
    pass


class _Device:
    def __init__(self, name: str, keys, absolute: bool, width: int, height: int):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        for k in keys:
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
        absmax = [0] * 64
        if absolute:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_ABS)
            for axis in (0, 1):
                fcntl.ioctl(self.fd, UI_SET_ABSBIT, axis)
            absmax[0], absmax[1] = width - 1, height - 1
        zero = [0] * 64
        os.write(self.fd, struct.pack("80sHHHHi", name.encode(), 3, 0x1234, 0x5678 + absolute, 1, 0)
                 + struct.pack("256i", *absmax, *zero, *zero, *zero))
        fcntl.ioctl(self.fd, UI_DEV_CREATE)

    def event(self, kind: int, code: int, value: int) -> None:
        os.write(self.fd, struct.pack("llHHi", 0, 0, kind, code, value))

    def sync(self) -> None:
        self.event(EV_SYN, 0, 0)

    def press(self, code: int, hold: float = 0.08) -> None:
        self.event(EV_KEY, code, 1)
        self.sync()
        time.sleep(hold)
        self.event(EV_KEY, code, 0)
        self.sync()

    def close(self) -> None:
        fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        os.close(self.fd)


class Input:
    """One keyboard and one mouse, created on open and removed on close. The compositor needs about a second to take
    a new device, so keep one Input for a whole pass."""

    def __init__(self, width: int, height: int):
        self.kb = _Device("gamekit keyboard", range(1, 128), False, width, height)
        self.mouse = _Device("gamekit mouse", (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE), True, width, height)
        time.sleep(1.5)

    def move(self, x: int, y: int) -> None:
        for dx in (3, 0):        # a move to the same spot is dropped; nudge first so the pointer lands
            self.mouse.event(EV_ABS, 0, int(x) + dx)
            self.mouse.event(EV_ABS, 1, int(y))
            self.mouse.sync()
            time.sleep(0.1)

    def click(self, x: int, y: int) -> None:
        self.move(x, y)
        time.sleep(0.2)
        self.mouse.press(BTN_LEFT)

    def keys(self, names: list[str], gap: float = 0.35) -> None:
        for n in names:
            if n not in KEYS:
                raise UnknownKey(f"no key '{n}'; known: {sorted(KEYS)}")
        for n in names:
            self.kb.press(KEYS[n])
            time.sleep(gap)

    def close(self) -> None:
        time.sleep(0.3)
        self.kb.close()
        self.mouse.close()
