"""Pinned NETGEAR transport and access-list decoding for the household router."""
import base64
import html
import re
import ssl
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from http.cookies import SimpleCookie

sys.path.insert(0, "/opt/projects/.agent-os/agents/shared")
import nighthawk_soap as soap
from nighthawk_focus import FocusError, FocusRouter, INFRASTRUCTURE, STATE as SHARED_STATE, lock, save

MAC = re.compile(r"\b(?:[A-Fa-f0-9]{2}:){5}[A-Fa-f0-9]{2}\b")
SESSION_LOCK = SHARED_STATE.parent / "session.lock"
SOAP_RULE_LABELS = {"Allow": "Allowed", "Block": "Blocked"}


class AccessError(Exception):
    """Diagnostic suitable for the local operations ledger."""


def parse_policy(text, mac):
    def field(name, pattern):
        found = re.findall(r'\bvar\s+' + name + r'\s*=\s*"?(' + pattern + r')"?\s*;', text)
        if len(found) != 1:
            raise AccessError("invalid-access-list-header")
        return found[0]

    def rows(name, count):
        entries = re.findall(r'\bvar\s+' + name + r'(\d+)\s*=\s*"((?:\\.|[^"\\])*)"\s*;', text)
        indexes = sorted(int(i) for i, value in entries)
        if indexes not in (list(range(count)), list(range(1, count + 1))):
            raise AccessError("incomplete-access-list")
        return {int(i): html.unescape(value) for i, value in entries}

    found = []
    connected = int(field("access_control_device_num", r"\d+"))
    names = rows("access_control_device_name", connected)
    for index, value in rows("access_control_device", connected).items():
        state, ip, address, *_ = value.split("*")
        if address.upper() == mac:
            found.append((state, True, names[index], ip))
    for group, state in (("allowed", "Allowed"), ("blocked", "Blocked")):
        prefix = group + "_no_connect"
        for value in rows(prefix, int(field(prefix + "_num", r"\d+"))).values():
            addresses = list(MAC.finditer(value))
            if len(addresses) == 1 and addresses[0][0].upper() == mac:
                found.append((state, False, value[:addresses[0].start()].strip(), None))
    if len(found) > 1:
        raise AccessError("ambiguous-device-record")
    state, connected_now, name, ip = found[0] if found else ("Unknown", False, None, None)
    if state not in ("Allowed", "Blocked", "Unknown"):
        raise AccessError("unrecognized-device-rule")
    return dict(enabled=field("enable_block_device", "[01]") == "1", rule=state,
                connected=connected_now, name=name, ip=ip)


def read_attached_policies():
    router = FocusRouter(enabled=False, pause_seconds=0.2)
    try:
        router.authenticate()
        enabled = router.master_enabled()
        rows = router.devices()
    except (FocusError, soap.RouterError) as error:
        raise AccessError(str(error)) from error
    finally:
        router.close()
    attached = {}
    for row in rows:
        rule = SOAP_RULE_LABELS.get(row.get("AllowOrBlock"))
        if rule is None:
            raise AccessError("unrecognized-device-rule")
        attached[row["MAC"].upper()] = dict(
            enabled=enabled,
            rule=rule,
            connected=True,
            name=row.get("Name"),
            ip=row.get("IP"),
        )
    return enabled, attached


def read_access_table(timeout=8, settle_seconds=2):
    cookies = SimpleCookie()
    authorization = None

    def get(path, referer):
        nonlocal authorization
        for _ in range(2):
            headers = {"Accept": "text/html", "Referer": "https://" + soap.GATEWAY + referer}
            if authorization:
                headers["Authorization"] = authorization
            if cookies:
                headers["Cookie"] = "; ".join(k + "=" + v.value for k, v in cookies.items())
            connection = soap.PinnedConnection(soap.GATEWAY, 443, timeout=timeout,
                                               context=ssl._create_unverified_context())
            try:
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                for header, value in response.getheaders():
                    if header.lower() == "set-cookie":
                        cookies.load(value)
                if response.status == 401 and not authorization and response.getheader("WWW-Authenticate", "").lower().startswith("basic "):
                    credentials = soap.USERNAME_PATH.read_text().strip() + ":" + soap.PASSWORD_PATH.read_text().strip()
                    authorization = "Basic " + base64.b64encode(credentials.encode()).decode()
                    continue
                if response.status != 200:
                    raise AccessError("admin-http-" + str(response.status))
                body = response.read(1_048_577)
                if len(body) > 1_048_576:
                    raise AccessError("oversized-access-list")
                return body.decode("utf-8", "replace")
            finally:
                connection.close()
        raise AccessError("admin-login-failed")

    get("/adv_index.htm", "/")
    page = get("/access_control.htm", "/adv_index.htm")
    if "accesscontrol_show.htm" not in page.lower():
        raise AccessError("access-list-view-unavailable")
    time.sleep(settle_seconds)
    return get("/AccessControl_show.htm", "/access_control.htm")


def read_policy(mac):
    normalized = mac.upper()
    try:
        _, attached = read_attached_policies()
    except AccessError:
        attached = None
    if attached is not None and normalized in attached:
        return attached[normalized]
    return parse_policy(read_access_table(), normalized)


def change_rule(device, rule):
    """Send only a per-device operation. Master and site rules have no setter here."""
    mac = device["mac"]
    if not MAC.fullmatch(mac) or mac in INFRASTRUCTURE.values() or rule not in ("Allow", "Block"):
        raise AccessError("invalid-device-change")
    client = soap.ReadOnlyRouter()
    client.authenticate()

    def send(method, fields):
        time.sleep(1)
        root = ET.Element(f"{{{soap.ENVELOPE}}}Envelope")
        ET.SubElement(ET.SubElement(root, f"{{{soap.ENVELOPE}}}Header"), "SessionID").text = soap.SESSION_ID
        service = soap.PREFIX + "DeviceConfig:1"
        action = ET.SubElement(ET.SubElement(root, f"{{{soap.ENVELOPE}}}Body"), f"{{{service}}}{method}")
        for key, value in fields.items():
            ET.SubElement(action, key).text = value
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": service + "#" + method}
        if client.cookie:
            headers["Cookie"] = client.cookie
        request = urllib.request.Request("https://" + soap.GATEWAY + "/soap/server_sa/",
                                         data=ET.tostring(root, encoding="utf-8"), headers=headers)
        with client.opener.open(request, timeout=8) as reply:
            payload = reply.read(1_048_577)
            if len(payload) > 1_048_576:
                raise AccessError("oversized-router-response")
            soap.parse_xml(payload)
    try:
        send("ConfigurationStarted", {"NewSessionID": soap.SESSION_ID})
        try:
            send("SetBlockDeviceByMAC", {"NewMACAddress": mac, "NewAllowOrBlock": rule})
        finally:
            send("ConfigurationFinished", {"NewStatus": "ChangesApplied"})
    finally:
        client.close()
