"""Shared setup for the offline code tests. Import this first in every test module.

- Puts ../src on the import path, so the tests import the real program modules.
- Stands in for gpiozero and paho-mqtt when they aren't installed (or there's
  no GPIO): the code under test is real, only the device libraries are faked.
- config(): the shipped config.ini.example, with dummy credentials and IDs.

No test here touches real GPIO, Bluetooth, MQTT, YoLink or a notification
service. Those checks live in ../hw_test and are run by hand on the Pi.
"""
import pathlib
import sys
import tempfile
import types
from unittest.mock import Mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
CONFIG_EXAMPLE = ROOT / "deploy" / "config.ini.example"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

if "gpiozero" not in sys.modules:
    gpio = types.ModuleType("gpiozero")
    gpio.LED = type("LED", (), {})
    gpio.Button = type("Button", (), {})
    sys.modules["gpiozero"] = gpio
if "paho.mqtt.client" not in sys.modules:
    paho = types.ModuleType("paho")
    mqtt_pkg = types.ModuleType("paho.mqtt")
    mqtt_client = types.ModuleType("paho.mqtt.client")
    mqtt_client.CallbackAPIVersion = types.SimpleNamespace(VERSION2=2)
    mqtt_client.Client = Mock()
    sys.modules.update({"paho": paho, "paho.mqtt": mqtt_pkg, "paho.mqtt.client": mqtt_client})
    paho.mqtt = mqtt_pkg
    mqtt_pkg.client = mqtt_client


def example_text():
    """config.ini.example with dummy credentials and device IDs filled in."""
    return (CONFIG_EXAMPLE.read_text()
            .replace("uaid       =", "uaid       = TEST")
            .replace("secret_key =", "secret_key = TEST")
            .replace("sensors =                   ;", "sensors = sensor-1 ;")
            .replace("siren_id       =", "siren_id       = siren-1"))


def config(text=None):
    """Parse the example (or the given INI text) with the real config loader."""
    from config import load_config
    with tempfile.NamedTemporaryFile(mode="w", suffix=".ini") as f:
        f.write(text if text is not None else example_text())
        f.flush()
        return load_config(f.name)
