#!/usr/bin/env python3
"""Run the hardware-appropriate full-screen browser from kiosk.json."""

import json
import hashlib
import ipaddress
import os
import base64
from http.client import HTTPConnection, HTTPException
import signal
import socket
import struct
import subprocess
import time
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "app"))
import sites
STATE_DIR = Path(os.environ.get("KIOSK_STATE_DIR", Path.home() / ".config" / "tv-kiosk"))
CONFIG_PATH = Path(os.environ.get("KIOSK_CONFIG", STATE_DIR / "kiosk.json"))
PAIRING = Path("/run/tv-kiosk-reporting/pair.html")
DEFAULT_CONFIG = ROOT / "config" / "kiosk.json"
DEBUG_PORT = int(os.environ.get("KIOSK_DEBUG_PORT", "9222"))
CHROMIUM = os.environ.get("KIOSK_CHROMIUM", "chromium")
COG = os.environ.get("KIOSK_COG", "cog")
HARDWARE_PROFILE = os.environ.get("KIOSK_HARDWARE_PROFILE", "multi").strip().lower()
KIOSK_VARIANT = os.environ.get("KIOSK_VARIANT", "auto").strip().lower()
CLOUDCONNEXA_STATUS = Path(os.environ.get("KIOSK_CLOUDCONNEXA_STATUS", "/run/tv-kiosk/cloudconnexa-status.json"))
BAIAMONTE_LOCAL_HOST = os.environ.get("KIOSK_BAIAMONTE_HOST", "192.168.0.10")
BAIAMONTE_LOCAL_PORT = int(os.environ.get("KIOSK_BAIAMONTE_PORT", "8123"))
BAIAMONTE_VPN_URL = os.environ.get("KIOSK_BAIAMONTE_VPN_URL", "http://ha.dashboard.baiamonte:8123")
BAIAMONTE_TV_HOST = "192.168.0.10"
BAIAMONTE_TV_PORT = 8101
BAIAMONTE_EDGE_NETLOC = "127.0.0.1:18101"
BAIAMONTE_ROUTE_PROBE_SECONDS = 15
running = True
requested_step = 0
BOOT_MIN_SECONDS = 4
PAGE_RETRY_SECONDS = 15
PAGE_HEALTH_SECONDS = 30
OFFLINE_RELOAD_SECONDS = 60
DRM_CONNECTORS = Path("/sys/class/drm")
MOM_OUTPUTS = ("HDMI-A-1", "HDMI-A-2")
MOM_HOTPLUG_PROBE_SECONDS = 5
MOM_DUAL_RETRY_SECONDS = 60
TRANSIENT_ERROR_CHECK_SECONDS = 10
TRANSIENT_ERROR_RELOAD_SECONDS = 15
TRANSIENT_ERROR_RESTART_COUNT = 4


def stop(_signum, _frame):
    global running
    running = False


def request_page(step):
    def handler(_signum, _frame):
        global requested_step
        requested_step = step
    return handler


def load_config():
    source = CONFIG_PATH if CONFIG_PATH.exists() else DEFAULT_CONFIG
    with source.open(encoding="utf-8") as handle:
        config = json.load(handle)
    if not config.get("setup_complete", True):
        port = int(config.get("listen_port", 8999))
        return {"rotation_seconds": 3600, "zoom_percent": int(config.get("zoom_percent", 100)), "audio_enabled": bool(config.get("audio_enabled", True)), "audio_volume": int(config.get("audio_volume", 60)), "pages": [{"name": "Configure Pi TV Kiosk", "url": f"http://127.0.0.1:{port}/setup"}]}
    pages = [page for page in config.get("pages", []) if page.get("enabled", True) and page.get("url")]
    if PAIRING.is_file():
        # Temporary display override, never write QR content into kiosk.json.
        pages = [dict(name="Register Pi TV Kiosk",url=PAIRING.as_uri())]
        config.update(secondary_display_url=PAIRING.as_uri(), zoom_percent=100, secondary_zoom_percent=100)
    if HARDWARE_PROFILE == "zero":
        pages = pages[:1]
    if not 1 <= len(pages) <= 5:
        raise ValueError("Pi TV Kiosk requires one to five enabled pages")
    return {
        "title": str(config.get("title", "Pi TV Kiosk")),
        "combined": tuple(not PAIRING.is_file() and o.get("primary")==sites.COMBINED
                          for o in config.get("outputs", [])),
        "rotation_seconds": max(5, int(config.get("rotation_seconds", 45))),
        "zoom_percent": int(config.get("zoom_percent", 100)),
        "audio_enabled": bool(config.get("audio_enabled", True)),
        "audio_volume": int(config.get("audio_volume", 60)),
        "secondary_display_enabled": bool(config.get("secondary_display_enabled", False)),
        "secondary_display_url": str(config.get("secondary_display_url", "http://192.168.0.10:8123")),
        "secondary_zoom_percent": int(config.get("secondary_zoom_percent", 100)),
        "motion": config.get("motion", "auto"),
        "resolutions": tuple(config.get(k) for k in ("resolution1", "resolution2")),
        "pages": [{"name": str(page["name"]), "url": str(page["url"])} for page in pages],
    }


def kiosk_badge_id(identity_paths=None):
    """Derive a display-only identifier without exposing a board serial."""
    if identity_paths is None:
        identity_paths = (
            Path("/sys/firmware/devicetree/base/serial-number"),
            Path("/etc/machine-id"),
        )
    for path in identity_paths:
        try:
            identity = path.read_bytes().strip(b"\x00\r\n ")
        except OSError:
            continue
        if identity and set(identity) != {ord("0")}:
            return hashlib.sha256(b"tv-kiosk-display-id-v1\x00" + identity).hexdigest()[:8].upper()
    return None


def dashboard_origin(url):
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            return None
        if parsed.path.startswith(("/admin", "/setup", "/login", "/auth")):
            return None
        host = parsed.hostname
        if host not in ("localhost", "ha.dashboard.baiamonte"):
            addr = ipaddress.IPv4Address(host)
            if not any(addr in ipaddress.IPv4Network(net) for net in (
                "127.0.0.0/8", "192.168.86.0/24", "192.168.0.0/24", "192.168.87.0/24",
            )):
                return None
        return f"{parsed.scheme}://{host}" + (
            f":{parsed.port}" if parsed.port and parsed.port != (80 if parsed.scheme == "http" else 443) else ""
        )
    except (ValueError, TypeError):
        return None


def kiosk_badge_ipv4():
    # UDP connect selects an interface without sending a packet.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("192.0.2.1", 9))
            address = ipaddress.IPv4Address(route.getsockname()[0])
        if any(address in ipaddress.IPv4Network(net) for net in (
            "192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12",
        )):
            return str(address)
    except (OSError, ValueError):
        pass
    return None


