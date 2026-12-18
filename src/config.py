"""Parse and validate the INI configuration.

The doors are described by monitor groups: one [group.NAME] section per group,
listing its sensors (one door is a group with one sensor) and stating its own
behavior: DND window, pre-flight, which buttons may bypass it, and whether
the ARMED/AUTO switch arms it. The exceptions are global because
there is only one of each: the siren ([devices] siren_id), what counts as a
door opening ([devices] trigger_events), and the inside button's bypass time
([inside_button]: one button, one set of LEDs).

Outside Bluetooth buttons are one [outside_button.NAME] section each, with
their own bypass time (one button, one time); groups list them by name in
bypass_inputs.
"""
import configparser
import re

class ConfigError(Exception):
    pass


def _hhmm(value, key, section="schedule"):
    try:
        h, m = (int(x) for x in value.strip().split(":"))
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError
        return h * 60 + m
    except ValueError:
        raise ConfigError(f"[{section}] {key} must be HH:MM (24h), got {value!r}")


def load_config(path):
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    if not cp.read(path):
        raise ConfigError(f"config file {path} not found (copy config.ini.example)")
    for sec in ("yolink", "devices", "inside_button", "link", "clock",
                "heartbeat", "notify.pushover", "notify.ntfy", "notify.sms", "notify.health",
                "arm_switch", "sensor_check", "logging"):
        if not cp.has_section(sec):
            cp.add_section(sec)

    def req(sec, key):
        v = cp.get(sec, key, fallback="").strip()
        if not v:
            raise ConfigError(f"[{sec}] {key} is required")
        return v

    def num(sec, key, default, lo=None, hi=None, kind=float):
        raw = cp.get(sec, key, fallback=None)
        try:
            v = kind(raw) if raw not in (None, "") else default
        except ValueError:
            raise ConfigError(f"[{sec}] {key} must be a number, got {raw!r}")
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            raise ConfigError(f"[{sec}] {key}={v} out of range [{lo}, {hi}]")
        return v

    def flag(sec, key, default):
        try:
            return cp.getboolean(sec, key, fallback=default)
        except ValueError:
            raise ConfigError(f"[{sec}] {key} must be true or false")

    cfg = {
        "uaid": req("yolink", "uaid"),
        "secret": req("yolink", "secret_key"),
        "api_url": cp.get("yolink", "api_url", fallback="https://api.yosmart.com"),
        "mqtt_host": cp.get("yolink", "mqtt_host", fallback="api.yosmart.com"),
        "mqtt_port": num("yolink", "mqtt_port", 8003, 1, 65535, int),

        "siren_id": req("devices", "siren_id"),
        "trigger_events": {e.strip() for e in cp.get(
            "devices", "trigger_events",
            fallback="DoorSensor.Alert, DoorSensor.StatusChange").split(",") if e.strip()},


        "refresh_fraction": num("link", "token_refresh_fraction", 0.8, 0.1, 0.95),
        "reconcile_min": num("link", "reconcile_interval_min", 5, 0.1),
        "retry_min_s": num("link", "retry_min_s", 5, 1),
        "retry_max_s": num("link", "retry_max_s", 120, 1),

        "require_ntp": flag("clock", "require_ntp_sync", True),

        "hb_enabled": flag("heartbeat", "enabled", False),
        "hb_url": cp.get("heartbeat", "url", fallback="").strip(),
        "hb_interval_min": num("heartbeat", "interval_min", 5, 0.5),
        "hb_timeout_s": num("heartbeat", "timeout_s", 10, 1),
        "hb_mode": cp.get("heartbeat", "mode", fallback="ping").strip().lower(),
        "hub_id": cp.get("heartbeat", "hub_id", fallback="").strip(),
        "check_hub": flag("heartbeat", "check_hub", True),
        "silent_max_min": num("heartbeat", "sensor_silent_max_min", 540, 0),
        "battery_low": num("heartbeat", "battery_low_level", 1, 0, 4, int),

        "pushover": {
            "enabled": flag("notify.pushover", "enabled", False),
            "user_key": cp.get("notify.pushover", "user_key", fallback="").strip(),
            "app_token": cp.get("notify.pushover", "app_token", fallback="").strip(),
            "priority": num("notify.pushover", "priority", 2, -2, 2, int),
            "sound": cp.get("notify.pushover", "sound", fallback="").strip(),
        },
        "ntfy": {
            "enabled": flag("notify.ntfy", "enabled", False),
            "url": cp.get("notify.ntfy", "url", fallback="").strip(),
            "token": cp.get("notify.ntfy", "token", fallback="").strip(),
            "priority": num("notify.ntfy", "priority", 5, 1, 5, int),
        },
        "health": {   # the maintainer's channels, independent of the alarm channels
            "ntfy": flag("notify.health", "ntfy", False),
            "url": cp.get("notify.health", "ntfy_url", fallback="").strip(),
            "token": cp.get("notify.health", "ntfy_token", fallback="").strip(),
            "priority": num("notify.health", "ntfy_priority", 3, 1, 5, int),
            "sms_to": [n for n in re.split(r"[,\s]+",
                                          cp.get("notify.health", "sms_to", fallback="")) if n],
        },
        "sms": {
            "enabled": flag("notify.sms", "enabled", False),
            "provider": cp.get("notify.sms", "provider", fallback="twilio").strip().lower(),
            "to": [n.strip() for n in cp.get("notify.sms", "to", fallback="").split(",")
                   if n.strip()],
            "twilio_account_sid": cp.get("notify.sms", "twilio_account_sid", fallback="").strip(),
            "twilio_auth_token": cp.get("notify.sms", "twilio_auth_token", fallback="").strip(),
            "twilio_from": cp.get("notify.sms", "twilio_from", fallback="").strip(),
            "textbelt_key": cp.get("notify.sms", "textbelt_key", fallback="").strip(),
        },

        "arm_switch": {"enabled": flag("arm_switch", "enabled", False)},
        "sensor_check_time": None,
        "sensor_check_notify": flag("sensor_check", "notify", True),

        "log_level": cp.get("logging", "level", fallback="INFO").strip().upper(),
    }

    raw = cp.get("sensor_check", "time", fallback="").strip()
    if raw:
        cfg["sensor_check_time"] = _hhmm(raw, "time", "sensor_check")

    if cfg["retry_max_s"] < cfg["retry_min_s"]:
        raise ConfigError("[link] retry_max_s must be >= retry_min_s")
    if cfg["hb_enabled"] and not cfg["hb_url"]:
        raise ConfigError("[heartbeat] enabled = true but url is empty")
    if cfg["hb_mode"] not in ("ping", "kuma"):
        raise ConfigError(f"[heartbeat] mode must be ping or kuma, got {cfg['hb_mode']!r}")
    po, nt, sm = cfg["pushover"], cfg["ntfy"], cfg["sms"]
    if po["enabled"] and not (po["user_key"] and po["app_token"]):
        raise ConfigError("[notify.pushover] needs user_key and app_token")
    if nt["enabled"] and not nt["url"]:
        raise ConfigError("[notify.ntfy] needs url")
    hn = cfg["health"]
    if hn["ntfy"] and not hn["url"]:
        raise ConfigError("[notify.health] needs ntfy_url (ntfy = true)")
    if sm["enabled"] and not sm["to"]:
        raise ConfigError("[notify.sms] needs at least one number in to")
    for where, numbers in (("[notify.sms] to", sm["to"] if sm["enabled"] else []),
                           ("[notify.health] sms_to", hn["sms_to"])):
        bad = [n for n in numbers if not (n.startswith("+") and n[1:].isdigit())]
        if bad:
            raise ConfigError(f"{where}: numbers must look like +15551234567, got {bad}")
    # The SMS account in [notify.sms] serves alarms (enabled) and health (sms_to).
    if sm["enabled"] or hn["sms_to"]:
        if sm["provider"] == "twilio":
            if not (sm["twilio_account_sid"] and sm["twilio_auth_token"] and sm["twilio_from"]):
                raise ConfigError("[notify.sms] twilio needs twilio_account_sid, "
                                  "twilio_auth_token and twilio_from")
        elif sm["provider"] == "textbelt":
            if not sm["textbelt_key"]:
                raise ConfigError("[notify.sms] textbelt needs textbelt_key")
        else:
            raise ConfigError(f"[notify.sms] provider must be twilio or textbelt, "
                              f"got {sm['provider']!r}")

    # The inside button: one button and one set of LEDs, so one bypass time.
    if not cp.get("inside_button", "timer_enabled", fallback="").strip():
        raise ConfigError("[inside_button] needs timer_enabled")
    cfg["bypass_timer"] = flag("inside_button", "timer_enabled", True)
    cfg["bypass_minutes"] = 0
    if cfg["bypass_timer"]:
        if not cp.get("inside_button", "timer_minutes", fallback="").strip():
            raise ConfigError("[inside_button] needs timer_minutes (timer_enabled = true)")
        cfg["bypass_minutes"] = num("inside_button", "timer_minutes", 0, 0)
        if cfg["bypass_minutes"] <= 0:
            raise ConfigError("[inside_button] timer_minutes must be more than 0")

    cfg["outside_buttons"] = _outside_buttons(cp, num)
    cfg["groups"] = _groups(cp, cfg, num, flag)
    if not cfg["groups"]:
        raise ConfigError("no doors: add a [group.NAME] section with sensors = <door sensor IDs>")
    return cfg


