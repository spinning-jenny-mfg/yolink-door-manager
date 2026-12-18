"""
bt_button.py - reliable first-press detection for a Camkix-style BT shutter.

Import into the existing door-alert service; runs in its own daemon thread and
calls on_press() once per physical press. It does NOT own the bypass window -
the FSM does, so the duration lives in your config with everything else.

A press is reported when EITHER:
  * the button is awake and sends key-down (EV_KEY value=1), or
  * the button was asleep (~30 s idle) and reconnects: the kernel creates a new
    /dev/input/eventN. The button only reconnects when pressed, so that 'add'
    IS the press, even when the key report itself is lost in the reconnect.
Reconnect + key-down for one physical press land within ~1-2 s of each other;
debounce_s collapses them (and impatient double-taps) into one on_press().

Deps: pip install evdev pyudev ; service user must be in the 'input' group.
"""
from __future__ import annotations

import asyncio
import errno
import functools
import logging
import threading
import time
from typing import Callable

import evdev
import pyudev
from evdev import ecodes

log = logging.getLogger(__name__)

DEFAULT_KEYS = frozenset({ecodes.KEY_VOLUMEUP, ecodes.KEY_ENTER})


class BtButton:
    def __init__(
        self,
        on_press: Callable[[str], None],   # called from the BT thread with "keypress"/"reconnect"
        uniq: str | None = None,           # MAC from evtest 'Uniq' column (preferred)
        name: str | None = None,           # fallback: device name, e.g. "Camkix Shutter"
        debounce_s: float = 3.0,
        keys: frozenset[int] = DEFAULT_KEYS,
        grab: bool = True,                 # keep VOLUMEUP away from the rest of the system
    ):
        if not (uniq or name):
            raise ValueError("need uniq or name to identify the button")
        self.on_press = on_press
        self.uniq = uniq.lower() if uniq else None
        self.name = name
        self.debounce_s = debounce_s
        self.keys = keys
        self.grab = grab
        self._last_fire = 0.0
        self._attached: dict[str, asyncio.Task] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._run, name="bt-button", daemon=True)
        self.connected = False             # handy for a status LED / heartbeat

    # -- public -------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    # -- internals ----------------------------------------------------------
    def _matches(self, dev: evdev.InputDevice) -> bool:
        if self.uniq and dev.uniq:
            return dev.uniq.lower() == self.uniq
        return self.name is not None and dev.name == self.name

    def _fire(self, source: str) -> None:
        now = time.monotonic()
        if now - self._last_fire < self.debounce_s:
            log.debug("BT %s debounced", source)
            return
        self._last_fire = now
        log.info("BT button press (%s)", source)
        try:
            self.on_press(source)
        except Exception:
            log.exception("on_press callback failed")

    async def _watch(self, path: str, fire_on_attach: bool) -> None:
        dev = None
        for _ in range(20):  # udev can announce the node before perms are applied
            try:
                dev = evdev.InputDevice(path)
                break
            except PermissionError:
                await asyncio.sleep(0.05)
            except OSError:
                return
        if dev is None or not self._matches(dev):
            if dev:
                dev.close()
            return

        self.connected = True
        log.info("BT button connected at %s", path)
        if fire_on_attach:
            self._fire("reconnect")
        if self.grab:
            try:
                dev.grab()
            except OSError as e:
                log.warning("BT grab failed: %s", e)
        try:
            async for ev in dev.async_read_loop():
                if ev.type == ecodes.EV_KEY and ev.value == 1 and ev.code in self.keys:
                    self._fire("keypress")   # value 0 = release, 2 = autorepeat: ignored
        except OSError as e:
            if e.errno != errno.ENODEV:
                log.warning("BT read error on %s: %s", path, e)
        finally:
            self.connected = False
            log.info("BT button disconnected (asleep / out of range)")
            try:
                dev.close()
            except Exception:
                pass
            self._attached.pop(path, None)

    def _attach(self, path: str, fire_on_attach: bool) -> None:
        t = self._attached.get(path)
        if t and not t.done():
            return
        self._attached[path] = self._loop.create_task(self._watch(path, fire_on_attach))

    def _on_udev(self, monitor: pyudev.Monitor) -> None:
        for d in iter(functools.partial(monitor.poll, 0), None):
            node = d.device_node
            if d.action == "add" and node and node.startswith("/dev/input/event"):
                self._attach(node, fire_on_attach=True)

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        monitor = pyudev.Monitor.from_netlink(pyudev.Context())
        monitor.filter_by(subsystem="input")
        monitor.start()  # listen before enumerating so nothing slips through
        self._loop.add_reader(monitor.fileno(), self._on_udev, monitor)
        for path in evdev.list_devices():           # already connected at startup: don't fire
            self._attach(path, fire_on_attach=False)
        self._loop.run_forever()


if __name__ == "__main__":  # quick bench test: python3 -m bt_button
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(levelname)s %(message)s")
    b = BtButton(lambda src: print(f">>> PRESS via {src}"), uniq="ff:ff:11:8d:4f:4f")
    b.start()
    threading.Event().wait()
