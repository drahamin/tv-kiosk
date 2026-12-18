"""Kiosk check-in. Only accept a signed, nonce-bound fixed management action."""
import base64
import hashlib
from http.client import HTTPException
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

ROOT = Path("/opt/tv-kiosk")
if not (ROOT / ".git").exists():
    ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "app"))
import sites
import software
import ethernet_vpn
import tail_admin
sys.path.insert(0,str(ROOT/"scripts"))
import kiosk_envelope as envelope
import wifi_radios

STATE = Path.home() / ".config/tv-kiosk"
MANAGER = "MCowBQYDK2VwAyEAUe34tLYggHi+VlHtAdEGHLkDSFMcgUM8dW/syOqKjAQ="
LOCAL = "http://192.168.86.10:8117"
EDGE = "http://127.0.0.1:18117"
ACCESS_ID = os.environ.pop("KIOSK_FLEET_ACCESS_ID", "")
ACCESS_SECRET = os.environ.pop("KIOSK_FLEET_ACCESS_SECRET", "")


class Direct(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read(path, default=""):
    try:
        return Path(path).read_text().strip().strip("\0")
    except OSError:
        return default


def cmd(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=5)


def status(*args):
    try:
        return subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=4).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def mom_route(site):
    markers = ((b"<title>miami shores live</title>",) if site == "miami" else
               (b'name="baiamonte-version"', b'content="baiamonte live"'))
    opener = build_opener(ProxyHandler({}), Direct())
    if site in sites.EXTRA:
        markers = (("<title>" + sites.EXTRA[site][2] + "</title>").encode().lower(),)
    for url in sites.routes(site):
        try:
            with opener.open(Request(url, headers={"Accept":"text/html"}), timeout=2 if url == sites.LOCAL[site] else 5) as response:
                head = response.read(8192).lower()
                if response.status == 200 and all(marker in head for marker in markers):
                    return url
        except (OSError, ValueError, HTTPException):
            continue
    return None


def mom_layout(cfg, *, initial=False, existing=""):
    names = [output["primary"] for output in cfg["outputs"]]
    # CombinedRotation validates both dashboards and retries them independently.
    # Its launch URL is a placeholder, not a prerequisite for a config write.
    routes = {site: sites.LOCAL[sites.PAIR[0]] if site == sites.COMBINED else mom_route(site)
              for site in set(names)}
    if initial and not routes[names[0]]:
        # Preserve a previously configured single dashboard without depending
        # on the current HTML title or replacing an arbitrary legacy playlist.
        for url in sites.routes(names[0]):
            if url.rstrip("/") == existing.rstrip("/"):
                routes[names[0]] = url
                break
    if not routes[names[0]] or (not initial and not routes[names[1]]):
        raise ValueError("Waiting for requested dashboard")
    cfg["secondary_display_enabled"] = True
    cfg["pages"][0]["url"] = routes[names[0]]
    # During the first migration, let the secondary browser independently
    # resolve and retry its protected route. Do not replace a live main
    # display when its own page hasn't been verified.
    cfg["secondary_display_url"] = routes[names[1]] or sites.LOCAL[names[1]]
    cfg["mom_single_sites"] = True
    return cfg


def migrate_mom():
    path = STATE/"kiosk.json"
    raw = json.loads(path.read_text())
    if not raw.get("setup_complete", True):
        return
    cfg = sites.normalize(raw)
    if "outputs" not in raw:
        cfg["outputs"][0]["primary"] = "miami"
        cfg["outputs"][1]["primary"] = "baiamonte"
        cfg = sites.normalize(cfg)
    enabled = [p for p in raw.get("pages",[]) if p.get("enabled",True)]
    existing = enabled[0].get("url","") if len(enabled)==1 else ""
    try:
        ready = mom_layout(cfg, initial=not raw.get("mom_single_sites"), existing=existing)
    except ValueError:
        if raw.get("mom_single_sites") and any(o["primary"] == sites.COMBINED for o in cfg["outputs"]):
            # Keep the last route of the single-site output and retry next check-in.
            return
        raise
    if ready != raw:
        with sites.lock(path):
            if json.loads(path.read_text()) == raw:
                sites.backup(path, raw)
                sites.store(path, ready)


def state_object(name):
    try:
        value = json.loads(read(STATE/name, "{}"))
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


