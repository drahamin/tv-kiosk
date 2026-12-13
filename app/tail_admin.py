"""Admin controls for the optional, isolated Miami exit client."""
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

RUN = Path("/run/pitv-manager")
ACTIONS = ("enable","disable","reconnect","test","logout")
LOGIN = re.compile(r"https://login\.tailscale\.com/a/[a-zA-Z0-9_-]{6,100}")


def status(folder=RUN):
    result = dict(tailscale_v="1",tailscale_enabled=False,tailscale_state="Off",
                  tailscale_name="",tailscale_ip="",tailscale_version="",tailscale_exit="",tailscale_test="")
    try:
        path = folder/"status.json"
        row = json.loads(path.read_text())
        if not isinstance(row,dict):
            raise ValueError()
        for key in ("state","name","ip","version","exit","test"):
            result["tailscale_"+key] = str(row.get(key,""))[:100]
        result["tailscale_enabled"] = row.get("enabled") is True
        if not 0 <= time.time()-path.stat().st_mtime < 90:
            result.update(tailscale_state="Status stale",tailscale_exit="")
    except (OSError,ValueError):
        result["tailscale_state"]="Waiting for management service"
    return result


def request(folder,action):
    if action not in ACTIONS:
        raise ValueError("Invalid Tailscale request")
    if action in ("disable","logout","reconnect","enable"):
        with tempfile.NamedTemporaryFile(dir=folder,mode="w",delete=False) as file:
            file.write("off\n")
        os.replace(file.name,folder/"ethernet-vpn-mode")
    with tempfile.NamedTemporaryFile(dir=folder,mode="w",delete=False) as file:
        file.write(action+":"+secrets.token_hex(16))
    os.replace(file.name,folder/"tailscale-request")
    return "Tailscale "+action+" requested · refresh in 30 seconds"


def login(folder=RUN):
    try:
        path = folder/"login"
        value = path.read_text().strip()
        if 0 <= time.time()-path.stat().st_mtime < 180 and LOGIN.fullmatch(value):
            return value
    except OSError:
        pass
    return ""
