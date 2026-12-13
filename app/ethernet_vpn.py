"""Local admin and fleet protocol. Profiles and network changes stay outside the web service."""
import json
import hashlib
import re
import os
from pathlib import Path
import tempfile
import time

MODES = {"off":"Off · normal Ethernet", "internet":"Miami internet only",
         "full":"Miami internet + both LANs"}
STATUS = Path("/run/pi-tv-port/status.json")
RADIOS={"wired":"Wi-Fi → Ethernet", "auto":"Ethernet → Auto (USB preferred)",
        "builtin":"Ethernet → Built-in Wi-Fi", "usb":"Ethernet → USB Wi-Fi"}


def status(path=STATUS):
    result = dict(ethernet_vpn="off", ethernet_vpn_ready=False,
                  ethernet_vpn_status="Not provisioned · Miami Tailscale exit node required")
    try:
        record = json.loads(path.read_text())
        if record["mode"] not in MODES:
            raise ValueError()
        result["ethernet_vpn"] = record["mode"]
        if not 0 <= time.time() - path.stat().st_mtime < 35:
            result["ethernet_vpn_status"] = "Sharing service not reporting"
        else:
            result["ethernet_vpn_ready"] = record["ready"] is True
            result["ethernet_vpn_status"] = str(record["message"])[:120]
            if record.get("radio") in RADIOS:
                result.update(sharing_v="1",sharing_radio=record["radio"],sharing_ssid=record.get("ssid","Home"))
            else:
                result["sharing_v"]="pending"
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return result


def request(state, mode, confirmed):
    if mode not in MODES:
        raise ValueError("Invalid Ethernet mode")
    if mode != "off" and (not confirmed or not status()["ethernet_vpn_ready"]):
        raise ValueError("Confirm an isolated client cable and check Wi-Fi and Tailscale readiness.")
    save(state,mode)
    return "Ethernet mode requested: " + MODES[mode]


def hotspot(state,mode,radio,ssid,password):
    info=status()
    if info.get("sharing_radio")=="wired" and info["ethernet_vpn"]!="off":
        raise ValueError("Turn off wired sharing before configuring the hotspot")
    if info.get("sharing_v")!="1" or radio not in ("builtin","usb","auto") or mode not in ("internet","full"):
        raise ValueError("Hotspot not supported or invalid mode")
    if not isinstance(ssid,str) or not re.fullmatch("[A-Za-z0-9_.-][A-Za-z0-9_. -]{0,31}",ssid) or ssid!=ssid.strip():
        raise ValueError("Invalid hotspot name")
    if not isinstance(password,str) or not password.isascii() or not password.isprintable() or not 8<=len(password)<=63:
        raise ValueError("Enter an 8–63 character Wi-Fi password")
    key=hashlib.pbkdf2_hmac("sha1",password.encode(),ssid.encode(),4096,32).hex()
    save(state,json.dumps(dict(mode=mode,radio=radio,ssid=ssid,key=key)))
    return "Hotspot requested · requires Ethernet internet and Miami VPN"


def save(state,value):
    with tempfile.NamedTemporaryFile(dir=state, mode="w", delete=False) as draft:
        draft.write(value+"\n")
        draft.flush()
        os.fsync(draft.fileno())
    os.replace(draft.name, state/"ethernet-vpn-mode")