def badge_expression(origin, text):
    return r"""(function(){
      if (location.origin !== %s || !document.body ||
          /^\/(?:admin|setup|login|auth)(?:\/|$)/.test(location.pathname)) return false;
      const parent = document.body;
      let badge = document.getElementById('rahamin-kiosk-id');
      if (!badge) {
        badge = document.createElement('span'); badge.id = 'rahamin-kiosk-id';
        badge.setAttribute('aria-label', 'Kiosk identifier');
        Object.assign(badge.style, {
          color:'#f5dfaa', background:'#101c24ed', padding:'3px 7px',
          border:'1px solid #b79d67', borderRadius:'5px', font:'600 clamp(11px, 0.85vw, 20px) system-ui, sans-serif',
          letterSpacing:'0.02em', whiteSpace:'nowrap', pointerEvents:'none',
          userSelect:'none', lineHeight:'1.1', zIndex:'2147483647'
        });
      }
      if (badge.parentElement !== parent) parent.appendChild(badge);
      badge.style.position = 'fixed';
      badge.style.right = '12px';
      badge.style.bottom = 'auto'; badge.style.left = 'auto'; badge.style.marginInlineStart = '0';
      const toggle = document.getElementById('controlToggle');
      const controls = toggle && document.getElementById('tvPageSetBadge') ?
          toggle.closest('.controls') : null;
      if (controls) {
        controls.style.gap = '5px';
        controls.setAttribute('role', 'group');
        controls.setAttribute('aria-label', 'Dashboard playback and settings');
        controls.querySelectorAll('button').forEach(function(button) {
          const size = 'clamp(32px, 1.25vw, 48px)';
          button.style.setProperty('width', size, 'important');
          button.style.setProperty('height', size, 'important');
          button.style.setProperty('min-width', size, 'important');
          button.style.setProperty('min-height', size, 'important');
          button.style.setProperty('padding', '0', 'important');
          button.style.setProperty('font-size', 'clamp(15px, .7vw, 24px)', 'important');
        });
      }
      const panel = document.getElementById('tvControlPanel');
      if (controls && panel && panel.dataset.kioskFocusStyle !== '2') {
        panel.dataset.kioskFocusStyle = '2';
        let marked = null, saved = [];
        const selected = document.createElement('div');
        selected.id='kiosk-panel-selection';
        Object.assign(selected.style,{color:'#ffdd75',font:'700 clamp(13px,1vw,23px) system-ui',
            margin:'4px 0 9px',lineHeight:'1.2',pointerEvents:'none'});
        panel.insertBefore(selected,panel.firstChild);
        const names={controlClose:'Close',tvPageSelect:'Page',tvBrightness:'Map brightness',
            tvCycle:'Cycle time',refreshNow:'Refresh now',controlReset:'Use configured defaults'};
        const fields = ['outline', 'outline-offset', 'box-shadow'];
        function markFocus() {
          const focused = document.activeElement;
          const next = !panel.hidden && panel.contains(focused) ? focused : null;
          selected.textContent = next ? 'Selected: ' + (names[next.id] || 'Control') : '';
          selected.hidden = !next;
          if (next !== marked && marked) fields.forEach(function(name, i) {
            if (saved[i][0]) marked.style.setProperty(name, saved[i][0], saved[i][1]);
            else marked.style.removeProperty(name);
          });
          if (next !== marked) {
            marked = next;
            saved = marked ? fields.map(function(name) {
              return [marked.style.getPropertyValue(name), marked.style.getPropertyPriority(name)];
            }) : [];
          }
          if (!marked) return;
          marked.style.setProperty('outline', '3px solid #ffdd75', 'important');
          marked.style.setProperty('outline-offset', '2px', 'important');
          marked.style.setProperty('box-shadow', '0 0 0 4px #1b1c23', 'important');
        }
        panel.addEventListener('focusin', markFocus);
        panel.addEventListener('focusout', function() {requestAnimationFrame(markFocus);});
        new MutationObserver(markFocus).observe(panel, {attributes:true, attributeFilter:['hidden']});
        markFocus();
        setInterval(markFocus, 180);
      }
      if (controls && panel && !panel.dataset.kioskArrowCapture) {
        panel.dataset.kioskArrowCapture = '1';
        const move = function(event) {
          if (panel.hidden) return;
          const byCode = {37:'left',38:'up',39:'right',40:'down',13:'enter'};
          const dir = byCode[event.keyCode || event.which] ||
              String(event.key || event.code || '').toLowerCase().replace(/^arrow/,'');
          const options = Array.from(panel.querySelectorAll('select,input,button')).filter(
              function(e){return !e.disabled && !e.hidden && e.getClientRects().length;});
          if (!options.length) return;
          let index = options.indexOf(document.activeElement);
          const current = index < 0 ? options[0] : options[index];
          if (!['left','right','up','down'].includes(dir) &&
              !(dir==='enter' && current.tagName==='SELECT')) return;
          if (event.cancelable) event.preventDefault();
          event.stopImmediatePropagation();
          if (event.type !== 'keydown') return;
          if (dir==='up' || dir==='down') {
            if(event.repeat)return;
            const delta=dir==='down'?1:-1, now=Date.now();
            if(panel.dataset.kioskMoveDirection===String(delta) && now-Number(panel.dataset.kioskMoveAt||0)<420)return;
            panel.dataset.kioskMoveDirection=String(delta);panel.dataset.kioskMoveAt=String(now);
            if(index<0)index=dir==='down'?-1:0;
            options[Math.max(0,Math.min(options.length-1,index+delta))].focus({preventScroll:true});
            return;
          }
          if (dir==='enter') {
            current.dispatchEvent(new Event('change',{bubbles:true}));
          } else {
            const delta=dir==='right'?1:-1;
            if(current.tagName==='SELECT' && current.options.length){
              current.selectedIndex=(current.selectedIndex+delta+current.options.length)%%current.options.length;
            } else if(current.matches('input[type=range]')){
              if(delta>0)current.stepUp();else current.stepDown();
              current.dispatchEvent(new Event('input',{bubbles:true}));
              current.dispatchEvent(new Event('change',{bubbles:true}));
            }
          }
        };
        window.addEventListener('keydown',move,true);
        window.addEventListener('keyup',move,true);
      }
      if (controls && panel && !panel.dataset.kioskCloseGuard) {
        panel.dataset.kioskCloseGuard = '1';
        const close = document.getElementById('controlClose');
        if (close) close.addEventListener('click', function(){
          panel.dataset.kioskClosedAt = String(Date.now());
        }, true);
        const guard = function(e){
          const code = e.keyCode || e.which;
          if (!panel.hidden || (code !== 13 && String(e.key).toLowerCase() !== 'enter')) return;
          if (!e.repeat && Date.now()-Number(panel.dataset.kioskClosedAt||0)>=1100) return;
          if (e.cancelable) e.preventDefault();
          e.stopImmediatePropagation();
        };
        window.addEventListener('keydown',guard,true);
        window.addEventListener('keyup',guard,true);
      }
      const rect = controls && controls.getBoundingClientRect();
      const edge = rect && rect.width > 0 ? rect.bottom : 0;
      badge.style.top = (edge > 0 && edge < window.innerHeight / 3 ? Math.ceil(edge) + 8 : 12) + 'px';
      const label = %s;
      if (badge.textContent !== label) badge.textContent = label;
      return badge.textContent;
    })()""" % (json.dumps(origin), json.dumps(text))


# Older labwc builds lack idle hiding. Reuse the existing per-display CDP
# checks so a new document gets its own listener, without polling the mouse,
# moving it between screens, or sending shortcuts to the active window.
CURSOR_GUARD = """(() => {
    try {
        const key = Symbol.for('pi-tv-idle-pointer');
        if (document[key]) {
            if (!document.adoptedStyleSheets.includes(document[key]))
                document.adoptedStyleSheets.push(document[key]);
            return;
        }
        const style = new CSSStyleSheet();
        style.replaceSync('html, html * { cursor: none !important; }');
        document.adoptedStyleSheets.push(style);
        document[key] = style;
        let timer;
        function active() {
            style.disabled = true;
            clearTimeout(timer);
            timer = setTimeout(() => { style.disabled = false; }, 3000);
        }
        for (const event of ['pointermove', 'pointerdown', 'wheel'])
            window.addEventListener(event, active, {capture: true, passive: true});
    } catch (_) { /* Never block status checks on restricted pages. */ }
})();\n"""


DASHBOARD_ORIGINS = {dashboard_origin(url) for site in ("miami", "baiamonte") for url in sites.routes(site)}
try:
    OUTAGE_WATCH = (ROOT / "app" / "estate-outage.js").read_text(encoding="utf-8")
    OUTAGE_WATCH = "window.__pitvOrigins=" + json.dumps({
        name: [dashboard_origin(url) for url in sites.routes(name)] for name in sites.PAIR
    }) + ";" + OUTAGE_WATCH
except OSError:
    OUTAGE_WATCH = ""
try:
    FRAME_AIRCRAFT = (ROOT / "app" / "frame-aircraft.js").read_text(encoding="utf-8")
    FRAME_AIRCRAFT = "window.__pitvAircraftURL=" + json.dumps(sites.LOCAL["adsb"]) + ";" + FRAME_AIRCRAFT
except OSError:
    FRAME_AIRCRAFT = ""


STEADY_DISPLAY_ID = os.environ.get("PITV_STEADY_DISPLAY_ID", "").strip().upper()


def dashboard_watch(device_id):
    # The Frame runs two 4K outputs on one Pi. Scope this exception to its
    # stable display ID, not a mutable room name or the fleet motion setting.
    return ("window.__pitvSteady=true;" if STEADY_DISPLAY_ID and device_id == STEADY_DISPLAY_ID else "") + OUTAGE_WATCH


def show_kiosk_badge(config, url, device_id, port=DEBUG_PORT, local_ip=None):
    origin = dashboard_origin(url)
    if not origin or not device_id:
        return False
    title = str(config.get("title") or "").strip()
    label = f"{title[:40]} · {device_id}" if title and title not in ("Rahamin Kiosk","Pi TV Kiosk") else f"Kiosk {device_id}"
    if local_ip:
        label += f" · {local_ip}"
    try:
        items = devtools("/json/list", timeout=1, port=port)
        targets = [item for item in items if item.get("type") == "page"]
        if len(targets) != 1 or dashboard_origin(targets[0].get("url", "")) != origin:
            return False
        if device_id == STEADY_DISPLAY_ID and origin in DASHBOARD_ORIGINS and FRAME_AIRCRAFT:
            for frame in items:
                if frame.get("type") == "iframe" and frame.get("url", "").split("?")[0] == sites.LOCAL["adsb"]:
                    try:
                        websocket_command(frame["webSocketDebuggerUrl"], "Runtime.evaluate",
                                          {"expression": FRAME_AIRCRAFT}, timeout=0.4)
                    except (OSError, ValueError, RuntimeError, KeyError):
                        pass  # A rotating map may have just closed.
        watch = dashboard_watch(device_id) if origin in DASHBOARD_ORIGINS else ""
        result = websocket_command(targets[0]["webSocketDebuggerUrl"], "Runtime.evaluate",
                                   {"expression": CURSOR_GUARD + watch + "\n" + badge_expression(origin, label), "returnByValue": True}, timeout=1)
        return result.get("result", {}).get("value") == label
    except (OSError, URLError, ValueError, RuntimeError, KeyError, TypeError):
        return False


def cloudconnexa_connected():
    try:
        status = json.loads(CLOUDCONNEXA_STATUS.read_text(encoding="utf-8"))
        return status.get("state") == "VPN connected"
    except (OSError, ValueError):
        return False


def baiamonte_lan_tv_reachable():
    """Identify the private TV app without a forward proxy or redirect."""
    connection = HTTPConnection(BAIAMONTE_TV_HOST, BAIAMONTE_TV_PORT, timeout=2)
    try:
        connection.request("GET", "/tv", headers={"Accept": "text/html"})
        response = connection.getresponse()
        if response.status != 200 or not (response.getheader("Content-Type") or "").lower().startswith("text/html"):
            return False
        head = response.read(2048)
        return b'name="baiamonte-version"' in head and b'content="Baiamonte Live"' in head
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