def _named_sections(cp, prefix):
    """(section, name) for each [prefix.NAME] section, in file order."""
    out = []
    for sec in cp.sections():
        if sec.startswith(prefix + "."):
            name = sec[len(prefix) + 1:].strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                raise ConfigError(f"[{sec}]: the name after {prefix}. must be letters, "
                                  "digits, - or _ (e.g. [" + prefix + ".porch])")
            out.append((sec, name))
    return out


def _listed(value):
    """Lists: commas, spaces or line breaks between items (IDs never contain spaces)."""
    return [x for x in re.split(r"[,\s]+", value.strip()) if x]


def _outside_buttons(cp, num):
    from events import INSIDE_BUTTON
    buttons = []
    for sec, name in _named_sections(cp, "outside_button"):
        if name == INSIDE_BUTTON:
            raise ConfigError(f"[{sec}]: {INSIDE_BUTTON} is the inside button's name")
        uniq = cp.get(sec, "uniq", fallback="").strip()
        device_name = cp.get(sec, "name", fallback="").strip()
        if not (uniq or device_name):
            raise ConfigError(f"[{sec}] needs uniq (the button's MAC) or name")
        if not cp.get(sec, "bypass_minutes", fallback="").strip():
            raise ConfigError(f"[{sec}] needs bypass_minutes")
        minutes = num(sec, "bypass_minutes", 0, 0)
        if minutes <= 0:
            raise ConfigError(f"[{sec}] bypass_minutes must be more than 0")
        buttons.append({"name": name, "uniq": uniq, "device_name": device_name,
                        "debounce_s": num(sec, "debounce_s", 3, 0, 30),
                        "bypass_minutes": minutes})
    return buttons