REMOTE_DEFAULT = "on 350 kiosk_home status_menu status_pi status_hdmi"
REMOTE_CHOICE = r"(?:kiosk_home|status_menu|status_pi|status_hdmi|toggle_panel|close_panel|play_pause|zoom_reset|disabled)"
REMOTE_PATTERN = re.compile(r"(?:on|off) (?:250|350|600)" + (r" " + REMOTE_CHOICE)*4)


def device_health():
    health = {}
    root = Path("/var/lib/pi-tv-os")
    if Path("/etc/systemd/system/tv-kiosk-os.timer").exists():
        try:
            data = json.loads(read(root/"status.json","{}"))
        except ValueError:
            data = {}
        if data.get("state") in ("checking","downloading","installing") and time.time()-data.get("at",0)>300:
            if not status("list-units","tv-kiosk-os@*.service","--state=activating","--no-legend"):
                data["state"]="failed"
        kernel_changed = read(root/"kernel-boot") == read("/proc/sys/kernel/random/boot_id","unavailable")
        health["os_update"] = dict(data, advanced=Path("/usr/local/sbin/pi-tv-os").is_file()
            and "validate_transition" in read("/usr/local/sbin/pi-tv-os")
            and "os-advanced" in read("/usr/local/sbin/rahamin-kiosk-action"), paused=(root/"paused").exists(),
            timer=status("is-active","tv-kiosk-os.timer")=="active",
            reboot=kernel_changed or Path("/run/reboot-required").exists() or not Path("/lib/modules",os.uname().release).exists())
    try:
        value = subprocess.check_output(["vcgencmd","get_throttled"], timeout=2,
                                        stderr=subprocess.DEVNULL, text=True).strip()
        if re.fullmatch(r"throttled=0x[0-9a-fA-F]{1,8}", value):
            health["power_flags"] = int(value.split("=")[1],16)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    try:
        path = Path(f"/run/user/{os.getuid()}/pi-tv-tiles.json")
        if 0 <= time.time()-path.stat().st_mtime <= 35:
            rows = json.loads(read(path))
            if isinstance(rows, dict):
                health["tiles"] = rows
    except (OSError, ValueError):
        pass
    return health


