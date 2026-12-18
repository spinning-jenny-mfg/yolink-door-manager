"""Systemd notification, start annotations, and time-sync checking."""
import logging
import os
import queue
import socket
import subprocess
import time
log = logging.getLogger("door_alert")


class EventQueue(queue.Queue):
    """The single event queue. Producers put ("kind", a, b) tuples as before;
    each item is stamped on the way in, so the consumer can tell how long
    events wait (the measurement that decides whether a priority queue is
    needed: synchronous HTTP on the event thread delays everything behind it)."""

    def __init__(self):
        super().__init__()
        self.max_wait = 0.0

    def _put(self, item):
        super()._put((time.monotonic(), item))

    def _get(self):
        stamped, item = super()._get()
        self.max_wait = max(self.max_wait, time.monotonic() - stamped)
        return item

    def take_max_wait(self):
        """Longest wait since the last call, in seconds."""
        with self.mutex:
            w, self.max_wait = self.max_wait, 0.0
        return w

def sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(msg.encode())
    except OSError:
        pass


def startup_message():
    """Whether the whole Pi rebooted or just this service restarted. Goes into
    the first health push after a start, so Kuma's history records restarts."""
    try:
        with open("/proc/uptime") as f:
            up_s = float(f.read().split()[0])
    except (OSError, ValueError):
        return "started"
    h, m = divmod(int(up_s) // 60, 60)
    kind = "after a reboot" if up_s < 600 else "service restart, no reboot"
    return f"started {kind} (system up {h}h{m:02d}m)"


def ntp_synced():
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() == "yes"
    except (OSError, subprocess.SubprocessError):
        log.warning("can't check clock sync (timedatectl unavailable); assuming it's set")
        return True