class BaiamonteLanRoute:
    """Recheck the private route periodically, not on every browser tick."""

    def __init__(self):
        self.next_probe = float("-inf")
        self.reachable = False

    def available(self):
        now = time.monotonic()
        if now >= self.next_probe:
            self.reachable = baiamonte_lan_tv_reachable()
            self.next_probe = now + BAIAMONTE_ROUTE_PROBE_SECONDS
        return self.reachable


baiamonte_lan_route = BaiamonteLanRoute()


def baiamonte_managed_lan_url(url):
    """Map only the installer-managed edge TV entry point to its private twin."""
    try:
        parsed = urlparse(str(url))
    except ValueError:
        return None
    if (
        parsed.scheme != "http" or parsed.netloc != BAIAMONTE_EDGE_NETLOC
        or parsed.path not in ("", "/", "/tv") or parsed.params
    ):
        return None
    lan = f"{BAIAMONTE_TV_HOST}:{BAIAMONTE_TV_PORT}"
    return parsed._replace(netloc=lan, path=parsed.path or "/").geturl()


def tv_available(url, site, timeout=2):
    parsed = urlparse(url)
    conn = HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
    try:
        path = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
        conn.request("GET", path, headers={"Accept": "text/html"})
        with conn.getresponse() as response:
            if response.status != 200:
                return False
            head = response.read(4096)
            if site in sites.EXTRA:
                return ("<title>" + sites.EXTRA[site][2] + "</title>").encode() in head
            if site == "miami":
                return b"<title>Miami Shores Live</title>" in head
            return b'name="baiamonte-version"' in head and b'content="Baiamonte Live"' in head
    except (OSError, HTTPException):
        return False
    finally:
        conn.close()


route_cache = {}


def preferred_route(site):
    local = sites.LOCAL[site]
    now = time.monotonic()
    expires, previous = route_cache.get(site, (float("-inf"), local))
    if now < expires:
        return previous
    local_ok = baiamonte_lan_route.available() if site == "baiamonte" else tv_available(local, site)
    chosen = local if local_ok else previous
    if not local_ok:
        for backup in sites.routes(site)[1:]:
            if tv_available(backup, site):
                chosen = backup
                break
    route_cache[site] = (now + BAIAMONTE_ROUTE_PROBE_SECONDS, chosen)
    return chosen


def resolved_dashboard_url(url):
    """Resolve the managed Baiamonte edge page and the legacy VPN origin."""
    for site, local in sites.LOCAL.items():
        if url.rstrip("/") == local.rstrip("/"):
            return preferred_route(site)
    if KIOSK_VARIANT != "baiamonte":
        return url
    try:
        parsed = urlparse(str(url))
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return url
    # With an edge configuration, the installer persists this loopback URL.
    # Keep it as the authenticated outage fallback. Only use the separate LAN
    # origin for the known kiosk page on a Baiamonte image. Do not send any
    # cloud token or forward Presence through the public edge.
    lan_url = baiamonte_managed_lan_url(url)
    if lan_url:
        return lan_url if baiamonte_lan_route.available() else url
    if parsed.hostname == BAIAMONTE_LOCAL_HOST and port == BAIAMONTE_LOCAL_PORT and cloudconnexa_connected():
        return BAIAMONTE_VPN_URL
    return url


TILE_SAMPLE = """(() => {
 const el = id => document.getElementById(id);
 const selector = el('page-select');
 const tiles = [...document.querySelectorAll('.screen[data-screen]')].filter(n=>!n.hidden);
 const vineyard = tiles.length > 0;
 if (!vineyard && !selector?.options.length) return null;
 const ids = vineyard ? tiles.map(n=>n.dataset.screen) : Array.from(selector.options,n=>n.value);
 const index = vineyard ? tiles.findIndex(n=>n.classList.contains('active')) : selector.selectedIndex;
 return [performance.timeOrigin,ids,index,
   el('pause')?.getAttribute('aria-label')?.startsWith('Resume') ||
   el('tvControlPanel')?.hidden===false,
   Number(el(vineyard?'tvCycle':'seconds')?.value)|| (vineyard?25:35)];
})()"""


class TileHealth:
    """Observe the dashboard itself, never advance it or count a reload as motion."""
    def __init__(self):
        self.key = None
        self.lean = "raspberry pi 3" in hardware_model().lower()

    def observe(self, site, sample, now):
        stamp, ids, index, paused, seconds = sample
        if not 0 <= index < len(ids) <= 200:
            self.key = None
            return None
        key = (site, stamp, tuple(ids), bool(paused))
        if key != self.key or now - self.sampled > 30:
            self.key, self.changed, self.moved = key, now, False
        elif index != self.index:
            self.changed, self.moved = now, True
        self.index, self.sampled = index, now
        age = int(now - self.changed)
        state = ("paused" if paused else "single" if len(ids)==1 else
                 "unchanged" if age > max(90, 3*seconds) else
                 "moving" if self.moved else "checking")
        return dict(site=site, tile=index+1, total=len(ids), state=state, seconds=age)

    def read(self, port):
        tab = next(t for t in devtools("/json/list", port=port, timeout=1) if t.get("type")=="page")
        site = next(s for s in sites.PAIR if any(dashboard_origin(tab["url"]) == dashboard_origin(url)
                    for url in sites.routes(s)) and dashboard_origin(tab["url"]))
        ws = tab["webSocketDebuggerUrl"]
        if urlparse(ws).port != port:
            return None
        expression = TILE_SAMPLE
        if self.lean and site == "baiamonte":
            expression = """(() => {
                if (!document.getElementById('pi-tv-lean') && document.head) {
                    const style = document.createElement('style');
                    style.id = 'pi-tv-lean';
                    style.textContent = '.screen.active,.screen.active .card,.screen.active .metric,.tv-kiosk-identity-integrated,.tv-kiosk-identity-integrated *{animation:none!important;opacity:1!important}.metric::after{animation:none!important}';
                    document.head.append(style);
                }
            })();""" + TILE_SAMPLE
        result = websocket_command(ws, "Runtime.evaluate",
            {"expression": expression, "returnByValue": True}, timeout=1)
        return self.observe(site, result["result"]["value"], time.monotonic())


def publish_tiles(monitors):
    rows = {}
    for number, (monitor, port) in monitors.items():
        try:
            rows[number] = monitor.read(port)
        except Exception:
            # A missing tab must not interrupt either browser or the remote.
            monitor.key = None
    try:
        dest = Path(f"/run/user/{os.getuid()}/pi-tv-tiles.json")
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows))
        tmp.replace(dest)
    except OSError:
        pass


