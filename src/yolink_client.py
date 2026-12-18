"""yolink_client.py - minimal YoLink cloud API (UAC) client shared by the tools.

HTTP only: token handling, home/device lookup, door state, siren trigger,
and a device health check.
MQTT connections are made by the callers (they differ in how they reconnect).
"""

import time
from datetime import datetime, timezone

import requests


class YoLinkError(Exception):
    pass


class YoLink:
    def __init__(self, uaid, secret, api_url="https://api.yosmart.com", timeout_s=15):
        self.uaid = uaid
        self.secret = secret
        self.api_url = api_url.rstrip("/")
        self.timeout_s = timeout_s
        self.http = requests.Session()
        self.token = None
        self.refresh_token = None
        self.expires_in = 0.0        # seconds, as granted
        self.obtained_mono = 0.0     # time.monotonic() when the token was granted
        self.home_id = None
        self.devices = {}            # deviceId -> device dict (includes the net token)

    # ---- tokens ----------------------------------------------------------

    def _token_request(self, data):
        r = self.http.post(f"{self.api_url}/open/yolink/token", data=data,
                           timeout=self.timeout_s)
        r.raise_for_status()
        j = r.json()
        if "access_token" not in j:
            raise YoLinkError(f"token request failed: {j}")
        self.token = j["access_token"]
        self.refresh_token = j.get("refresh_token", self.refresh_token)
        self.expires_in = float(j.get("expires_in", 7200))
        self.obtained_mono = time.monotonic()

    def get_token(self):
        """New token from the UAC credentials."""
        self._token_request({"grant_type": "client_credentials",
                             "client_id": self.uaid,
                             "client_secret": self.secret})

    def renew_token(self):
        """Renew with the refresh token if we have one; fall back to the UAC."""
        if self.refresh_token:
            try:
                self._token_request({"grant_type": "refresh_token",
                                     "client_id": self.uaid,
                                     "refresh_token": self.refresh_token})
                return "refresh_token"
            except (YoLinkError, requests.RequestException, ValueError):
                pass
        self.get_token()
        return "client_credentials"

    def token_age_fraction(self):
        if not self.token or self.expires_in <= 0:
            return 1.0
        return (time.monotonic() - self.obtained_mono) / self.expires_in

    # ---- API calls -------------------------------------------------------

    def call(self, method, target=None, params=None):
        body = {"method": method, "time": int(time.time() * 1000)}
        if target:
            dev = self.devices.get(target)
            if dev is None:
                raise YoLinkError(f"device {target} not found on this account")
            body["targetDevice"] = target
            body["token"] = dev["token"]
        if params is not None:
            body["params"] = params
        r = self.http.post(f"{self.api_url}/open/yolink/v2/api", json=body,
                           headers={"Authorization": f"Bearer {self.token}"},
                           timeout=self.timeout_s)
        r.raise_for_status()
        j = r.json()
        if j.get("code") != "000000":
            raise YoLinkError(f"{method} failed: code={j.get('code')} desc={j.get('desc')}")
        return j.get("data") or {}

    def load_home(self):
        """Home ID (for the MQTT topic) and the device list (for net tokens)."""
        self.home_id = self.call("Home.getGeneralInfo")["id"]
        devs = self.call("Home.getDeviceList").get("devices", [])
        self.devices = {d["deviceId"]: d for d in devs}

    def connect(self):
        self.get_token()
        self.load_home()

    def name(self, device_id):
        d = self.devices.get(device_id)
        return d["name"] if d else device_id

    # ---- devices ---------------------------------------------------------

    def door_state(self, door_id):
        """'open', 'closed' or 'error'."""
        return self.call("DoorSensor.getState", door_id).get("state", {}).get("state")

    def siren_alarm(self, siren_id):
        """Start the siren. It stops by itself after its own alarm duration
        (set in the YoLink app); alarm=false has no effect, so it's never sent."""
        self.call("Siren.setState", siren_id, {"state": {"alarm": True}})

    def siren_duration(self, siren_id):
        """The siren's alarm duration in seconds, or None if not reported."""
        d = self.call("Siren.getState", siren_id).get("alarmDuation")  # sic, YoLink spelling
        return float(d) if d is not None else None

    # ---- health ----------------------------------------------------------

    def get_state(self, device_id):
        """<Type>.getState for any device on the account (raw data dict)."""
        dev = self.devices.get(device_id)
        if dev is None:
            raise YoLinkError(f"device {device_id} not found on this account")
        return self.call(f"{dev['type']}.getState", device_id)

    def find_hub(self, hub_id=""):
        """(device_id, type) of the hub: the configured one, or the only hub on
        the account. (None, None) if there is none; error if there are several."""
        if hub_id:
            if hub_id not in self.devices:
                raise YoLinkError(f"hub {hub_id} from config is not on this account")
            return hub_id, self.devices[hub_id]["type"]
        hubs = [d for d in self.devices.values() if "hub" in d.get("type", "").lower()]
        if len(hubs) == 1:
            return hubs[0]["deviceId"], hubs[0]["type"]
        if not hubs:
            return None, None
        raise YoLinkError(f"{len(hubs)} hubs on this account: set [heartbeat] hub_id")

    def health_check(self, door_id, siren_id, hub_id=None, silent_max_s=0,
                     battery_low=0, door_seen_age_s=None):
        """Check hub, siren and door sensor. Returns (problems, info).

        problems: list of short strings, empty when healthy.
        info: the raw getState data per device, plus door_age_s and battery.
        A network error stops the check (every later call would fail the same
        way); a device-level error is reported and the next device is checked.
        door_seen_age_s: seconds since the caller last saw an MQTT message from
        the door sensor, if it has been listening.
        """
        problems, info = [], {}
        devices = [("hub", hub_id), ("siren", siren_id), ("door sensor", door_id)]
        for label, dev_id in devices:
            if not dev_id:
                continue
            try:
                data = self.get_state(dev_id)
            except requests.RequestException as e:
                return [f"YoLink API unreachable: {type(e).__name__}"], info
            except (YoLinkError, ValueError) as e:
                problems.append(f"{label}: {e}")
                continue
            info[label] = data
            if data.get("online") is False:
                problems.append(f"{label} offline")

        door = info.get("door sensor")
        if door is not None:
            state = door.get("state") if isinstance(door.get("state"), dict) else {}
            ages = [a for a in (_age_s(door.get("reportAt") or state.get("reportAt")),
                                door_seen_age_s) if a is not None]
            age = min(ages) if ages else None
            battery = state.get("battery")
            info["door_age_s"], info["battery"] = age, battery
            if silent_max_s and age is not None and age > silent_max_s:
                problems.append(f"door sensor silent {age / 3600:.1f} h")
            try:
                if battery_low and battery is not None and int(battery) <= battery_low:
                    problems.append(f"door sensor battery low ({battery}/4)")
            except (TypeError, ValueError):
                pass
        return problems, info


def _age_s(stamp):
    """Seconds since an ISO-8601 timestamp (YoLink's reportAt), or None."""
    if not stamp:
        return None
    try:
        t = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - t).total_seconds()