def performance(meminfo):
    """Send cumulative counters with the regular heartbeat; no sampler or SD writes."""
    try:
        cpu = list(map(int, read("/proc/stat").splitlines()[0].split()[1:9]))
        mem = {k:int(v) for k,v in re.findall(r"^(MemTotal|MemAvailable|SwapTotal|SwapFree):\s+(\d+)", meminfo, re.M)}
        total = sum(cpu)
        perf = dict(ticks=total, busy=total-cpu[3]-cpu[4],
                    up=int(float(read("/proc/uptime").split()[0])),
                    ram=mem["MemAvailable"]//1024, total=mem["MemTotal"]//1024,
                    swap=(mem["SwapTotal"]-mem["SwapFree"])//1024)
        stalls = re.search(r"^some avg10=(\d+\.\d+)", read("/proc/pressure/memory"), re.M)
        if stalls:
            perf["stall"] = round(float(stalls[1])*100)
        return perf
    except (IndexError, ValueError, KeyError, OverflowError):
        return {}


def report():
    raw = state_object("kiosk.json")
    try:
        cfg = sites.normalize(raw)
    except (ValueError, KeyError, AttributeError, TypeError, IndexError):
        cfg = {"outputs": [{"primary":"Check config"}]*2, "secondary_display_enabled":True}
    outputs = cfg["outputs"]
    temp = read("/sys/class/thermal/thermal_zone0/temp")
    meminfo = read("/proc/meminfo")
    mem = re.search(r"MemAvailable:\s+(\d+)", meminfo)
    try:
        version = cmd("git","-c",f"safe.directory={ROOT}","-C",ROOT,"rev-parse","--short","HEAD").decode().strip()
    except (OSError, subprocess.SubprocessError):
        version = "Unknown"
    hdmi = state_object("hdmi-status.json")
    installed = int((ROOT/".git/logs/HEAD").stat().st_mtime) if (ROOT/".git/logs/HEAD").exists() else 0
    modes = {} if os.getenv("KIOSK_HARDWARE_PROFILE") == "zero" else {
        key:raw.get(key,"auto") for key in ("resolution1","resolution2")}
    sw = software.snapshot(STATE)
    if modes and "raspberry pi zero" not in read("/proc/device-tree/model").lower():
        choice = raw.get("motion", "auto")
        modes["motion"] = choice if choice in sites.MOTION else "auto"
        modes["motion_mode"] = sites.motion_mode(choice, read("/proc/device-tree/model"))
    samsung = read(STATE/"remote-controls")
    profile = read(STATE/"remote-profile")
    if not REMOTE_PATTERN.fullmatch(samsung):
        samsung = REMOTE_DEFAULT
    return dict(**modes, **ethernet_vpn.status(), **tail_admin.status(), tailscale_enroll="v1", software=sw, extra_sites="v1", combined_rotation="v1" if modes else "", name=socket.gethostname(), version=version, checked=sw.get("checked",0), updated=installed,
        performance=performance(meminfo),
        samsung=samsung,samsung_profile=profile if profile in ("classic","smart") else "auto",
        samsung_last=read(STATE/"remote-last.status","")[:100],
        model=read("/proc/device-tree/model"), disk=f"{shutil.disk_usage('/').free//1048576} MB free",
        ram=f"{int(mem[1])//1024} MB available" if mem else "", uptime=read("/proc/uptime").split(".")[0]+" s",
        temp=f"{int(temp)/1000:.1f} °C" if temp.isdigit() else "",
        hdmi=hdmi.get("ports",""), result=sw["update_state"],
        browser=sw["browser"],wifi_radios=wifi_radios.public_inventory(), **device_health(),
        maintenance=status("is-active","tv-kiosk-maintenance.service","tv-kiosk-mom-maintenance.service").splitlines(),
        hdmi1=outputs[0]["primary"],hdmi2=outputs[1]["primary"] if cfg.get("secondary_display_enabled") else "Disabled",
        zoom1=cfg.get("zoom_percent",100),zoom2=cfg.get("secondary_zoom_percent",100))


def ssh_host_diagnostic():
    """Report only the stock OpenSSH public host key over signed diagnostics."""
    kind = "ssh-ed25519"
    prefix = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
    lines = ["OpenSSH service: " + {
        "active": "active", "inactive": "inactive", "failed": "failed",
        "activating": "activating", "deactivating": "deactivating",
    }.get(status("is-active", "ssh.service"), "unknown")]
    try:
        sockets = cmd("ss", "-H", "-ltn", "sport = :22")
        listening = "yes" if sockets.strip() else "no"
    except (OSError, subprocess.SubprocessError):
        listening = "unknown"
    lines.append("TCP 22 listener on kiosk: " + listening)
    try:
        # Never open the private host-key file, and never return the file comment.
        fd = os.open("/etc/ssh/ssh_host_ed25519_key.pub",
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Not a regular public-key file")
            raw = source.read(1025)
        if len(raw) > 1024:
            raise ValueError("Oversized public key")
        algorithm, payload, *_ = raw.decode("ascii").split()
        blob = base64.b64decode(payload, validate=True)
        if (algorithm != kind or not blob.startswith(prefix) or
                len(blob) != len(prefix) + 32):
            raise ValueError("Invalid ED25519 public key")
        fingerprint = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        public = base64.b64encode(blob).decode()
        lines += ["OpenSSH ED25519 fingerprint: SHA256:" + fingerprint,
                  "OpenSSH ED25519 public key: " + kind + " " + public]
    except (OSError, UnicodeError, ValueError):
        lines.append("OpenSSH ED25519 public key: unavailable")
    return lines


def diagnostics():
    # Only known events, never arbitrary journal lines, credentials or URLs.
    lines = [time.strftime("%Y-%m-%d %H:%M:%S %Z")]
    lines.extend(ssh_host_diagnostic())
    for unit in ("tv-kiosk-web","tv-kiosk-update.timer","tv-kiosk-network.path","tv-kiosk-wifi-recovery.timer"):
        lines.append(unit+": "+status("is-active",unit))
    events = ("Loaded kiosk playlist","Kiosk page connection restored","Kiosk page reported a stale connection",
              "Transient Cloudflare/network error","Chromium fullscreen acknowledgement delayed",
              "Baiamonte second display connection restored","Both Mom HDMI inputs are ready")
    try:
        journal = cmd("journalctl","--user","-u","tv-kiosk-browser.service","-n","80","--no-pager","-o","short-iso").decode(errors="replace")
        recent = [line[:19]+" "+event for line in journal.splitlines() for event in events
                  if event in line and re.match(r"^[0-9T:-]{19}",line)]
    except (OSError,subprocess.SubprocessError):
        recent = []
    lines.extend(recent[-12:] or ["No readable recent browser events"])
    return "\n".join(lines).encode()


def preview(port):
    import runpy
    browser = runpy.run_path(str(ROOT/"scripts/browser-controller.py"))
    debug = browser["DEBUG_PORT"] + port - 1
    origins = {url.rstrip("/") for routes in (sites.LOCAL,sites.EDGE,sites.MTLS) for url in routes.values()}
    for tab in browser["devtools"]("/json/list",port=debug):
        if tab.get("type")!="page" or tab.get("url","").split("#")[0].rstrip("/") not in origins:
            continue
        ws = tab["webSocketDebuggerUrl"]
        if urlsplit(ws).port != debug:
            continue
        viewport = browser["websocket_command"](ws,"Page.getLayoutMetrics")["cssLayoutViewport"]
        width,height = viewport["clientWidth"],viewport["clientHeight"]
        if not (0 < width <= 8192 and 0 < height <= 8192):
            raise ValueError("Invalid viewport")
        result = browser["websocket_command"](ws,"Page.captureScreenshot",{
            "format":"jpeg","quality":55,"clip":{"x":0,"y":0,"width":width,"height":height,"scale":min(1,800/max(width,height))}},timeout=8)
        image = base64.b64decode(result["data"],validate=True)
        if image.startswith(b"\xff\xd8") and len(image)<=160000:
            return image
    raise ValueError("No supported dashboard")


def apply(job, attachments=None):
    profile=re.fullmatch("samsung-profile:(auto|classic|smart):[0-9a-f]{32}",job)
    if profile:
        with tempfile.NamedTemporaryFile(dir=STATE,mode="w",delete=False) as f:
            f.write(profile[1]+"\n")
        os.replace(f.name,STATE/"remote-profile")
        return "Samsung profile: "+profile[1]
    enrollment = re.fullmatch(r"tsenroll:([A-Za-z0-9+/=]{20,1600}):[a-f0-9]{32}",job)
    if enrollment:
        if tail_admin.status()["tailscale_ip"]:
            return "Already connected · sign out first"
        key = envelope.unseal(STATE,enrollment[1])
        if not re.fullmatch(rb"tskey-auth-[A-Za-z0-9_-]{20,200}",key):
            raise ValueError("Invalid enrollment")
        dest = Path("/run/tv-kiosk-reporting")
        with tempfile.NamedTemporaryFile(dir=dest,delete=False) as f:
            f.write(key)
        os.replace(f.name,dest/"enrollment")
        return tail_admin.request(STATE,"enable")
    action = re.fullmatch(r"tailscale:(enable|disable|reconnect|test|logout):[a-f0-9]{32}",job)
    if action:
        return tail_admin.request(STATE,action[1])
    link = re.fullmatch(r"tslogin:([A-Za-z0-9+/=]{20,1600}):[a-f0-9]{32}",job)
    if link and attachments is not None:
        url = tail_admin.login()
        if not url:
            return "No pending login · enable or reconnect Tailscale first"
        attachments["attachment"] = envelope.seal(link[1],url.encode())
        return "Tailscale sign-in ready"
    ap = re.fullmatch(r"hotspot:([A-Za-z0-9+/=]{20,1600}):[a-f0-9]{32}",job)
    if ap:
        cfg=json.loads(envelope.unseal(STATE,ap[1]))
        return ethernet_vpn.hotspot(STATE,cfg["mode"],cfg["radio"],cfg["ssid"],cfg["password"])
    vpn = re.fullmatch(r"ethernet-vpn:(off|internet|full):[a-f0-9]{32}",job)
    if vpn:
        return ethernet_vpn.request(STATE,vpn[1],True)
    if job.startswith("samsung:"):
        parts = job.split(":")
        settings = " ".join(parts[1:-1])
        if len(parts)!=8 or not re.fullmatch("[a-f0-9]{32}",parts[-1]) or not REMOTE_PATTERN.fullmatch(settings):
            raise ValueError("Invalid Samsung settings")
        with tempfile.NamedTemporaryFile(dir=STATE,mode="w",delete=False) as f:
            f.write(settings+"\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name,STATE/"remote-controls")
        return "Samsung remote settings saved"
    resolution = re.fullmatch(r"resolution:(auto|720p|1080p|1440p|2160p):(auto|720p|1080p|1440p|2160p):[0-9a-f]{32}", job)
    motion = re.fullmatch(r"motion:(auto|full|reduced):[0-9a-f]{32}", job)
    if motion:
        path = STATE/"kiosk.json"
        with sites.lock(path):
            raw = json.loads(path.read_text())
            raw["motion"] = motion[1]
            sites.store(path, raw)
        return "Motion saved: " + motion[1]
    if resolution:
        path = STATE/"kiosk.json"
        with sites.lock(path):
            raw = json.loads(path.read_text())
            raw["resolution1"], raw["resolution2"] = resolution.groups()
            sites.store(path, raw)
        return "Requested HDMI modes: " + " / ".join(resolution.groups())
    match = re.fullmatch(r"(logs|preview1|preview2|wifi):([A-Za-z0-9+/=]{20,1600}):[0-9a-f]{32}",job)
    if match:
        kind,payload = match.groups()
        if kind == "wifi":
            if ethernet_vpn.status()["ethernet_vpn"] != "off":
                return "Turn Ethernet VPN off first"
            ssid,password,hidden = json.loads(envelope.unseal(STATE,payload))
            if not isinstance(hidden,bool):
                raise ValueError()
            path = STATE/"network-request.json"
            with tempfile.NamedTemporaryFile(dir=STATE,mode="w") as tmp:
                json.dump(dict(operation="save-wifi",ssid=ssid,password=password,hidden=hidden),tmp)
                tmp.flush()
                os.link(tmp.name,path)
            return "Wi-Fi save requested"
        if attachments is None:
            raise ValueError()
        content = diagnostics() if kind=="logs" else preview(int(kind[-1]))
        attachments["attachment"] = envelope.seal(payload,content)
        return "Diagnostics received" if kind=="logs" else "HDMI "+kind[-1]+" preview received"
    if not re.fullmatch(r"(os-advanced|os-check|os-install|os-pause|os-resume|update|restart|reboot|shutdown|start-display|stop-display|display:[12]:(miami|baiamonte|baiamonte_miami|airport|baiamonte_ais|adsb|ais):[0-9]{2,3}):[0-9a-f]{32}",job):
        raise ValueError("Unknown action")
    action = job.split(":")[0]
    if action.startswith("os-") or action in ("update","reboot","shutdown","start-display","stop-display"):
        if not Path("/etc/systemd/system/tv-kiosk-action.path").exists():
            raise ValueError("Update watcher missing")
        with tempfile.NamedTemporaryFile(dir=STATE) as tmp:
            tmp.write((("force-update" if action=="update" else action)+"\n").encode())
            tmp.flush()
            os.link(tmp.name, STATE/"action-request")
        return action.capitalize()+" requested"
    if job.startswith("restart:"):
        cmd("systemctl","--user","restart","--no-block","tv-kiosk-browser.service")
        return "Browser restart requested"
    _, port, site, zoom, _ = job.split(":")
    if site == sites.COMBINED and os.getenv("KIOSK_HARDWARE_PROFILE") == "zero":
        raise ValueError("Combined rotation requires Chromium")
    path = STATE/"kiosk.json"
    with sites.lock(path):
        raw = json.loads(path.read_text())
        cfg = sites.normalize(raw)
        if port == "2" and not cfg.get("secondary_display_enabled"):
            raise ValueError("HDMI 2 disabled")
        if int(zoom) not in (50,67,75,80,90,100,110,125,150,175,200):
            raise ValueError("Invalid zoom")
        cfg["outputs"][int(port)-1]["primary"] = site
        cfg["zoom_percent" if port == "1" else "secondary_zoom_percent"] = int(zoom)
        cfg = sites.normalize(cfg)
        if os.getenv("KIOSK_FLEET_VARIANT") == "mom":
            if site == sites.COMBINED and raw.get("mom_single_sites"):
                # Preserve the untouched HDMI even if its dashboard is offline.
                if port == "1":
                    cfg["secondary_display_url"] = raw.get("secondary_display_url", cfg["secondary_display_url"])
                else:
                    cfg["pages"][0]["url"] = raw["pages"][0]["url"]
            else:
                cfg = mom_layout(cfg)
        sites.backup(path, raw)
        sites.store(path, cfg)
    return f"Saved HDMI {port}: {sites.label(site)} {zoom}%"


def installed_access(path):
    """Existing units may receive a private reporting file over maintenance SSH."""
    try:
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            if stat.st_uid != os.getuid() or stat.st_mode & 0o077 or stat.st_size > 600:
                return "", ""
            pairs = dict(line.split("=",1) for line in stream.read(601).decode("ascii").splitlines())
        fields = ("KIOSK_FLEET_ACCESS_ID", "KIOSK_FLEET_ACCESS_SECRET")
        if set(pairs) == set(fields) and all(re.fullmatch(r"[A-Za-z0-9._-]{8,256}",v) for v in pairs.values()):
            return tuple(pairs[k] for k in fields)
    except (OSError,ValueError):
        pass
    return "", ""


if not ACCESS_ID and not ACCESS_SECRET:
    ACCESS_ID, ACCESS_SECRET = installed_access(STATE/"fleet-reporting.env")


def reporting_routes():
    yield LOCAL
    origin = os.environ.get("KIOSK_FLEET_ORIGIN", "https://kiosk-checkin.rhmproxy.com").strip().rstrip("/")
    if origin and ACCESS_ID and ACCESS_SECRET:
        try:
            parsed = urlsplit(origin)
            port = parsed.port
        except ValueError:
            yield EDGE
            return
        if (parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query
                or parsed.fragment or parsed.username is not None or port not in (None,443)
                or not parsed.hostname.endswith(".rhmproxy.com")):
            yield EDGE
            return
        yield origin
    yield EDGE


def registration_screen(response, device, directory):
    """Only called after verifying HA's signature and matching the request nonce."""
    path = directory/"pair.html"
    if response.get("registered") is True:
        path.unlink(missing_ok=True)
        return
    if response.get("registered") is not False or not re.fullmatch("[0-9a-f]{12}",device):
        return
    url = response.get("registration_url","")
    qr = ""
    if (isinstance(url,str) and len(url)<=512 and re.fullmatch(r"https://[a-z0-9.-]+/[^\s]+",url)
            and device in url):
        try:
            png = cmd("qrencode","-t","PNG","-s","12","-m","4","-o","-",url)
            if png.startswith(b"\x89PNG\r\n\x1a\n"):
                qr = '<img alt="Scan to register" src="data:image/png;base64,'+base64.b64encode(png).decode()+'">'
        except (OSError,subprocess.SubprocessError):
            pass
    title = "Scan to register this kiosk" if qr else "Register this kiosk in Miami Home Assistant"
    body = f"""<!doctype html><meta charset="utf-8"><title>Pi TV Kiosk</title>
    <style>body{{margin:0;display:grid;place-items:center;height:100vh;background:#101c24;color:white;
    font:3vh system-ui;text-align:center}}h1{{font:700 5vh Georgia;margin:2vh}}img{{height:46vh}}
    strong{{color:#d3a94f}}p{{margin:2vh}}code{{font-size:4vh;color:#85e1d6}}</style>
    <main><strong>MIAMI SHORES RESIDENCE · PI TV KIOSK</strong><h1>{title}</h1>{qr}
    <p>Device ID &nbsp;<code>{device}</code></p>
    <p>In Pi TV Kiosk, match this ID, name the display and confirm registration.</p></main>"""
    if read(path) != body:
        with tempfile.NamedTemporaryFile(mode="w",dir=directory,delete=False) as f:
            f.write(body)
        os.replace(f.name,path)


def exchange(url, info, key, folder):
    opener = build_opener(ProxyHandler({}), Direct())
    headers = {"User-Agent":"Pi-TV-Kiosk/1.0"}
    if url.startswith("https://"):
        headers.update({"CF-Access-Client-Id":ACCESS_ID, "CF-Access-Client-Secret":ACCESS_SECRET})
    with opener.open(Request(url+"/public",headers=headers),timeout=4) as res:
        if json.loads(res.read(512))["public"] != MANAGER:
            raise ValueError("Wrong manager")
    info.update(time=int(time.time()), nonce=secrets.token_hex(16), route="LAN" if url == LOCAL else "Cloudflare")
    msg = folder/"msg"
    msg.write_text(json.dumps(info))
    public = cmd("openssl","pkey","-in",key,"-pubout","-outform","DER")
    signature = cmd("openssl","pkeyutl","-sign","-inkey",key,"-rawin","-in",msg)
    body = dict(message=msg.read_text(),public=base64.b64encode(public).decode(),
                signature=base64.b64encode(signature).decode())
    request = Request(url+"/heartbeat",json.dumps(body).encode(),{**headers,"Content-Type":"application/json"})
    with opener.open(request,timeout=6) as res:
        reply = json.loads(res.read(4096))
    msg.write_text(reply["message"])
    (folder/"pub").write_bytes(base64.b64decode(MANAGER))
    (folder/"sig").write_bytes(base64.b64decode(reply["signature"],validate=True))
    cmd("openssl","pkeyutl","-verify","-pubin","-inkey",folder/"pub","-keyform","DER",
        "-rawin","-in",msg,"-sigfile",folder/"sig")
    response = json.loads(msg.read_text())
    if response["nonce"] != info["nonce"]:
        raise ValueError("Stale command")
    device = hashlib.sha256(public).hexdigest()[:12]
    if os.environ.get("RUNTIME_DIRECTORY")=="/run/tv-kiosk-reporting":
        try:
            registration_screen(response,device,Path("/run/tv-kiosk-reporting"))
        except OSError:
            print("Unable to refresh registration screen")
    print("Kiosk",device,"checked in via",info["route"])
    return response["job"]


def check_in(info, key):
    with tempfile.TemporaryDirectory() as folder:
        for url in reporting_routes():
            try:
                return exchange(url,info,key,Path(folder))
            except (OSError,ValueError,KeyError,TypeError,AttributeError,HTTPException,subprocess.SubprocessError):
                continue
    raise SystemExit("Manager unavailable; retrying on timer")


def identity():
    key = STATE/"device.pem"
    with sites.lock(key):
        if not key.exists():
            with tempfile.TemporaryDirectory(dir=STATE) as tmp:
                new = Path(tmp)/"identity"
                cmd("openssl","genpkey","-algorithm","ED25519","-out",new)
                new.chmod(0o600)
                with new.open("rb") as f:
                    os.fsync(f.fileno())
                os.link(new, key)
    return key


def main():
    os.umask(0o077)
    key = identity()
    ack = STATE/"fleet-result.json"
    previous = state_object(ack.name)
    info = {**report(), **{k:previous[k] for k in ("ack","last_action") if k in previous}}
    if os.getenv("KIOSK_FLEET_VARIANT") == "mom" and not state_object("kiosk.json").get("mom_single_sites"):
        info["hdmi1"] = "Pending migration"
    if info.get("last_action") == "Wi-Fi save requested":
        try:
            network = STATE/"network-status.json"
            if network.stat().st_mtime >= ack.stat().st_mtime-1 and not (STATE/"network-request.json").exists():
                info["last_action"] = "Wi-Fi profile saved" if json.loads(network.read_text())["ok"] else "Wi-Fi save failed"
        except (OSError,KeyError,ValueError,TypeError):
            pass
    try:
        info["transfer"] = envelope.certificate(STATE)
        signal = cmd("nmcli","-t","-f","IN-USE,SIGNAL","device","wifi","list","--rescan","no").decode()
        info["signal"] = next((s[2:]+"%" for s in signal.splitlines() if re.fullmatch(r"\*:\d{1,3}",s)),"—")
    except (OSError,subprocess.SubprocessError):
        pass
    # A stalled dashboard must not prevent the first heartbeat. Conversely,
    # keep migrating locally even when the manager is temporarily offline.
    try:
        job = check_in(info, key)
    finally:
        if os.getenv("KIOSK_FLEET_VARIANT") == "mom":
            try:
                migrate_mom()
            except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError):
                print("Mom layout pending")
    if os.environ.get("RUNTIME_DIRECTORY") == "/run/tv-kiosk-reporting":
        try:
            sites.store(Path("/run/tv-kiosk-reporting/last.json"),
                        dict(route=info["route"], at=int(time.time())))
        except (OSError, KeyError):
            pass
    if job and job != info.get("ack"):
        extra = {}
        try:
            result = apply(job,extra)
        except (OSError,ValueError,RuntimeError,TypeError,KeyError,subprocess.SubprocessError):
            result = "Request failed — check kiosk"
        sites.store(ack,dict(ack=job,last_action=result))
        if extra:
            time.sleep(1.1)
            check_in(dict(info,ack=job,last_action=result,**extra),key)


if __name__ == "__main__":
    main()
