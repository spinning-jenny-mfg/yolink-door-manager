"""YoLink MQTT connection and its supervision (one shared link for all groups)."""
import json
import logging
import time
import uuid
import paho.mqtt.client as mqtt
log = logging.getLogger("door_alert")
MQTT_CONNECT_TIMEOUT_S = 30

class MqttLink:
    """One MQTT connection to YoLink's broker. Never reconnects by itself.

    Callbacks run on paho's thread and only post events tagged with this
    connection's generation number, so events from a connection that has
    already been replaced are recognized and ignored.
    """

    def __init__(self, gen, cfg, token, home_id, events):
        self.gen = gen
        self.token = token
        self.started = time.monotonic()
        self.events = events
        topic = f"yl-home/{home_id}/+/report"
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                        client_id=f"doorctl-{uuid.uuid4().hex[:12]}")
        c.username_pw_set(token)  # username = access token, no password
        # The supervisor owns reconnection; keep paho's own retry out of the way.
        c.reconnect_delay_set(min_delay=600, max_delay=600)

        def on_connect(cl, _u, _f, rc, _p):
            if rc.is_failure:
                events.put(("mqtt_down", gen, f"refused: {rc}"))
                return
            cl.subscribe(topic, qos=0)
            events.put(("mqtt_up", gen, None))

        def on_connect_fail(_cl, _u):
            events.put(("mqtt_down", gen, "connect failed"))

        def on_disconnect(_cl, _u, _f, rc, _p):
            events.put(("mqtt_down", gen, f"disconnected: {rc}"))

        def on_message(_cl, _u, msg):
            try:
                payload = json.loads(msg.payload)
            except ValueError:
                return
            events.put(("report", gen, payload))

        c.on_connect = on_connect
        c.on_connect_fail = on_connect_fail
        c.on_disconnect = on_disconnect
        c.on_message = on_message
        self.client = c
        c.connect_async(cfg["mqtt_host"], cfg["mqtt_port"], keepalive=60)
        c.loop_start()

    def close(self):
        c = self.client
        c.on_connect = c.on_connect_fail = c.on_disconnect = c.on_message = None
        try:
            c.disconnect()
        except Exception:
            pass
        c.loop_stop()


class LinkManager:
    """Owns the one shared MQTT connection (wildcard subscription for the whole
    home) and its token-renewal and reconnect supervision.

    Knows nothing about groups, modes or policy. The coordinator says when the
    link is wanted (`want`) and no longer wanted (`release`); this class decides
    how to get and keep a connection, and reports connection events back
    through the event queue, tagged with a generation number.

    `ensure(why)` must return True when the YoLink API is usable (token, home);
    `on_auth_failure()` is called when the broker refuses the token;
    `transport` builds a connection (MqttLink; tests pass a fake broker).
    """

    def __init__(self, cfg, events, yl, ensure, on_auth_failure, transport=None):
        self.cfg, self.events, self.yl = cfg, events, yl
        self.ensure = ensure
        self.on_auth_failure = on_auth_failure
        self.transport = transport or MqttLink
        self.gen = 0
        self.link = None                  # active MqttLink
        self.pending = None               # MqttLink being brought up
        self.retry_at = 0.0
        self.backoff = cfg["retry_min_s"]
        self.link_down_since = None       # monotonic; None while up or not wanted

    def live_gens(self):
        return {l.gen for l in (self.link, self.pending) if l is not None}

    # ---- demand ----------------------------------------------------------------

    def want(self, mono):
        """The link has just become wanted: connect promptly, count downtime."""
        if self.link is None and self.pending is None:
            self.retry_at = 0.0
            self.backoff = self.cfg["retry_min_s"]
            self.link_down_since = mono

    def release(self):
        """No longer wanted by anyone: disconnect; downtime no longer counts."""
        self.teardown()
        self.link_down_since = None

    # ---- supervision -------------------------------------------------------

    def service(self, mono):
        if self.pending and mono - self.pending.started > MQTT_CONNECT_TIMEOUT_S:
            self.on_down(self.pending.gen, "connect timed out")

        if self.link is None and self.pending is None:
            if mono >= self.retry_at:
                self.start_connection("connect")
        elif (self.link and self.pending is None and mono >= self.retry_at
              and (self.yl.token_age_fraction() >= self.cfg["refresh_fraction"]
                   or self.link.token != self.yl.token)):
            # Renewal due, or a renewed token whose new connection failed earlier.
            self.start_connection("token renewal")

    def start_connection(self, why):
        """Get a token if needed, then open a new MQTT connection as pending.
        While renewing, the old connection stays up until the new one is."""
        if not self.ensure(why):
            self.schedule_retry()
            return
        self.gen += 1
        log.info("%s: opening MQTT connection #%d", why, self.gen)
        try:
            self.pending = self.transport(self.gen, self.cfg, self.yl.token,
                                          self.yl.home_id, self.events)
        except (OSError, ValueError) as e:
            log.warning("%s: MQTT setup failed: %s", why, e)
            self.pending = None
            self.schedule_retry()

    def on_up(self, gen, note=""):
        """Promote the pending connection. True if it was promoted."""
        if not self.pending or gen != self.pending.gen:
            return False
        if self.link:
            self.link.close()  # connect-before-disconnect: drop the old one now
        self.link, self.pending = self.pending, None
        log.info("MQTT connection #%d up%s", gen, note)
        self.backoff = self.cfg["retry_min_s"]
        self.retry_at = 0.0
        self.link_down_since = None
        return True

    def on_down(self, gen, why):
        if self.pending and gen == self.pending.gen:
            log.warning("MQTT connection #%d failed: %s", gen, why)
            self.pending.close()
            self.pending = None
        elif self.link and gen == self.link.gen:
            log.warning("MQTT connection #%d lost: %s", gen, why)
            self.link.close()
            self.link = None
            if self.link_down_since is None:
                self.link_down_since = time.monotonic()
        else:
            return
        if "authoriz" in why.lower() or "user name" in why.lower():
            self.on_auth_failure()
        self.schedule_retry()

    def schedule_retry(self):
        self.retry_at = time.monotonic() + self.backoff
        log.info("retrying in %g s", self.backoff)
        self.backoff = min(self.backoff * 2, self.cfg["retry_max_s"])

    def teardown(self):
        for l in (self.pending, self.link):
            if l is not None:
                l.close()
        self.pending = self.link = None
