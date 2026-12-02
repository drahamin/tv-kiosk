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
baiamonte_managed_lan_url = runtime["baiamonte_managed_lan_url"]
MOM_PANEL_ORIGIN = "http://127.0.0.1:18101"
BAIAMONTE_TV_ORIGIN = "http://192.168.0.10:8101"
CONFIG_PATH = Path.home() / ".config/tv-kiosk/kiosk.json"
PANEL_ACTIONS = {"close", "toggle", "previous_control", "next_control", "decrease", "increase", "activate", "select_or_open"}


def rahamin_secondary_panel_url():
    """Only the explicitly enabled, private Baiamonte TV on the second output."""
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or config.get("secondary_display_enabled") is not True:
            return ""
        url = config.get("secondary_display_url")
        if not isinstance(url, str):
            return ""
        value = url.rstrip("/")
        if value in (BAIAMONTE_TV_ORIGIN, BAIAMONTE_TV_ORIGIN + "/tv"):
            return value
    except (OSError, ValueError, TypeError):
        pass
    return ""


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
    elif KIOSK_VARIANT in ("rahamin", "auto"):
        expected_url = rahamin_secondary_panel_url()
        ports = (DEBUG_PORT + 1,)
    else:
        return False
    if not expected_url or action not in PANEL_ACTIONS:
        return False
    expected_urls = {expected_url}
    if KIOSK_VARIANT == "baiamonte":
        lan_url = baiamonte_managed_lan_url(expected_url)
        if lan_url:
            expected_urls.add(lan_url.rstrip("/"))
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
                    page["url"].rstrip("/") not in expected_urls):
                continue
            socket_url = page.get("webSocketDebuggerUrl")
            if not isinstance(socket_url, str):
                continue
            try:
                socket_target = urlparse(socket_url)
                if (socket_target.scheme == "ws" and socket_target.hostname == "127.0.0.1" and
                        socket_target.port == port and
                        socket_target.path == "/devtools/page/" + page.get("id", "")):
                    targets.append((socket_url, page["url"].rstrip("/")))
            except ValueError:
                continue
    if len(targets) != 1:
        return False
    # Check the document again inside Chromium to avoid acting after navigation.
    socket_url, target_url = targets[0]
    parsed_expected = urlparse(target_url)
    expected_origin = f"{parsed_expected.scheme}://{parsed_expected.netloc}"
    expected_path = parsed_expected.path.rstrip("/")
    expression = (
        "(() => { if (location.origin !== " + json.dumps(expected_origin) +
        " || location.pathname.replace(/\\/$/, '') !== " + json.dumps(expected_path) +
        " || document.visibilityState !== 'visible' "
        "|| document.title !== 'Tenuta Baiamonte Live') return false; "
        "const panel = document.getElementById('tvControlPanel'); "
        "if (!panel) return false; const action = " + json.dumps(action) + "; "
        "if ((action === 'select_or_open' || action === 'toggle') && panel.hidden && "
        "Date.now()-Number(panel.dataset.kioskClosedAt||0)<1100)return true; "
        "if (action === 'close' || (action === 'toggle' && !panel.hidden)) { "
        "if (panel.hidden) return false; const close=document.getElementById('controlClose'); "
        "if (!close || close.disabled) return false; "
        "panel.dataset.kioskClosedAt=String(Date.now()); close.click(); return true; } "
        "if ((action === 'toggle' || action === 'select_or_open') && panel.hidden) { "
        "const button=document.getElementById('controlToggle'); "
        "if (!button || button.disabled || button.hidden) return false; button.click(); "
        "if (!panel.hidden) {panel.dataset.remoteOpenedAt=String(Date.now()); "
        "const first=document.getElementById('tvPageSelect');if(first)first.focus();} return true; } "
        "if (action === 'select_or_open' && !panel.hidden && "
        "Date.now()-Number(panel.dataset.remoteOpenedAt||0)<1500) return true; "
        "if (panel.hidden) return false; "
        "const controls=[...panel.querySelectorAll('select,input,button')].filter(node => "
        "!node.disabled && !node.hidden && node.getClientRects().length); if (!controls.length) return false; "
        "let index=controls.indexOf(document.activeElement); if (index < 0) index=0; "
        "if (action === 'previous_control' || action === 'next_control') { "
        "const delta=action === 'previous_control'?-1:1,now=Date.now(); "
        "if(panel.dataset.kioskMoveDirection===String(delta) && now-Number(panel.dataset.kioskMoveAt||0)<420)return true; "
        "panel.dataset.kioskMoveDirection=String(delta);panel.dataset.kioskMoveAt=String(now); "
        "index=Math.max(0,Math.min(controls.length-1,index+delta)); "
        "controls[index].focus({preventScroll:true}); return true; } const active=controls[index]; "
        "if (action === 'activate' || action === 'select_or_open') { if(active.tagName==='SELECT')active.dispatchEvent(new Event('change',{bubbles:true}));else {if(active.id==='controlClose')panel.dataset.kioskClosedAt=String(Date.now());active.click();} return true; } "
        "const delta=action === 'increase'?1:-1; if (active.tagName === 'SELECT') { "
        "active.selectedIndex=(active.selectedIndex+delta+active.options.length)%active.options.length; "
        "return true; } "
        "if (active.matches('input[type=range]')) { if (delta>0) active.stepUp(); else active.stepDown(); "
        "active.dispatchEvent(new Event('input',{bubbles:true})); "
        "active.dispatchEvent(new Event('change',{bubbles:true})); return true; } "
        "index=(index+delta+controls.length)%controls.length; controls[index].focus(); return true; })()"
    )
    try:
        result = websocket_command(socket_url, "Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
        }, timeout=0.5)
        return result.get("result", {}).get("value") is True
    except (OSError, ValueError, RuntimeError, KeyError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if len(sys.argv) == 2 and mom_panel_action(sys.argv[1]) else 1)
