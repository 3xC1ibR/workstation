"""Local discovery, status and control using Govee's documented UDP protocol."""

import ipaddress
import json
import re
import socket
import time
from contextlib import contextmanager

GROUP = "239.255.255.250"
SCAN_PORT, REPLY_PORT, DEVICE_PORT = 4001, 4002, 4003


class ControlError(Exception):
    """A diagnostic safe to display and record locally."""


def decode_status(data):
    if data.get("onOff") not in (0, 1):
        return None
    state = {"power": "on" if data["onOff"] else "off"}
    brightness = data.get("brightness")
    if type(brightness) is int and 0 <= brightness <= 100:
        state["brightness"] = brightness
    temperature = data.get("colorTemInKelvin", 0)
    color = data.get("color")
    if type(temperature) is int and temperature > 0:
        state["kelvin"] = temperature
    elif temperature == 0 and isinstance(color, dict):
        components = [color.get(key) for key in "rgb"]
        if all(type(value) is int and 0 <= value <= 255 for value in components):
            state["rgb"] = bytes(components).hex().upper()
    return state


def instruction(setting, value):
    if setting == "power":
        return "turn", {"value": int(value == "on")}
    if setting == "brightness":
        return "brightness", {"value": value}
    if setting not in ("rgb", "kelvin"):
        raise ControlError("Unknown light setting")
    channels = bytes.fromhex(value) if setting == "rgb" else bytes(3)
    return "colorwc", {
        "color": dict(zip("rgb", channels)),
        "colorTemInKelvin": value if setting == "kelvin" else 0,
    }


@contextmanager
def connection():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        try:
            client.bind(("", REPLY_PORT))
        except OSError as error:
            raise ControlError(
                "Cannot listen on UDP 4002. Check for another Govee controller."
            ) from error
        interface = socket.inet_aton("0.0.0.0")
        client.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        client.setsockopt(
            socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + interface
        )
        yield LocalNetwork(client)


class LocalNetwork:
    def __init__(self, client):
        self.client = client
        self.addresses = {}

    def send(self, address, port, command, data):
        packet = {"msg": {"cmd": command, "data": data}}
        self.client.sendto(json.dumps(packet, separators=(",", ":")).encode(), (address, port))

    def responses(self, command, duration):
        deadline = time.monotonic() + duration
        while (remaining := deadline - time.monotonic()) > 0:
            self.client.settimeout(remaining)
            try:
                packet, (address, _) = self.client.recvfrom(4096)
            except TimeoutError:
                return
            try:
                message = json.loads(packet)["msg"]
                if message["cmd"] == command and isinstance(message["data"], dict):
                    yield address, message["data"]
            except (ValueError, KeyError, TypeError, RecursionError):
                continue

    def discover(self):
        models, hosts = {}, {}
        self.addresses.clear()
        for _ in range(3):
            self.send(GROUP, SCAN_PORT, "scan", {"account_topic": "reserve"})
            for address, data in self.responses("scan", 0.7):
                if data.get("ip") != address or not ipaddress.ip_address(address).is_private:
                    continue
                identifier = str(data.get("device", "")).upper()
                model = str(data.get("sku", "")).upper()
                if not re.fullmatch(r"(?:[0-9A-F]{2}:){5,7}[0-9A-F]{2}", identifier):
                    continue
                if not re.fullmatch(r"[HR][A-Z0-9]{4,6}", model):
                    continue
                if (
                    self.addresses.setdefault(identifier, address) != address
                    or hosts.setdefault(address, identifier) != identifier
                    or models.setdefault(identifier, model) != model
                ):
                    raise ControlError(
                        "Conflicting Govee identities. Repeat discovery before control."
                    )
        return models

    def status(self, identifier):
        host = self.addresses[identifier]
        for _ in range(2):
            self.send(host, DEVICE_PORT, "devStatus", {})
            for sender, data in self.responses("devStatus", 0.65):
                if sender == host and (state := decode_status(data)):
                    return state
        raise ControlError("No valid status reply from light")

    def change(self, identifier, setting, value):
        command, data = instruction(setting, value)
        self.send(self.addresses[identifier], DEVICE_PORT, command, data)
        time.sleep(0.15)
