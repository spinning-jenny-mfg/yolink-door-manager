"""Current-state reconciliation.

Reconciler fetches sensors' current state over HTTP when a group asks (arming,
reconnect, and periodically while connected). Reconciliation is mandatory
infrastructure, not policy: the group's policy decides what an observed state
means. The same getState call also refreshes the sensor's health (battery,
last report), so the nightly checks cost nothing extra.
"""
import logging

import requests

from yolink_client import YoLinkError

log = logging.getLogger("door_alert")
RECONCILE_RETRY_S = 30


class Reconciler:
    def __init__(self, cfg, read):
        """read(device_id, mono) -> the device's getState data (DeviceHealth.read)."""
        self.cfg, self.read = cfg, read
        self.due = {}            # group name -> monotonic time due, or None

    def request(self, group_name, mono):
        self.due[group_name] = mono

    def cancel(self, group_name):
        self.due[group_name] = None

    def is_due(self, group_name, mono):
        t = self.due.get(group_name)
        return t is not None and mono >= t

    def run(self, group, mono):
        """Check every sensor in the group. Returns [(device_id, state), ...] for
        the sensors read. If one can't be read, stops and retries the group in
        30 s; the sensors already read are still returned."""
        self.due[group.name] = mono + self.cfg["reconcile_min"] * 60
        observed = []
        for device_id in group.sensors:
            try:
                data = self.read(device_id, mono)
                state = (data.get("state") or {}).get("state")
            except (YoLinkError, requests.RequestException, ValueError, AttributeError) as e:
                log.warning("door check failed: %s", e)
                self.due[group.name] = mono + RECONCILE_RETRY_S
                return observed
            log.debug("door check: %s", state)
            observed.append((device_id, state))
        return observed
