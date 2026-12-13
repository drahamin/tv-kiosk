"""Local admin and fleet protocol. Profiles and network changes stay outside the web service."""
import json
import os
from pathlib import Path
import tempfile
import time

MODES = {"off":"Off · normal Ethernet", "internet":"Miami internet only",
         "full":"Miami internet + both LANs"}
STATUS = Path("/run/pi-tv-port/status.json")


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
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return result


def request(state, mode, confirmed):
    if mode not in MODES:
        raise ValueError("Invalid Ethernet mode")
    if mode != "off" and (not confirmed or not status()["ethernet_vpn_ready"]):
        raise ValueError("Confirm an isolated client cable and check Wi-Fi and Tailscale readiness.")
    with tempfile.NamedTemporaryFile(dir=state, mode="w", delete=False) as draft:
        draft.write(mode+"\n")
        draft.flush()
        os.fsync(draft.fileno())
    os.replace(draft.name, state/"ethernet-vpn-mode")
    return "Ethernet mode requested: " + MODES[mode]
