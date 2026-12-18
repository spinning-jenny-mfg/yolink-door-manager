"""YoLink API session readiness: token, home, device list and hub.

Used by the link manager (before connecting), the health check, and anything
else that calls the YoLink HTTP API. Siren details are not its concern: an
unreachable siren must never make the API count as unusable.
"""
import logging

import requests

from yolink_client import YoLinkError

log = logging.getLogger("door_alert")


class YoLinkSession:
    def __init__(self, cfg, yl, required_devices):
        """required_devices(): device IDs that must exist on the account
        (every group's sensors and sirens)."""
        self.cfg, self.yl = cfg, yl
        self.required_devices = required_devices
        self.force_new_token = False     # set when the broker refuses the token
        self.hub_id = None
        self.hub_note = None             # why the hub can't be checked, if so

    def ensure(self, why):
        """True when the API is usable: a valid token, the home and its devices."""
        try:
            self._ensure_token()
            if self.yl.home_id is None:
                self.yl.load_home()
                for dev in self.required_devices():
                    if dev not in self.yl.devices:
                        raise YoLinkError(f"device {dev} from config is not on this account")
                self._find_hub()
            return True
        except (YoLinkError, requests.RequestException, ValueError) as e:
            log.warning("%s: YoLink API error: %s", why, e)
            return False

    def _ensure_token(self):
        if (self.force_new_token or self.yl.token is None
                or self.yl.token_age_fraction() >= self.cfg["refresh_fraction"]):
            if self.force_new_token or self.yl.token is None:
                self.yl.get_token()
                how = "client_credentials"
            else:
                how = self.yl.renew_token()
            self.force_new_token = False
            log.info("token obtained via %s (expires in %.0f min)", how,
                     self.yl.expires_in / 60)

    def _find_hub(self):
        if not self.cfg["check_hub"]:
            return
        try:
            self.hub_id, hub_type = self.yl.find_hub(self.cfg["hub_id"])
            self.hub_note = None if self.hub_id else "no hub found on account"
            if self.hub_id:
                log.info("hub: %s (%s)", self.yl.name(self.hub_id), hub_type)
            else:
                log.warning("health: no hub found on the account; hub not checked")
        except YoLinkError as e:
            self.hub_note = str(e)
            log.error("health: %s", e)
