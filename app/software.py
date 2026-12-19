"""Bounded, non-secret status shared by the local admin and signed HA report."""
import os
import platform
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Written by the root updater in a root-owned directory (world-readable).
UPDATE_LOG = Path("/var/log/tv-kiosk/update.log")


def command(*args):
    try:
        return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env=dict(os.environ, XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}"),
                              text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def history(rows):
    result = []
    seen = set()
    for row in rows.splitlines():
        match = re.fullmatch(r"([0-9a-f]{40}) HEAD@\{(\d+)\}", row)
        if match and match[1] not in seen:
            result.append({"version":match[1][:7], "at":int(match[2])})
            seen.add(match[1])
            if len(result) == 6:
                break
    return result


def snapshot(state, update_log=UPDATE_LOG):
    installed = command("git","-c",f"safe.directory={ROOT}","-C",str(ROOT),"reflog","show",
                        "-40","--date=unix","--format=%H %gD","HEAD")
    try:
        os_name = platform.freedesktop_os_release().get("PRETTY_NAME","Unknown")
    except (OSError, AttributeError):
        os_name = platform.system()
    versions = command("dpkg-query","-W","-f="+r"${Package} ${Version}\n","chromium","cog")
    info = dict(history=history(installed), os=os_name[:100], kernel=platform.release(),
                browser_version=versions.replace("\n",", ")[:100] or "Unknown")
    for user, keys, units in [
        ([], ("web","updater","reporting","proxy"),
         ("tv-kiosk-web.service","tv-kiosk-update.timer","tv-kiosk-fleet.timer","nginx.service")),
        (["--user"], ("remote","browser"), ("tv-kiosk-remote.service","tv-kiosk-browser.service"))]:
        statuses = command("systemctl",*user,"is-active",*units).splitlines()
        info.update({key:statuses[i] if i<len(statuses) else "unknown" for i,key in enumerate(keys)})
    # Fall back to the older kiosk-folder location until the new updater has run once.
    path = update_log if update_log.exists() else state/"update.log"
    try:
        with path.open("rb") as log:
            text = log.read(8192).decode(errors="replace")
        info["checked"] = int(path.stat().st_mtime)
    except OSError:
        text = ""
    match = re.search(r"Miami HA (release|signed recovery) ([0-9a-f]{7,40}) via (\S+)", text)
    if match:
        info["offered"] = match[2][:7]
        info["source"] = {"offline":"Signed file","GitHub":"Signed recovery",
                          "http://192.168.86.10:8117":"Miami HA · LAN"}.get(match[3],"Miami HA · Cloudflare")
    update = dict(line.split("=", 1) for line in command(
        "systemctl","show","tv-kiosk-update.service","--property=Result,ActiveState"
    ).splitlines() if "=" in line)
    result = update.get("Result")
    if update.get("ActiveState") in ("active","activating"):
        result = "Updating"
    elif "Offline package rejected" in text:
        result = "Offline package rejected"
    elif "skipped" in text or "No Git origin" in text:
        result = "Skipped"
    elif not info.get("checked"):
        result = "Not checked"
    info["update_state"] = result or "Unknown"
    return info
