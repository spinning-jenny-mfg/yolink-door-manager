"""Best-effort outbound notification transports and per-channel queues."""
import logging
import queue
import threading
import time
import requests
from urllib.parse import urlencode, urlsplit, urlunsplit
from notification_policy import NotificationPolicy
log = logging.getLogger("door_alert")

class Outbox:
    """Background worker for best-effort HTTP calls."""

    def __init__(self):
        self.q = queue.Queue(maxsize=50)
        self.last_error = None
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, fn, what):
        try:
            self.q.put_nowait((fn, what))
        except queue.Full:
            log.warning("outbox full, dropped: %s", what)

    def _run(self):
        while True:
            fn, what = self.q.get()
            try:
                fn()
                self.last_error = None
                log.debug("sent: %s", what)
            except Exception as e:
                self.last_error = str(e)
                log.warning("failed to send %s: %s", what, e)
            finally:
                self.q.task_done()

    def wait(self, timeout_s):
        """Wait until everything queued has been tried. False if it timed out."""
        deadline = time.monotonic() + timeout_s
        while self.q.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.1)
        return not self.q.unfinished_tasks


def _sms_sender(c, numbers, title, message):
    """A function that texts `numbers` through the [notify.sms] account `c`."""
    body = f"{title}: {message}"[:300]

    def fn():
        failed = []
        for to in numbers:  # one recipient's failure doesn't stop the rest
            try:
                if c["provider"] == "twilio":
                    sid = c["twilio_account_sid"]
                    requests.post(
                        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                        data={"To": to, "From": c["twilio_from"], "Body": body},
                        auth=(sid, c["twilio_auth_token"]), timeout=15).raise_for_status()
                else:
                    r = requests.post("https://textbelt.com/text",
                                      data={"phone": to, "message": body,
                                            "key": c["textbelt_key"]}, timeout=15)
                    r.raise_for_status()
                    j = r.json()
                    if not j.get("success"):
                        raise RuntimeError(j.get("error", "textbelt refused"))
                    if j.get("quotaRemaining") is not None and j["quotaRemaining"] < 10:
                        log.warning("textbelt: only %s texts left", j["quotaRemaining"])
            except Exception as e:
                failed.append(f"{to}: {e}")
        if failed:
            raise RuntimeError("; ".join(failed))
    return fn


class HealthNotifier:
    """The maintainer's channels ([notify.health]): the sensor check's problems
    and "OK again" messages. Configured independently of the alarm channels,
    so health messages never reach the caregiver, and the maintainer can stop
    following alarms without losing health messages. Its ntfy topic may be the
    same as the alarm one. Same send() as Notifier."""

    def __init__(self, cfg):
        self.cfg, self.sms = cfg["health"], cfg["sms"]
        self.channels = {}
        if self.cfg["ntfy"]:
            self.channels["ntfy"] = Outbox()
        if self.cfg["sms_to"]:
            self.channels["sms"] = Outbox()
        self.enabled = bool(self.channels)

    def describe(self):
        return ", ".join(self.channels) or "off"

    def wait(self, timeout_s=60):
        return {name: (ob.last_error if ob.wait(timeout_s) else "timed out")
                for name, ob in self.channels.items()}

    def send(self, title, message, urgent=False):
        for name, outbox in self.channels.items():
            if name == "ntfy":
                fn = self._ntfy(title, message)
            else:
                fn = _sms_sender(self.sms, self.cfg["sms_to"], title, message)
            outbox.send(fn, f"health {name} '{title}'")

    def _ntfy(self, title, message):
        c = self.cfg
        headers = {"Title": title, "Priority": str(c["priority"])}
        if c["token"]:
            headers["Authorization"] = f"Bearer {c['token']}"

        def fn():
            requests.post(c["url"], data=message.encode(), headers=headers,
                          timeout=15).raise_for_status()
        return fn


class Notifier:
    """Alarm notifications over up to three independent channels.

    Only alarms come here: the door opened and the siren was triggered, or the
    siren call failed. Every enabled channel gets every alarm. Equipment,
    software and network problems are reported by the health check
    ([heartbeat]) instead.

    Each channel has its own background worker, so a slow or failing channel
    never delays another one (or the main loop)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.policy = NotificationPolicy.from_config(cfg)
        self.channels = {name: Outbox() for name in self.policy.alarm_channels}
        self.enabled = bool(self.channels)

    def describe(self):
        if not self.channels:
            return "off"
        names = [("sms/" + self.cfg["sms"]["provider"]) if n == "sms" else n
                 for n in self.channels]
        return ", ".join(names)

    def wait(self, timeout_s=60):
        """Per channel: None if the last message went through, else the error."""
        return {name: (ob.last_error if ob.wait(timeout_s) else "timed out")
                for name, ob in self.channels.items()}

    def send(self, title, message, urgent=True):
        for name, outbox in self.channels.items():
            fn = getattr(self, f"_{name}")(title, message, urgent)
            outbox.send(fn, f"{name} '{title}'")

    def _pushover(self, title, message, urgent):
        c = self.cfg["pushover"]
        data = {"token": c["app_token"], "user": c["user_key"],
                "title": title, "message": message,
                "priority": c["priority"] if urgent else 0}
        if data["priority"] == 2:
            data.update(retry=60, expire=1800)  # repeat every 60s for up to 30 min
        if c["sound"]:
            data["sound"] = c["sound"]  # e.g. persistent; empty = recipient's default

        def fn():
            requests.post("https://api.pushover.net/1/messages.json",
                          data=data, timeout=15).raise_for_status()
        return fn

    def _ntfy(self, title, message, urgent):
        c = self.cfg["ntfy"]
        headers = {"Title": title, "Priority": str(c["priority"] if urgent else 3)}
        if c["token"]:
            headers["Authorization"] = f"Bearer {c['token']}"

        def fn():
            requests.post(c["url"], data=message.encode(), headers=headers,
                          timeout=15).raise_for_status()
        return fn

    def _sms(self, title, message, urgent):
        return _sms_sender(self.cfg["sms"], self.cfg["sms"]["to"], title, message)



class HealthPublisher:
    """Transport delivery for health assertions; policy is evaluated before I/O.

    Heartbeats remain periodic. In ping mode a failure intentionally withholds the
    GET; in Kuma mode failures send explicit down assertions. Pushes go out
    through one background outbox, in order, off the main loop.
    """
    def __init__(self, cfg, outbox, policy):
        self.cfg = cfg
        self.outbox = outbox
        self.policy = policy

    def publish(self, problems, mode, startup_note, ping_ms):
        routes = self.policy.routes("health.status")
        if not routes:
            return False
        url, timeout = self.cfg["hb_url"], self.cfg["hb_timeout_s"]
        if "kuma" in routes:
            msg = "; ".join(problems) if problems else f"OK ({mode.lower()})"
            if startup_note:
                msg = f"{startup_note}; {msg}"
            push = kuma_url(url, "down" if problems else "up", msg[:250], ping_ms)
            self.outbox.send(lambda: requests.get(push, timeout=timeout).raise_for_status(),
                             f"health push ({'down' if problems else 'up'})")
            return True
        if "ping" in routes:
            if problems:
                log.info("heartbeat withheld: %s", "; ".join(problems))
            else:
                self.outbox.send(lambda: requests.get(url, timeout=timeout).raise_for_status(),
                                 "heartbeat")
        return False


def kuma_url(base, status, msg, ping_ms):
    """Uptime Kuma push URL with status, msg and ping (replacing any in base)."""
    parts = urlsplit(base)
    query = urlencode({"status": status, "msg": msg, "ping": ping_ms})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