def _groups(cp, cfg, num, flag):
    """GroupConfig objects from the [group.NAME] sections (empty list if none).
    A group states everything it does; there are no defaults to fall back on."""
    from events import INSIDE_BUTTON, ARM_SWITCH
    from groups import GroupConfig, validate_groups
    from policy import Schedule

    outside = [b["name"] for b in cfg["outside_buttons"]]
    groups = []
    for sec, name in _named_sections(cp, "group"):
        def req(key):
            v = cp.get(sec, key, fallback="").strip()
            if not v:
                raise ConfigError(f"[{sec}] needs {key}")
            return v

        sensors = _listed(cp.get(sec, "sensors", fallback=""))
        if not sensors:
            raise ConfigError(f"[{sec}] needs sensors (YoLink device IDs, comma-separated)")
        start = _hhmm(req("dnd_start"), "dnd_start", sec)
        end = _hhmm(req("dnd_end"), "dnd_end", sec)
        if start == end:
            raise ConfigError(f"[{sec}] dnd_start and dnd_end must differ")
        req("preflight_min")
        inputs = _listed(cp.get(sec, "bypass_inputs", fallback=""))
        bad = [i for i in inputs if i != INSIDE_BUTTON and i not in outside]
        if bad:
            known = ", ".join([INSIDE_BUTTON, *outside])
            raise ConfigError(f"[{sec}] bypass_inputs: no button called {', '.join(bad)} "
                              f"(known: {known}; outside buttons are [outside_button.NAME])")
        groups.append(GroupConfig(
            name=name, sensors=tuple(sensors), siren_id=cfg["siren_id"],
            schedule=Schedule(start, end),
            trigger_events=frozenset(cfg["trigger_events"]),
            preflight_min=num(sec, "preflight_min", 0, 0, 720),
            bypass_inputs=frozenset(inputs),
            bypass_timer=cfg["bypass_timer"], bypass_minutes=cfg["bypass_minutes"],
            manual_arm=ARM_SWITCH if (cfg["arm_switch"]["enabled"]
                                      and flag(sec, "manual_arm", True)) else None))
    validate_groups(groups)
    return groups