def rotation_available(url, site):
    """A cached HTML shell can still return 200 while the site is offline."""
    if url not in sites.routes(site) or not tv_available(url, site):
        return False
    parsed = urlparse(url)
    conn = HTTPConnection(parsed.hostname, parsed.port, timeout=4)
    try:
        endpoint = "/api/playlist" if site == "miami" else "/api/display-data"
        conn.request("GET", endpoint, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
        with conn.getresponse() as response:
            if response.status != 200:
                return False
            data = json.loads(response.read(8 * 1024 * 1024))
            if not isinstance(data, dict):
                return False
            if site == "miami":
                return isinstance(data.get("pages"), list) and bool(data["pages"])
            return isinstance(data.get("display"), dict) and bool(data["display"])
    except (HTTPException, OSError, ValueError, RecursionError):
        return False
    finally:
        conn.close()


class CombinedRotation:
    """One dashboard per HDMI at a time. Observe its own enabled tile list."""
    def __init__(self):
        self.site = sites.PAIR[0]
        self.document = None
        self.next_check = 0
        self.probe_at = 0
        self.url = None

    def complete(self, sample, now):
        stamp, ids, index, paused, seconds = sample
        if not ids or not 0 <= index < len(ids):
            return False
        identity = (stamp, tuple(ids))
        if identity != self.document:
            self.document = identity
            self.seen = set()
            self.last = None
            self.started = now
        if paused:
            self.started = now
            return False
        done = (len(ids)==1 and now-self.started >= max(10, seconds)) or (
            len(ids)>1 and index==0 and self.last==len(ids)-1 and len(self.seen)==len(ids))
        self.seen.add(index)
        self.last = index
        if done:
            self.started = now
            self.seen = {index}
        return done

    def tick(self, port, now):
        if now < self.next_check:
            return self.url
        self.next_check = now + 1
        other = sites.PAIR[1] if self.site == sites.PAIR[0] else sites.PAIR[0]
        if not self.url or now >= self.probe_at:
            self.probe_at = now + 60
            for site in (self.site, other):
                url = preferred_route(site)
                if rotation_available(url, site):
                    if url != self.url:
                        self.site, self.url, self.document = site, url, None
                        return url
                    break
            else:
                self.probe_at = self.next_check = now + PAGE_RETRY_SECONDS
                return self.url
        try:
            target = next((t for t in devtools("/json/list",port=port) if
                           t.get("type")=="page" and dashboard_origin(t.get("url"))==dashboard_origin(self.url)), None)
            if target:
                result = websocket_command(target["webSocketDebuggerUrl"],"Runtime.evaluate",
                    {"expression":TILE_SAMPLE,"returnByValue":True},timeout=1)
                sample = result.get("result",{}).get("value")
                if sample and self.complete(sample,now):
                    url = preferred_route(other)
                    if rotation_available(url,other):
                        self.site,self.url,self.document = other,url,None
                        self.probe_at = now + 60
        except (OSError, RuntimeError, KeyError, ValueError, TypeError):
            pass
        return self.url


def resolved_config(config):
    result = {**config}
    flags = config.get("combined", ())
    result["pages"] = [{**page, "url": page["url"] if flags and flags[0] else resolved_dashboard_url(page["url"])} for page in config["pages"]]
    if config.get("secondary_display_enabled") and not (len(flags)>1 and flags[1]):
        result["secondary_display_url"] = resolved_dashboard_url(config.get("secondary_display_url", ""))
    return result


def devtools(path, method="GET", timeout=3, port=DEBUG_PORT):
    request = Request(f"http://127.0.0.1:{port}{path}", method=method)
    with urlopen(request, timeout=timeout) as response:
        payload = response.read()
    if not payload:
        return None
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return payload.decode("utf-8", errors="replace")


def websocket_command(websocket_url, method, params=None, timeout=3):
    """Send one Chrome DevTools Protocol command to a local WebSocket."""
    parsed = urlparse(websocket_url)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("Refusing a non-local Chromium control socket")
    connection = socket.create_connection((parsed.hostname, parsed.port or DEBUG_PORT), timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {parsed.path} HTTP/1.1\r\nHost: {parsed.hostname}:{parsed.port or DEBUG_PORT}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        connection.sendall(request.encode("ascii"))
        headers = b""
        while b"\r\n\r\n" not in headers:
            headers += connection.recv(4096)
        response_headers, pending = headers.split(b"\r\n\r\n", 1)
        if b" 101 " not in response_headers.split(b"\r\n", 1)[0]:
            raise RuntimeError("Chromium rejected its local control socket")

        buffered = bytearray(pending)

        def receive(count):
            while len(buffered) < count:
                chunk = connection.recv(max(4096, count - len(buffered)))
                if not chunk:
                    raise RuntimeError("Chromium control socket closed")
                buffered.extend(chunk)
            result = bytes(buffered[:count])
            del buffered[:count]
            return result

        payload = json.dumps({"id": 1, "method": method, "params": params or {}}).encode("utf-8")
        mask = os.urandom(4)
        frame = bytearray([0x81])
        if len(payload) < 126:
            frame.append(0x80 | len(payload))
        elif len(payload) < 65536:
            frame.append(0x80 | 126)
            frame.extend(struct.pack("!H", len(payload)))
        else:
            frame.append(0x80 | 127)
            frame.extend(struct.pack("!Q", len(payload)))
        frame.extend(mask)
        frame.extend(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        connection.sendall(frame)

        while True:
            header = receive(2)
            length = header[1] & 0x7f
            if length == 126:
                length = struct.unpack("!H", receive(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", receive(8))[0]
            response = receive(length)
            decoded = json.loads(response)
            if decoded.get("id") == 1:
                if "error" in decoded:
                    raise RuntimeError(decoded["error"].get("message", "Chromium command failed"))
                return decoded.get("result", {})
    finally:
        connection.close()


def devtools_command(method, params=None, timeout=3, port=DEBUG_PORT):
    """Send one browser-level Chrome DevTools Protocol command."""
    version = devtools("/json/version", timeout=timeout, port=port)
    return websocket_command(version["webSocketDebuggerUrl"], method, params, timeout)


def ensure_fullscreen(port=DEBUG_PORT):
    """Idempotently force the single-display browser over the entire HDMI canvas."""
    targets = [target for target in devtools("/json/list", port=port) if target.get("type") == "page"]
    if not targets:
        return False
    result = devtools_command("Browser.getWindowForTarget", {"targetId": targets[0]["id"]}, port=port)
    window_id = result["windowId"]
    if result.get("bounds", {}).get("windowState") != "fullscreen":
        devtools_command("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "fullscreen"}}, port=port)
    return True


def enforce_fullscreen(ports):
    """Best-effort fullscreen enforcement that never restarts healthy pages."""
    for port in ports:
        try:
            ensure_fullscreen(port)
        except (OSError, URLError, ValueError, RuntimeError) as exc:
            print(f"Chromium fullscreen acknowledgement delayed on port {port}: {exc}", flush=True)


def navigate_app_window(url, tab_id=None, port=DEBUG_PORT):
    """Navigate the existing app window without creating browser chrome."""
    targets = [target for target in devtools("/json/list", port=port) if target.get("type") == "page"]
    target = next((item for item in targets if item.get("id") == tab_id), targets[0] if targets else None)
    if target is None:
        return replace_tab(url, tab_id, port)
    try:
        # Busy dual-4K starts can acknowledge navigation slowly even after the
        # renderer has accepted it. A late local CDP reply must never become a
        # reason to tear down two healthy browser windows.
        websocket_command(target["webSocketDebuggerUrl"], "Page.navigate", {"url": url}, timeout=12)
    except (OSError, URLError, ValueError, RuntimeError) as exc:
        print(f"Chromium navigation acknowledgement delayed: {exc}", flush=True)
    try:
        activate(target["id"], port=port)
    except (OSError, URLError, ValueError):
        pass
    for extra in targets:
        if extra.get("id") != target["id"]:
            close(extra["id"], port=port)
    return target["id"]


def show_page(url, old_id=None, port=DEBUG_PORT, preserve_app_window=False):
    if preserve_app_window:
        return navigate_app_window(url, old_id, port)
    return replace_tab(url, old_id, port)


def wait_for_chromium(process, port=DEBUG_PORT):
    # Two independent 4K profiles can take longer on their first launch while
    # Chromium initializes caches. Avoid a destructive retry loop by allowing
    # each browser a full minute and starting the displays sequentially.
    for _attempt in range(240):
        if process.poll() is not None:
            raise RuntimeError("Chromium exited before its control port was ready")
        try:
            devtools("/json/version", port=port)
            return
        except (OSError, URLError, ValueError):
            time.sleep(0.25)
    raise RuntimeError("Chromium control port did not become ready")


def open_tab(url, port=DEBUG_PORT):
    return devtools(f"/json/new?{quote(url, safe='')}", method="PUT", port=port)


def activate(tab_id, port=DEBUG_PORT):
    devtools(f"/json/activate/{tab_id}", port=port)


def close(tab_id, port=DEBUG_PORT):
    try:
        devtools(f"/json/close/{tab_id}", port=port)
    except (OSError, URLError, ValueError):
        pass


def replace_tab(url, old_id=None, port=DEBUG_PORT):
    target = open_tab(url, port=port)
    new_id = target["id"]
    activate(new_id, port=port)
    if old_id and old_id != new_id:
        close(old_id, port=port)
    for target in devtools("/json/list", port=port):
        if target.get("type") == "page" and target.get("id") != new_id:
            close(target["id"], port=port)
    return new_id


def page_reachable(url, timeout=6):
    """Return true when a web server is reachable, including auth/error responses."""
    if not str(url).lower().startswith(("http://", "https://")):
        return True
    request = Request(str(url), method="HEAD", headers={"User-Agent": "Rahamin-Kiosk/1"})
    try:
        with urlopen(request, timeout=timeout):
            return True
    except HTTPError as error:
        # Authentication and method errors prove that the server is available;
        # gateway/server errors do not prove that the dashboard is usable.
        return error.code < 500
    except (OSError, URLError, ValueError):
        return False


def page_reports_offline(tab_id=None, port=DEBUG_PORT):
    """Detect the vineyard display's visible stale-connection banner."""
    try:
        targets = [target for target in devtools("/json/list", port=port) if target.get("type") == "page"]
        target = next((item for item in targets if item.get("id") == tab_id), targets[0] if targets else None)
        if target is None:
            return False
        result = websocket_command(
            target["webSocketDebuggerUrl"],
            "Runtime.evaluate",
            {
                "expression": "Boolean(document.getElementById('offline') && !document.getElementById('offline').hidden)",
                "returnByValue": True,
            },
        )
        return bool(result.get("result", {}).get("value"))
    except (OSError, URLError, ValueError, RuntimeError, KeyError):
        return False


def page_reports_transient_error(tab_id=None, port=DEBUG_PORT):
    """Detect visible Cloudflare, proxy, and Chromium network error pages."""
    try:
        targets = [target for target in devtools("/json/list", port=port) if target.get("type") == "page"]
        target = next((item for item in targets if item.get("id") == tab_id), targets[0] if targets else None)
        if target is None:
            return False
        result = websocket_command(
            target["webSocketDebuggerUrl"],
            "Runtime.evaluate",
            {
                "expression": CURSOR_GUARD + """(() => {
                    const title = (document.title || '').toLowerCase();
                    const body = ((document.body && document.body.innerText) || '').slice(0, 6000).toLowerCase();
                    const cloudflareError = Boolean(document.querySelector(
                        '#cf-error-details, .cf-error-details, #cf-wrapper .cf-error-code, [data-translate="error"]'
                    ));
                    return cloudflareError ||
                        title.includes('bad gateway') ||
                        title.includes('gateway time-out') ||
                        title.includes('service unavailable') ||
                        (body.includes('cloudflare') && (
                            body.includes('ray id') || body.includes('host error') || body.includes('error code')
                        )) ||
                        body.includes('this site can’t be reached') ||
                        body.includes("this site can't be reached") ||
                        body.includes('err_connection_') ||
                        body.includes('err_name_not_resolved') ||
                        body.includes('err_timed_out');
                })()""",
                "returnByValue": True,
            },
        )
        return bool(result.get("result", {}).get("value"))
    except (OSError, URLError, ValueError, RuntimeError, KeyError):
        return False


BOOT_URI = (ROOT / "session" / "boot.html").as_uri()


def boot_system():
    address = kiosk_badge_ipv4()
    data = {"model": hardware_model().split(" Rev ")[0] or "—",
            "network": "Local IP", "ip": address or "Not assigned",
            "temp": "—", "ram": "—", "build": "1.3.8"}
    try:
        routes = Path("/proc/net/route").read_text().splitlines()[1:]
        default = min((row.split() for row in routes if row.split()[1] == "00000000"),
                      key=lambda row: int(row[6]), default=None)
        if address and default:
            if default[0].startswith("wl"):
                data["network"] = "Wi-Fi IP"
            elif default[0].startswith(("eth", "en")):
                data["network"] = "Ethernet IP"
    except (OSError, ValueError, IndexError):
        pass
    try:
        temp = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text())
        data["temp"] = f"{temp / 1000:.1f} °C"
    except (OSError, ValueError):
        pass
    try:
        mem = re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())
        if mem:
            data["ram"] = f"{int(mem[1]) // 1024} MiB"
    except OSError:
        pass
    return data


def boot_status(port, stage, offline_url=None):
    """Only the bundled splash may receive device data. Never block navigation on it."""
    try:
        target = next((t for t in devtools("/json/list", port=port, timeout=.5)
                       if t.get("type") == "page" and t.get("url","").split("?")[0] == BOOT_URI), None)
        if not target:
            return
        data = dict(boot_system(), stage=stage, hostname=socket.gethostname())
        expression = ("location.href.split('?')[0] === " + json.dumps(BOOT_URI)
                      + " && window.updateBoot?.(" + json.dumps(data) + ")")
        site = dashboard_origin(offline_url) if offline_url else None
        if site in DASHBOARD_ORIGINS:
            expression += (";if(location.href.split('?')[0]===" + json.dumps(BOOT_URI)
                           + "){window.__pitvStandby=" + json.dumps(site)
                           + ";window.__pitvLastCheck=Date.now();" + dashboard_watch(kiosk_badge_id()) + "\n}")
        websocket_command(target["webSocketDebuggerUrl"], "Runtime.evaluate",
                          {"expression": expression}, timeout=.5)
    except (OSError, HTTPException, ValueError, KeyError, RuntimeError, TypeError):
        pass


def wait_for_page(url, process):
    """Keep the branded boot view up until a single-page kiosk is reachable."""
    while running and process.poll() is None:
        candidate = resolved_dashboard_url(url)
        if page_reachable(candidate):
            return candidate
        boot_status(DEBUG_PORT, f"Dashboard unavailable · Retrying in {PAGE_RETRY_SECONDS} seconds", candidate)
        print(f"Page unavailable; retrying in {PAGE_RETRY_SECONDS} seconds: {candidate}", flush=True)
        time.sleep(PAGE_RETRY_SECONDS)
        boot_status(DEBUG_PORT, "Checking the dashboard…")
        # Re-enter the controller so HDMI status and changed settings are
        # processed even when the previous dashboard keeps returning 502.
        if KIOSK_VARIANT == "mom":
            return ""
    return None


def configure_audio(config):
    helper = ROOT / "scripts" / "rahamin-kiosk-audio"
    subprocess.run(
        [str(helper), "on" if config["audio_enabled"] else "off", str(config["audio_volume"])],
        check=False,
        timeout=25,
    )


def hardware_model():
    override = os.environ.get("KIOSK_HARDWARE_MODEL", "").strip()
    if override:
        return override
    try:
        return Path("/proc/device-tree/model").read_bytes().rstrip(b"\0").decode()
    except OSError:
        return ""


def dual_hdmi_capable():
    model = hardware_model().lower()
    return "raspberry pi 4" in model or "raspberry pi 5" in model


def constrained_chromium(profile_name):
    """Use a lean Chromium process model on Zero and Baiamonte Pi 3 units."""
    if profile_name == "zero":
        return True
    model = hardware_model().lower()
    return KIOSK_VARIANT == "baiamonte" and "raspberry pi 3" in model


SIZES = {"720p":"1280x720", "1080p":"1920x1080", "1440p":"2560x1440", "2160p":"3840x2160"}


def display_outputs(config=None):
    """Return connected Wayland outputs with their current or preferred size."""
    try:
        result = subprocess.run(["wlr-randr"], capture_output=True, text=True, timeout=3, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    outputs = []
    block = []
    for line in result.stdout.splitlines():
        if line and not line[0].isspace():
            if block:
                outputs.append(block)
            block = [line]
        elif block:
            block.append(line)
    if block:
        outputs.append(block)
    parsed = []
    for lines in outputs:
        name = lines[0].split()[0]
        text = "\n".join(lines)
        modes = re.findall(r"(\d+x\d+) px, ([\d.]+) Hz([^\n]*)", text)
        prefs = (config or {}).get("resolutions")
        if prefs and name in MOM_OUTPUTS and prefs[MOM_OUTPUTS.index(name)]:
            size = SIZES.get(prefs[MOM_OUTPUTS.index(name)])
            supported = [m for m in modes if m[0] == size and float(m[1]) <= 60.01 and "interlaced" not in m[2]]
            choice = max(supported, key=lambda m: float(m[1]), default=None)
            preferred = next((m for m in modes if "preferred" in m[2]), None)
            if choice or preferred:
                width,height = map(int,(choice or preferred)[0].split("x"))
                args = ["--mode", f"{size}@{choice[1]}Hz"] if choice else ["--preferred"]
                parsed.append(dict(name=name,width=width,height=height,mode_args=args))
                continue
        match = re.search(r"(\d+)x(\d+) px, [^\n]+\((?:current|preferred)[^)]*\)", text)
        if match:
            parsed.append({"name": name, "width": int(match.group(1)), "height": int(match.group(2))})
    return parsed


def configure_dual_outputs(config):
    if KIOSK_VARIANT == "baiamonte" or not config.get("secondary_display_enabled") or not dual_hdmi_capable():
        if any(config.get("resolutions", ())):
            apply_single_mode(display_outputs(config))
        return []
    outputs = display_outputs(config)
    hdmi = sorted((item for item in outputs if item["name"].startswith("HDMI-A-")), key=lambda item: item["name"])
    if len(hdmi) < 2:
        apply_single_mode(hdmi)
        return []
    primary, secondary = hdmi[:2]
    command = [
        "wlr-randr",
        "--output", primary["name"], "--on", *primary.get("mode_args", ["--preferred"]), "--pos", "0,0",
        "--output", secondary["name"], "--on", *secondary.get("mode_args", ["--preferred"]), "--pos", f"{primary['width']},0",
    ]
    if not apply_layout(command):
        if any(config.get("resolutions", ())):
            return configure_dual_outputs(dict(config,resolutions=()))
        return []
    return [primary, secondary]


def apply_layout(command):
    try:
        return subprocess.run(command, capture_output=True, check=False, timeout=8).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def apply_single_mode(outputs):
    for item in outputs:
        if item.get("mode_args") and hdmi_links().get(item["name"]):
            command = ["wlr-randr","--output",item["name"]]
            if not apply_layout(command + item["mode_args"]):
                apply_layout(command + ["--preferred"])
            break


def hdmi_links():
    """True for a real EDID, false for an observed loss, absent if unreadable."""
    links = {}
    for connector in DRM_CONNECTORS.glob("card*-HDMI-A-*"):
        name = connector.name.split("-", 1)[1]
        if name not in MOM_OUTPUTS:
            continue
        try:
            status = (connector / "status").read_text().strip()
            if status == "disconnected":
                links[name] = False
            elif status == "connected":
                edid = (connector / "edid").read_bytes()
                links[name] = (len(edid) >= 128 and edid[:8] == bytes.fromhex("00ffffffffffff00")
                               and sum(edid[:128]) % 256 == 0)
        except OSError:
            continue
    return links


def link_label(name, links):
    if name not in links:
        return "Unknown"
    if links[name]:
        return "TV detected"
    for port in DRM_CONNECTORS.glob("card*-" + name):
        try:
            state = (port / "status").read_text().strip()
            if state == "disconnected":
                return "Disconnected"
            if state == "connected":
                return "Connected, invalid EDID" if (port / "edid").read_bytes() else "Connected, no EDID"
        except OSError:
            continue
    return "No HDMI handshake"


def current_hdmi_modes():
    """Return actual current modes, not merely preferred EDID modes."""
    try:
        result = subprocess.run(["wlr-randr"], capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    modes, output = {}, None
    for line in result.stdout.splitlines():
        if line and not line[0].isspace():
            candidate = line.split()[0]
            output = candidate if candidate in MOM_OUTPUTS else None
            if output:
                modes[output] = None
        if output and re.search(r"\([^)]+\bcurrent\b[^)]*\)|\(current\)", line):
            match = re.search(r"(\d+x\d+) px,\s*([\d.]+) Hz", line)
            if match:
                modes[output] = f"{match[1]} @ {float(match[2]):g} Hz"
    return modes


class HdmiPictureRecovery:
    """Recover only an assigned display after stable loss and return."""

    def __init__(self, assigned=None, outputs=()):
        self.assigned = dict(assigned or {})
        self.mode_args = {item["name"]:item.get("mode_args") for item in outputs}
        self.no_mode_since = {}
        self.allow_fullscreen = True
        self.observations = {}
        self.previous = {}
        self.lost = set()
        self.cooldown = {}
        self.next_sample = 0
        self.last_recovery = "No recovery since startup"
        self.last_written = None
        self.next_publish = 0

    def tick(self, now):
        if now < self.next_sample:
            return
        self.next_sample = now + 5
        links = hdmi_links()
        modes = current_hdmi_modes()
        if not self.assigned and len([n for n, present in links.items() if present]) == 1 and modes:
            for name, active in modes.items():
                if links.get(name) is True:
                    self.assigned = {name: DEBUG_PORT}
                    break
        for name, port in self.assigned.items():
            if links.get(name) is True and modes is not None and name in modes and not modes[name]:
                since = self.no_mode_since.setdefault(name, now)
                if now - since >= 30:
                    self.lost.add(name)
            else:
                self.no_mode_since.pop(name, None)
            if name not in links or modes is None:
                self.observations.pop(name, None)
                continue
            value = links[name]
            previous, count = self.observations.get(name, (None, 0))
            count = min(2, count + 1) if previous is value else 1
            self.observations[name] = (value, count)
            if count < 2:
                continue
            prior = self.previous.get(name)
            self.previous[name] = value
            if value is False:
                if prior is True:
                    self.lost.add(name)
                continue
            if name not in self.lost or now < self.cooldown.get(name, 0) or name not in modes:
                continue
            self.lost.remove(name)
            self.cooldown[name] = now + 60
            recovered = True
            if not modes[name]:
                command = ["wlr-randr", "--output", name, "--on"]
                mode = self.mode_args.get(name)
                recovered = bool(mode and apply_layout(command + mode)) or apply_layout(command + ["--preferred"])
            if recovered and port is not None and self.allow_fullscreen:
                try:
                    ensure_fullscreen(port)
                except (OSError, ValueError, RuntimeError, KeyError):
                    pass
            stamp = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime())
            self.last_recovery = f"{name}: {'reconnected' if recovered else 'recovery not applied'} · {stamp}"
        rows = []
        for name in MOM_OUTPUTS:
            if name in links or modes is not None and name in modes:
                link = link_label(name, links)
                mode = (modes or {}).get(name) or "No current mode"
                rows.append(f"{name}: {link} · {mode}")
        payload = {"ports": " | ".join(rows) or "Unavailable", "recovery": self.last_recovery}
        if payload != self.last_written or now >= self.next_publish:
            target = STATE_DIR / "hdmi-status.json"
            tmp = target.with_suffix(".pending")
            try:
                STATE_DIR.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(payload), encoding="utf-8")
                tmp.replace(target)
            except OSError:
                pass
            else:
                self.last_written, self.next_publish = payload, now + 30


def mom_physical_hdmi():
    """Forced KMS modes are not proof that a TV is connected."""
    found = set()
    for connector in DRM_CONNECTORS.glob("card*-HDMI-A-*"):
        name = connector.name.split("-", 1)[1]
        if name not in MOM_OUTPUTS:
            continue
        try:
            if (connector / "status").read_text().strip() != "connected":
                continue
            edid = (connector / "edid").read_bytes()
        except OSError:
            continue
        if len(edid) >= 128 and edid[:8] == bytes.fromhex("00ffffffffffff00") and sum(edid[:128]) % 256 == 0:
            found.add(name)
    return found


def mom_xwayland_ready():
    if not os.environ.get("DISPLAY"):
        return False
    try:
        return subprocess.run(
            ["xdotool", "getdisplaygeometry"], capture_output=True, check=False, timeout=2,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False



class MomHotplugRecovery:
    """Recheck a single-screen fallback without changing any active modes."""

    def __init__(self):
        self.next_probe = 0
        self.retry_after = 0
        self.observed = None
        self.samples = 0
        self.attempted = False

    def mark_attempt(self, now):
        self.attempted = True
        self.retry_after = now + MOM_DUAL_RETRY_SECONDS
        self.observed = None
        self.samples = 0

    def ready(self, now, selected=None, dual=False):
        if now < self.next_probe:
            return False
        self.next_probe = now + MOM_HOTPLUG_PROBE_SECONDS
        physical = frozenset(mom_physical_hdmi())
        self.samples = self.samples + 1 if physical == self.observed else 1
        self.observed = physical
        if self.samples < 2:
            return False

        # Once an attempt fails, stable HDMI loss/reconnection, not unchanged
        # EDID or a momentary zero-output read, can arm another attempt.
        if len(physical) == 1:
            self.attempted = False
            if dual or (selected and selected not in physical):
                return physical.issubset({item["name"] for item in display_outputs()})
        if dual:
            return False
        if self.attempted or now < self.retry_after or physical != frozenset(MOM_OUTPUTS):
            return False
        available = {item["name"] for item in display_outputs()}
        if not physical.issubset(available) or not mom_xwayland_ready():
            return False
        self.mark_attempt(now)
        return True


def mom_single_config(config, selected):
    """A Samsung can expose only the selected input. Keep port assignments."""
    if (selected == "HDMI-A-2" and config.get("secondary_display_enabled")
            and config.get("secondary_display_url")):
        return dict(config, zoom_percent=config.get("secondary_zoom_percent", 100),
                    combined=config.get("combined",())[1:],
                    pages=[dict(name="HDMI 2", url=config["secondary_display_url"])])
    return config


def mom_display_plan(config, *, allow_dual=True):
    """Place dashboards on the available physical outputs."""
    if not dual_hdmi_capable():
        return None, []
    physical = mom_physical_hdmi()
    available = {item["name"]: item for item in display_outputs(config)}
    connected = [available[name] for name in MOM_OUTPUTS if name in physical and name in available]
    if not connected:
        # Don't turn off a running output when detection is inconclusive.
        return None, []
    primary_name = connected[0]["name"]
    dual = (
        allow_dual and config.get("secondary_display_enabled") and
        len(connected) == 2 and mom_xwayland_ready()
    )
    command = ["wlr-randr", "--output", primary_name, "--on", *connected[0].get("mode_args", []), "--pos", "0,0"]
    if dual:
        command += ["--output", connected[1]["name"], "--on", *connected[1].get("mode_args", []), "--pos", f"{connected[0]['width']},0"]
    else:
        for name in MOM_OUTPUTS:
            if name in available and name != primary_name:
                command += ["--output", name, "--off"]
    try:
        applied = subprocess.run(command, capture_output=True, check=False, timeout=8).returncode == 0
    except (OSError, subprocess.SubprocessError):
        applied = False
    if not applied and any(config.get("resolutions", ())):
        return mom_display_plan(dict(config,resolutions=()), allow_dual=allow_dual)
    if dual and not applied:
        return mom_display_plan(config, allow_dual=False)
    return primary_name, connected if dual else []


def mom_secondary_reachable(url):
    """Require a successful browser-like request; Access 403 is not healthy."""
    if url == PAIRING.as_uri():
        return PAIRING.is_file()
    try:
        origin = urlparse(url)
        request = Request(url, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux armv8l) AppleWebKit/537.36 Chrome/156.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
        })
        with urlopen(request, timeout=4) as response:
            final = urlparse(response.geturl())
            return 200 <= response.status < 300 and (origin.scheme, origin.netloc) == (final.scheme, final.netloc)
    except HTTPError as exc:
        exc.close()
        return False
    except (OSError, ValueError):
        return False


def stop_chromium(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=8)


def display_size(output_name=None):
    for output in display_outputs():
        if output_name is None or output["name"] == output_name:
            return output["width"], output["height"]
    try:
        result = subprocess.run(["wlr-randr"], capture_output=True, text=True, timeout=3, check=False)
        match = re.search(r"(\d+)x(\d+) px, [^\n]+\(current\)", result.stdout)
        if match:
            return int(match.group(1)), int(match.group(2))
    except (OSError, subprocess.SubprocessError):
        pass
    return 1920, 1080


def windows_aligned(windows):
    """Check both XWayland canvases without moving, resizing or raising either."""
    for wid, output, x in windows:
        try:
            result = subprocess.run(["xdotool", "getwindowgeometry", "--shell", wid],
                                    capture_output=True, text=True, timeout=1, check=False)
            bounds = dict(re.findall(r"^(X|Y|WIDTH|HEIGHT)=(-?\d+)$", result.stdout, re.M))
            if result.returncode or bounds != dict(X=str(x), Y="0", WIDTH=str(output["width"]),
                                                   HEIGHT=str(output["height"])):
                return False
        except (OSError, subprocess.SubprocessError):
            return False
    return True


def place_dual_windows(outputs, primary_process, secondary_process, *, periodic=False):
    """Place both XWayland app windows exactly over their assigned outputs."""
    if len(outputs) != 2 or primary_process is None or secondary_process is None:
        return False
    placements = (
        (primary_process.pid, outputs[0], 0),
        (secondary_process.pid, outputs[1], outputs[0]["width"]),
    )
    for _attempt in range(1 if periodic else 40):
        windows = []
        for process_id, output, x_position in placements:
            try:
                found = subprocess.run(
                    ["xdotool", "search", "--onlyvisible", "--pid", str(process_id)],
                    capture_output=True, text=True, timeout=2, check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return False
            ids = [item for item in found.stdout.split() if item.isdigit()]
            if not ids:
                break
            windows.append((ids[-1], output, x_position))
        if len(windows) == 2:
            if periodic and windows_aligned(windows):
                return True
            try:
                for window_id, output, x_position in windows:
                    # XWayland does not reliably acknowledge --sync geometry
                    # requests. Fire-and-forget placement keeps a slow window
                    # manager from restarting both kiosk browsers.
                    subprocess.run([
                        "xdotool", "windowmove", window_id, str(x_position), "0",
                        "windowsize", window_id, str(output["width"]), str(output["height"]),
                    ], check=False, timeout=3)
                subprocess.run(["xdotool", "windowraise", windows[0][0]], check=False, timeout=3)
                return True
            except (OSError, subprocess.SubprocessError):
                return False
        if not periodic:
            time.sleep(0.25)
    return False


def launch_chromium(zoom_percent=100, audio_enabled=True, hardware_profile=None, role="primary", url=None, output_name=None, output_x=0, dual=False, motion="auto"):
    suffix = "" if role == "primary" else f"-{role}"
    profile = STATE_DIR / f"chromium-profile{suffix}"
    cache = STATE_DIR / f"chromium-cache{suffix}"
    profile.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    width, height = display_size(output_name)
    profile_name = hardware_profile or HARDWARE_PROFILE
    constrained = constrained_chromium(profile_name)
    renderer_limit = 1 if profile_name == "zero" else (2 if constrained else 3)
    cache_size = 134217728 if constrained else 268435456
    command = [
        CHROMIUM,
        f"--ozone-platform={'x11' if dual else 'wayland'}",
        "--password-store=basic",
        f"--user-data-dir={profile}",
        f"--disk-cache-dir={cache}",
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={DEBUG_PORT if role == 'primary' else DEBUG_PORT + 1}",
        f"--class={'RahaminPrimary' if role == 'primary' else 'BaiamonteSecondary'}",
        f"--window-position={output_x},0",
        f"--window-size={width},{height}",
        f"--force-device-scale-factor={zoom_percent / 100:g}",
        "--autoplay-policy=no-user-gesture-required",
        "--noerrdialogs",
        "--disable-infobars",
        "--disable-session-crashed-bubble",
        "--no-first-run",
        "--disable-background-networking",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-component-update",
        "--disable-sync",
        "--metrics-recording-only",
        f"--renderer-process-limit={renderer_limit}",
        f"--disk-cache-size={cache_size}",
        "--disable-pinch",
        "--overscroll-history-navigation=0",
    ]
    start_url = url or f"{(ROOT / 'session' / 'boot.html').as_uri()}?profile={quote(profile_name)}&variant={quote(KIOSK_VARIANT)}"
    if dual:
        command.append(f"--app={start_url}")
        if STEADY_DISPLAY_ID and (width, height) == (3840, 2160) and kiosk_badge_id() == STEADY_DISPLAY_ID:
            command.append("--disable-gpu" if role == "secondary" else "--disable-gpu-rasterization")
    else:
        command[1:1] = ["--kiosk", "--start-fullscreen", "--start-maximized"]
        # App mode removes Chromium's tab and address bars. Keep the kiosk and
        # fullscreen flags as well so both X11 and Wayland releases cover the
        # entire HDMI canvas without exposing browser navigation controls.
        command.append(f"--app={start_url}")
    if constrained:
        heap_size = 192 if profile_name == "zero" else 256
        command[1:1] = ["--enable-low-end-device-mode", "--disable-smooth-scrolling", "--process-per-site", f"--js-flags=--max-old-space-size={heap_size}"]
    effective = sites.motion_mode(motion, hardware_model())
    command.insert(1, "--force-prefers-reduced-motion" if effective == "reduced"
                   else "--force-prefers-no-reduced-motion")
    if not audio_enabled:
        command.insert(-1, "--mute-audio")
    return subprocess.Popen(command)


def launch_cog(url):
    environment = os.environ.copy()
    environment["COG_PLATFORM_WL_VIEW_FULLSCREEN"] = "1"
    environment["COG_PLATFORM_WL_VIEW_MAXIMIZE"] = "1"
    return subprocess.Popen([
        COG,
        "--platform=wl",
        "--enable-page-cache=false",
        "--enable-offline-web-application-cache=true",
        "--enable-smooth-scrolling=false",
        url,
    ], env=environment)


def supervise_cog():
    """Keep one low-memory WebKit view alive on original ARMv6 Pi Zero boards."""
    while running:
        config = resolved_config(load_config())
        configure_audio(config)
        fingerprint = json.dumps(config, sort_keys=True)
        process = launch_cog(config["pages"][0]["url"])
        hdmi_recovery = HdmiPictureRecovery()
        hdmi_recovery.allow_fullscreen = False
        print(f"Loaded Pi Zero kiosk page: {config['pages'][0]['name']}", flush=True)
        try:
            while running and process.poll() is None:
                hdmi_recovery.tick(time.monotonic())
                updated = resolved_config(load_config())
                if json.dumps(updated, sort_keys=True) != fingerprint:
                    print("Pi Zero page, zoom, or audio settings changed; restarting Cog", flush=True)
                    break
                time.sleep(2)
        except Exception as exc:
            print(f"Pi Zero Cog controller: {exc}", flush=True)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
        if running:
            time.sleep(3)


def supervise():
    global requested_step
    if HARDWARE_PROFILE == "zero":
        supervise_cog()
        return
    device_id = kiosk_badge_id()
    mom_dual_failed = False
    mom_hotplug = MomHotplugRecovery() if KIOSK_VARIANT == "mom" and dual_hdmi_capable() else None
    secondary_reachable = mom_secondary_reachable if KIOSK_VARIANT == "mom" else page_reachable
    while running:
        launch_config = load_config()
        configure_audio(launch_config)
        if KIOSK_VARIANT == "mom":
            selected, outputs = mom_display_plan(launch_config, allow_dual=not mom_dual_failed)
        else:
            outputs = configure_dual_outputs(launch_config)
            selected = outputs[0]["name"] if outputs else None
        dual = len(outputs) == 2
        process = None
        secondary_process = None
        secondary_tab_id = None
        secondary_url = resolved_dashboard_url(launch_config["secondary_display_url"]) if dual else ""
        secondary_waiting = False
        if dual:
            if mom_hotplug is not None:
                mom_hotplug.mark_attempt(time.monotonic())
            try:
                secondary_ready = secondary_reachable(secondary_url)
                secondary_boot_url = BOOT_URI
                secondary_process = launch_chromium(
                    launch_config.get("secondary_zoom_percent", 100),
                    False,
                    role="secondary",
                    motion=launch_config.get("motion", "auto"),
                    url=secondary_url if secondary_ready else secondary_boot_url,
                    output_name=outputs[1]["name"],
                    output_x=outputs[0]["width"],
                    dual=True,
                )
                secondary_waiting = not secondary_ready
                wait_for_chromium(secondary_process, DEBUG_PORT + 1)
                if secondary_waiting:
                    boot_status(DEBUG_PORT + 1, "Waiting for the dashboard…")
                time.sleep(0.5)
                if KIOSK_VARIANT == "mom":
                    process = launch_chromium(
                        launch_config["zoom_percent"], launch_config["audio_enabled"],
                        role="primary", output_name=selected, dual=True,
                        motion=launch_config.get("motion", "auto"),
                    )
                    wait_for_chromium(process)
            except (OSError, subprocess.SubprocessError, RuntimeError):
                if KIOSK_VARIANT != "mom":
                    raise
                print("Mom dual display did not start; retaining Miami in single-screen mode", flush=True)
                for failed in (process, secondary_process):
                    stop_chromium(failed)
                process = secondary_process = None
                secondary_waiting = False
                mom_dual_failed = True
                selected, outputs = mom_display_plan(launch_config, allow_dual=False)
                dual = False
        if mom_hotplug is not None and not dual:
            launch_config = mom_single_config(launch_config, selected)
        if process is None:
            process = launch_chromium(
                launch_config["zoom_percent"],
                launch_config["audio_enabled"],
                role="primary",
                motion=launch_config.get("motion", "auto"),
                output_name=selected,
                dual=dual,
            )
        launched_at = time.monotonic()
        tab_id = None
        try:
            wait_for_chromium(process)
            boot_status(DEBUG_PORT, "Setting up the display…")
            if dual and not place_dual_windows(outputs, process, secondary_process):
                print("Could not confirm dual-window placement; compositor rules remain active", flush=True)
            enforce_fullscreen((DEBUG_PORT, DEBUG_PORT + 1) if dual else (DEBUG_PORT,))
            remaining_boot_time = BOOT_MIN_SECONDS - (time.monotonic() - launched_at)
            if remaining_boot_time > 0:
                time.sleep(remaining_boot_time)
            fingerprint = None
            current = 0
            next_rotation = 0
            next_geometry_check = 0
            next_page_health_check = 0
            last_offline_reload = float("-inf")
            next_secondary_retry = 0
            next_transient_error_check = 0
            last_primary_error_reload = float("-inf")
            last_secondary_error_reload = float("-inf")
            primary_transient_errors = 0
            secondary_transient_errors = 0
            current_page_was_unreachable = False
            secondary_was_unreachable = secondary_waiting
            assigned = {output["name"]: DEBUG_PORT + i for i, output in enumerate(outputs)} if dual else (
                {selected: DEBUG_PORT} if selected else {}
            )
            hdmi_recovery = HdmiPictureRecovery(assigned, outputs or ())
            rotations = {}
            monitors = {name[-1]: (TileHealth(), port) for name, port in assigned.items()
                        if name.endswith(("-1","-2"))}
            if not monitors and not dual:
                monitors["1"] = (TileHealth(), DEBUG_PORT)
            next_sample = 0
            while running and process.poll() is None:
                if fingerprint is None:
                    boot_status(DEBUG_PORT, "Checking the display and network…")
                hdmi_recovery.tick(time.monotonic())
                raw_config = load_config()
                if mom_hotplug is not None and not dual:
                    raw_config = mom_single_config(raw_config, selected)
                config = resolved_config(raw_config)
                for offset in range(2 if dual else 1):
                    flags = raw_config.get("combined", ())
                    if offset >= len(flags) or not flags[offset]:
                        rotations.pop(offset, None)
                        continue
                    rotation = rotations.setdefault(offset, CombinedRotation())
                    route = rotation.tick(DEBUG_PORT + offset, time.monotonic())
                    if route and offset:
                        config["secondary_display_url"] = route
                    elif route:
                        config["pages"][0]["url"] = route
                if secondary_process is not None and secondary_process.poll() is not None:
                    if KIOSK_VARIANT == "mom":
                        mom_dual_failed = True
                        print("Baiamonte display exited; restoring Miami single-screen mode", flush=True)
                    else:
                        print("Baiamonte second display exited; restarting both displays", flush=True)
                    break
                if raw_config["zoom_percent"] != launch_config["zoom_percent"] or raw_config["audio_enabled"] != launch_config["audio_enabled"]:
                    print("Display scale or audio mode changed; restarting Chromium", flush=True)
                    break
                if raw_config.get("motion") != launch_config.get("motion"):
                    print("Motion preference changed; restarting Chromium", flush=True)
                    break
                secondary_settings = ("secondary_display_enabled", "secondary_display_url", "secondary_zoom_percent", "resolutions")
                if any(raw_config.get(key) != launch_config.get(key) for key in secondary_settings):
                    print("Second HDMI settings changed; rebuilding the display layout", flush=True)
                    mom_dual_failed = False
                    if mom_hotplug is not None:
                        mom_hotplug = MomHotplugRecovery()
                    break
                if (
                    mom_hotplug is not None and
                    raw_config.get("secondary_display_enabled") and
                    mom_hotplug.ready(time.monotonic(), selected, dual)
                ):
                    print("Stable HDMI change; reloading assigned dashboards", flush=True)
                    mom_dual_failed = False
                    break
                if dual and config["secondary_display_url"] != secondary_url:
                    secondary_url = config["secondary_display_url"]
                    secondary_waiting = True
                    next_secondary_retry = 0
                primary_config = dict(config, combined=config.get("combined", ())[:1])
                primary_config.pop("secondary_display_url", None)
                new_fingerprint = json.dumps(primary_config, sort_keys=True)
                if new_fingerprint != fingerprint:
                    if fingerprint is None:
                        boot_status(DEBUG_PORT, "Configuring audio…")
                    configure_audio(config)
                    if fingerprint is None:
                        boot_status(DEBUG_PORT, "Checking the dashboard…")
                    if len(config["pages"]) == 1:
                        if 0 in rotations:
                            reachable_url = rotations[0].url
                            if not reachable_url:
                                boot_status(DEBUG_PORT, "Waiting for Baiamonte or Miami…")
                                time.sleep(1)
                                continue
                        else:
                            reachable_url = wait_for_page(raw_config["pages"][0]["url"], process)
                        if reachable_url == "":
                            continue
                        if not reachable_url:
                            break
                        config["pages"][0]["url"] = reachable_url
                    if fingerprint is None:
                        boot_status(DEBUG_PORT, "Opening the display…")
                    tab_id = show_page(config["pages"][0]["url"], tab_id, preserve_app_window=dual)
                    fingerprint = new_fingerprint
                    current = 0
                    next_rotation = float("inf") if len(config["pages"]) == 1 else time.monotonic() + config["rotation_seconds"]
                    next_transient_error_check = time.monotonic() + TRANSIENT_ERROR_CHECK_SECONDS
                    primary_transient_errors = 0
                    print("Loaded kiosk playlist:", ", ".join(page["name"] for page in config["pages"]), flush=True)
                now = time.monotonic()
                if len(config["pages"]) == 1 and now >= next_page_health_check:
                    reachable = page_reachable(config["pages"][0]["url"])
                    stale_page = reachable and page_reports_offline(tab_id)
                    should_reload_stale = stale_page and now - last_offline_reload >= OFFLINE_RELOAD_SECONDS
                    if reachable and (current_page_was_unreachable or should_reload_stale):
                        tab_id = show_page(config["pages"][0]["url"], tab_id, preserve_app_window=dual)
                        if should_reload_stale:
                            last_offline_reload = now
                            print("Kiosk page reported a stale connection; reloaded automatically", flush=True)
                        else:
                            print("Kiosk page connection restored; reloaded automatically", flush=True)
                    current_page_was_unreachable = not reachable
                    next_page_health_check = now + PAGE_HEALTH_SECONDS
                if secondary_process is not None and now >= next_secondary_retry:
                    reachable = secondary_reachable(secondary_url)
                    if reachable and (secondary_waiting or secondary_was_unreachable):
                        if secondary_waiting:
                            boot_status(DEBUG_PORT + 1, "Opening the display…")
                        secondary_tab_id = show_page(secondary_url, secondary_tab_id, port=DEBUG_PORT + 1, preserve_app_window=True)
                        secondary_waiting = False
                        print("Baiamonte second display connection restored; reloaded automatically", flush=True)
                    elif secondary_waiting:
                        boot_status(DEBUG_PORT + 1, "Dashboard unavailable · Retrying automatically", secondary_url)
                    secondary_was_unreachable = not reachable
                    next_secondary_retry = now + (PAGE_RETRY_SECONDS if secondary_was_unreachable else PAGE_HEALTH_SECONDS)
                if now >= next_transient_error_check:
                    if page_reports_transient_error(tab_id):
                        primary_transient_errors += 1
                        if now - last_primary_error_reload >= TRANSIENT_ERROR_RELOAD_SECONDS:
                            tab_id = show_page(config["pages"][current]["url"], tab_id, preserve_app_window=dual)
                            last_primary_error_reload = now
                            next_rotation = now + config["rotation_seconds"]
                            print("Transient Cloudflare/network error on primary display; reloaded automatically", flush=True)
                        if primary_transient_errors >= TRANSIENT_ERROR_RESTART_COUNT:
                            print("Primary display error persisted after automatic reloads; rebuilding browser session", flush=True)
                            break
                    else:
                        primary_transient_errors = 0
                    if secondary_process is not None and page_reports_transient_error(secondary_tab_id, port=DEBUG_PORT + 1):
                        secondary_transient_errors += 1
                        if now - last_secondary_error_reload >= TRANSIENT_ERROR_RELOAD_SECONDS:
                            secondary_tab_id = show_page(
                                secondary_url,
                                secondary_tab_id,
                                port=DEBUG_PORT + 1,
                                preserve_app_window=True,
                            )
                            last_secondary_error_reload = now
                            print("Transient Cloudflare/network error on secondary display; reloaded automatically", flush=True)
                        if secondary_transient_errors >= TRANSIENT_ERROR_RESTART_COUNT:
                            print("Secondary display error persisted after automatic reloads; rebuilding browser session", flush=True)
                            break
                    else:
                        secondary_transient_errors = 0
                    next_transient_error_check = now + TRANSIENT_ERROR_CHECK_SECONDS
                if requested_step == "home":
                    requested_step = 0
                    current = 0
                    tab_id = show_page(config["pages"][0]["url"], tab_id, preserve_app_window=dual)
                    primary_transient_errors = 0
                    next_transient_error_check = time.monotonic() + TRANSIENT_ERROR_CHECK_SECONDS
                    next_rotation = (time.monotonic() + config["rotation_seconds"]
                                     if len(config["pages"]) > 1 else float("inf"))
                elif requested_step and len(config["pages"]) > 1:
                    step = requested_step
                    requested_step = 0
                    current = (current + step) % len(config["pages"])
                    tab_id = show_page(config["pages"][current]["url"], tab_id, preserve_app_window=dual)
                    primary_transient_errors = 0
                    next_transient_error_check = time.monotonic() + TRANSIENT_ERROR_CHECK_SECONDS
                    print(f"Remote selected page {current + 1}: {config['pages'][current]['name']}", flush=True)
                    next_rotation = time.monotonic() + config["rotation_seconds"]
                elif requested_step:
                    requested_step = 0
                if time.monotonic() >= next_rotation:
                    current = (current + 1) % len(config["pages"])
                    tab_id = show_page(config["pages"][current]["url"], tab_id, preserve_app_window=dual)
                    primary_transient_errors = 0
                    next_transient_error_check = time.monotonic() + TRANSIENT_ERROR_CHECK_SECONDS
                    print(f"Showing page {current + 1}: {config['pages'][current]['name']}", flush=True)
                    next_rotation = time.monotonic() + config["rotation_seconds"]
                # Chromium can reapply the desktop work-area geometry when a
                # newly navigated app page changes its native window title.
                # Reassert the two exact HDMI canvases so no panel or border
                # can reappear later in the rotation.
                if time.monotonic() >= next_geometry_check:
                    if dual:
                        place_dual_windows(outputs, process, secondary_process, periodic=True)
                    enforce_fullscreen((DEBUG_PORT, DEBUG_PORT + 1) if dual else (DEBUG_PORT,))
                    if device_id:
                        address = kiosk_badge_ipv4()
                        show_kiosk_badge(config, config["pages"][current]["url"], device_id, local_ip=address)
                        if secondary_process is not None and not secondary_waiting:
                            show_kiosk_badge(config, secondary_url, device_id, port=DEBUG_PORT + 1, local_ip=address)
                    next_geometry_check = time.monotonic() + 5
                if time.monotonic() >= next_sample:
                    publish_tiles(monitors)
                    next_sample = time.monotonic() + 10
                time.sleep(1)
        except Exception as exc:
            print(f"Kiosk browser controller: {exc}", flush=True)
        finally:
            for browser in (process, secondary_process):
                if browser is None or browser.poll() is not None:
                    continue
                browser.terminate()
                try:
                    browser.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    browser.kill()
        if running:
            time.sleep(3)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGUSR1, request_page(1))
    signal.signal(signal.SIGUSR2, request_page(-1))
    signal.signal(signal.SIGURG, request_page("home"))
    supervise()
