"""Which channels carry which kind of notification.

A deliberately small mapping, not a rule engine: alarms go to the caregiver's
channels (Pushover, ntfy, SMS); the health status goes to Uptime Kuma or a ping
URL. The sensor check's pushes go to the maintainer's channel
(notification.HealthNotifier).
"""
from dataclasses import dataclass

@dataclass(frozen=True)
class NotificationPolicy:
    alarm_channels: tuple[str, ...]
    health_enabled: bool
    health_mode: str

    @classmethod
    def from_config(cls, cfg):
        return cls(
            alarm_channels=tuple(name for name in ("pushover", "ntfy", "sms")
                                 if cfg[name]["enabled"]),
            health_enabled=cfg["hb_enabled"],
            health_mode=cfg["hb_mode"],
        )

    def routes(self, event_kind):
        if event_kind in ("alarm.triggered", "alarm.siren_failed"):
            return self.alarm_channels
        if event_kind == "health.status":
            return ("kuma" if self.health_mode == "kuma" else "ping",) if self.health_enabled else ()
        return ()
