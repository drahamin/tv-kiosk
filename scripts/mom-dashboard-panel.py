#!/usr/bin/env python3
"""Operate the Baiamonte dashboard control panel through local DevTools."""

import json
import runpy
import sys
from pathlib import Path
from urllib.parse import urlparse

controller = Path(__file__).resolve().with_name("browser-controller.py")
if not controller.is_file():
    controller = Path("/opt/tv-kiosk/scripts/browser-controller.py")
runtime = runpy.run_path(str(controller))
KIOSK_VARIANT = runtime["KIOSK_VARIANT"]
DEBUG_PORT = runtime["DEBUG_PORT"]
devtools = runtime["devtools"]
websocket_command = runtime["websocket_command"]
MOM_PANEL_ORIGIN = "http://127.0.0.1:18101"
CONFIG_PATH = Path.home() / ".config/tv-kiosk/kiosk.json"
PANEL_ACTIONS = {"close", "toggle", "previous_control", "next_control", "decrease", "increase", "activate"}


def baiamonte_panel_url():
    """Return the one configured Baiamonte page this helper may control."""
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ""
    for page in config.get("pages", []):
        if not isinstance(page, dict) or not page.get("enabled") or not isinstance(page.get("url"), str):
            continue
        value = page["url"].rstrip("/")
        try:
            parsed = urlparse(value)
        except ValueError:
            continue
        if (parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and
                not parsed.password and not parsed.query and not parsed.fragment):
            return value
    return ""


def mom_panel_action(action):
    """Operate only the unique visible Baiamonte page, never arbitrary tabs."""
    if KIOSK_VARIANT == "mom":
        expected_url = MOM_PANEL_ORIGIN
        ports = (DEBUG_PORT, DEBUG_PORT + 1)
    elif KIOSK_VARIANT == "baiamonte":
        expected_url = baiamonte_panel_url()
        ports = (DEBUG_PORT,)
    else:
        return False
    if not expected_url or action not in PANEL_ACTIONS:
        return False
    targets = []
    for port in ports:
        try:
            pages = devtools("/json/list", timeout=0.5, port=port)
        except (OSError, ValueError):
            continue
        if not isinstance(pages, list):
            continue
        for page in pages:
            if (not isinstance(page, dict) or page.get("type") != "page" or
                    not isinstance(page.get("id"), str) or
                    not isinstance(page.get("url"), str) or
                    page["url"].rstrip("/") != expected_url):
                continue
            socket_url = page.get("webSocketDebuggerUrl")
            if not isinstance(socket_url, str):
                continue
            try:
                socket_target = urlparse(socket_url)
                if (socket_target.scheme == "ws" and socket_target.hostname == "127.0.0.1" and
                        socket_target.port == port and
                        socket_target.path == "/devtools/page/" + page.get("id", "")):
                    targets.append(socket_url)
            except ValueError:
                continue
    if len(targets) != 1:
        return False
    # Check the document again inside Chromium to avoid acting after navigation.
    parsed_expected = urlparse(expected_url)
    expected_origin = f"{parsed_expected.scheme}://{parsed_expected.netloc}"
    expected_path = parsed_expected.path.rstrip("/")
    expression = (
        "(() => { if (location.origin !== " + json.dumps(expected_origin) +
        " || location.pathname.replace(/\\/$/, '') !== " + json.dumps(expected_path) +
        " || document.visibilityState !== 'visible' "
        "|| document.title !== 'Tenuta Baiamonte Live') return false; "
        "const panel = document.getElementById('tvControlPanel'); "
        "if (!panel) return false; const action = " + json.dumps(action) + "; "
        "if (action === 'toggle') { const button=document.getElementById('controlToggle'); "
        "if (!button) return false; button.click(); return true; } "
        "if (action === 'close') { if (panel.hidden) return false; "
        "const button=document.getElementById('controlClose'); if (!button) return false; "
        "button.click(); return true; } if (panel.hidden) return false; "
        "const controls=[...panel.querySelectorAll('select,input,button')].filter(node => "
        "!node.disabled && !node.hidden && node.getClientRects().length); if (!controls.length) return false; "
        "let index=controls.indexOf(document.activeElement); if (index < 0) index=0; "
        "if (action === 'previous_control' || action === 'next_control') { "
        "index=(index+(action === 'previous_control'?-1:1)+controls.length)%controls.length; "
        "controls[index].focus(); return true; } const active=controls[index]; "
        "if (action === 'activate') { active.click(); return true; } "
        "const delta=action === 'increase'?1:-1; if (active.tagName === 'SELECT') { "
        "active.selectedIndex=(active.selectedIndex+delta+active.options.length)%active.options.length; "
        "active.dispatchEvent(new Event('change',{bubbles:true})); return true; } "
        "if (active.matches('input[type=range]')) { if (delta>0) active.stepUp(); else active.stepDown(); "
        "active.dispatchEvent(new Event('input',{bubbles:true})); "
        "active.dispatchEvent(new Event('change',{bubbles:true})); return true; } "
        "index=(index+delta+controls.length)%controls.length; controls[index].focus(); return true; })()"
    )
    try:
        result = websocket_command(targets[0], "Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
        }, timeout=0.5)
        return result.get("result", {}).get("value") is True
    except (OSError, ValueError, RuntimeError, KeyError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if len(sys.argv) == 2 and mom_panel_action(sys.argv[1]) else 1)
