#!/usr/bin/env python3
import hashlib
import hmac
import html
import json
import os
import platform
import re
import runpy
import secrets
import shutil
import socket
import subprocess
import tempfile
import zipfile
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
port_control = runpy.run_path(str(ROOT / "app/ethernet_vpn.py"))
radio_inventory = runpy.run_path(str(ROOT / "scripts/wifi_radios.py"))["public_inventory"]
tail_control = runpy.run_path(str(ROOT / "app/tail_admin.py"))
software_snapshot = runpy.run_path(str(ROOT / "app/software.py"))["snapshot"]
HARDWARE_PROFILE = os.environ.get("KIOSK_HARDWARE_PROFILE", "multi").strip().lower()
KIOSK_VARIANT = os.environ.get("KIOSK_VARIANT", "auto").strip().lower()


def default_config_name(variant, hardware_profile):
    if variant == "mom":
        return "kiosk-mom.json"
    if variant == "baiamonte" or (variant == "auto" and hardware_profile == "zero"):
        return "kiosk-zero.json" if hardware_profile == "zero" else "kiosk-baiamonte.json"
    return "kiosk.json"


DEFAULT_CONFIG_NAME = default_config_name(KIOSK_VARIANT, HARDWARE_PROFILE)
DEFAULT_CONFIG_PATH = ROOT / "config" / DEFAULT_CONFIG_NAME
private_hdmi_status = runpy.run_path(str(ROOT / "scripts" / "hdmi-status.py"))["values"]
STATE_DIR = Path(os.environ.get("KIOSK_STATE_DIR", Path.home() / ".config" / "tv-kiosk"))
CONFIG_PATH = Path(os.environ.get("KIOSK_CONFIG", STATE_DIR / "kiosk.json"))
CREDENTIALS_PATH = Path(os.environ.get("KIOSK_CREDENTIALS", STATE_DIR / "admin.json"))
NETWORK_REQUEST_PATH = STATE_DIR / "network-request.json"
NETWORK_STATUS_PATH = STATE_DIR / "network-status.json"
ACTION_REQUEST_PATH = STATE_DIR / "action-request"
CLOUDCONNEXA_STATUS_PATH = Path(os.environ.get("KIOSK_CLOUDCONNEXA_STATUS", "/run/tv-kiosk/cloudconnexa-status.json"))
SESSION_TTL = 8 * 60 * 60
# The original ARMv6 Pi Zero takes well over 30 seconds at the multi-Pi value.
# Keep the stronger value on Pi 3/4 and use a practical local-admin value on Zero.
PASSWORD_ROUNDS = 40_000 if HARDWARE_PROFILE == "zero" else 260_000
MAX_PAGES = 5
ZOOM_LEVELS = (50, 67, 75, 80, 90, 100, 110, 125, 150, 175, 200)
SESSIONS = {}
SESSION_LOCK = threading.Lock()
FILE_LOCK = threading.Lock()
LOGIN_LOCK = threading.Lock()
LOGIN_FAILURES = {}
LOGIN_WINDOW = 300
LOGIN_LIMIT = 5
# Bounds memory only; never blocks other addresses.
LOGIN_TRACKED = 4096
INITIAL_PASSWORD = CREDENTIALS_PATH.with_name("initial-admin-password")


def atomic_json_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def atomic_text_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(data, encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def default_config():
    with DEFAULT_CONFIG_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


RESOLUTIONS = {"auto":"Auto (preferred)", "720p":"720p · HD", "1080p":"1080p · Full HD",
               "1440p":"1440p · QHD", "2160p":"4K · UHD"}
MOTION = {"auto":"Auto · reduced on Pi 3, full on Pi 4/5", "full":"Full motion", "reduced":"Reduced motion"}


def validate_config(config):
    extra = {k:config[k] for k in ("outputs","mom_single_sites","resolution1","resolution2") if k in config}
    if "motion" in config:
        if not isinstance(config["motion"], str) or config["motion"] not in MOTION:
            raise ValueError("Unsupported motion preference")
        extra["motion"] = config["motion"]
    for key in ("resolution1","resolution2"):
        if extra.get(key,"auto") not in RESOLUTIONS:
            raise ValueError("Unsupported HDMI resolution")
    incoming = list(config.get("pages", []))
    if not incoming or len(incoming) > MAX_PAGES:
        raise ValueError("Pi TV Kiosk supports one to five configured pages")
    original_count = len(incoming)
    while len(incoming) < MAX_PAGES:
        incoming.append({"name": f"Page {len(incoming) + 1}", "url": "", "enabled": False})

    pages = []
    for index, page in enumerate(incoming, 1):
        enabled = bool(page.get("enabled", index <= original_count))
        name = str(page.get("name", "")).strip() or f"Page {index}"
        url = str(page.get("url", "")).strip()
        if len(name) > 80:
            raise ValueError(f"Page {index} name must be 80 characters or fewer")
        if enabled and not url:
            raise ValueError(f"Page {index} needs a URL before it can be enabled")
        if url:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"Page {index} has an invalid URL")
        pages.append({"name": name, "url": url, "enabled": enabled})
    if not any(page["enabled"] for page in pages):
        raise ValueError("At least one page must be enabled")

    interval = int(config.get("rotation_seconds", 45))
    if not 5 <= interval <= 3600:
        raise ValueError("Rotation time must be between 5 and 3600 seconds")
    port = int(config.get("listen_port", os.environ.get("KIOSK_PORT", "8999")))
    if not 1024 <= port <= 65535:
        raise ValueError("Web port must be between 1024 and 65535")
    transition = float(config.get("transition_seconds", 0.7))
    if not 0 <= transition <= 5:
        raise ValueError("Transition time must be between 0 and 5 seconds")
    title = str(config.get("title", "Pi TV Kiosk")).strip()
    if not title or len(title) > 80:
        raise ValueError("Display title must be between 1 and 80 characters")
    background = str(config.get("background", "#080706")).strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", background):
        raise ValueError("Background must be a six-digit color such as #080706")
    theme = str(config.get("theme", "rahamin"))
    if theme not in ("rahamin", "midnight", "coastal"):
        theme = "rahamin"
    zoom_percent = int(config.get("zoom_percent", 100))
    if zoom_percent not in ZOOM_LEVELS:
        raise ValueError("Zoom must be one of the available levels")
    audio_volume = int(config.get("audio_volume", 60))
    if not 0 <= audio_volume <= 100:
        raise ValueError("HDMI audio volume must be between 0 and 100")
    secondary_display_url = str(config.get("secondary_display_url", "http://192.168.0.10:8123")).strip()
    parsed_secondary = urlparse(secondary_display_url)
    if parsed_secondary.scheme not in ("http", "https") or not parsed_secondary.netloc:
        raise ValueError("The Baiamonte second-display URL must be a valid HTTP or HTTPS address")
    secondary_zoom_percent = int(config.get("secondary_zoom_percent", 100))
    if secondary_zoom_percent not in ZOOM_LEVELS:
        raise ValueError("The Baiamonte second-display zoom must be one of the available levels")
    return {
        **extra,
        "title": title,
        "listen_port": port,
        "rotation_seconds": interval,
        "transition_seconds": transition,
        "show_status": bool(config.get("show_status", True)),
        "background": background,
        "theme": theme,
        "zoom_percent": zoom_percent,
        "audio_enabled": bool(config.get("audio_enabled", True)),
        "audio_volume": audio_volume,
        "secondary_display_enabled": bool(config.get("secondary_display_enabled", False)),
        "secondary_display_url": secondary_display_url,
        "secondary_zoom_percent": secondary_zoom_percent,
        "setup_complete": bool(config.get("setup_complete", True)),
        "pages": pages,
    }


def load_config():
    with FILE_LOCK:
        if not CONFIG_PATH.exists():
            atomic_json_write(CONFIG_PATH, validate_config(default_config()))
        with CONFIG_PATH.open(encoding="utf-8") as handle:
            raw = json.load(handle)
        clean = validate_config(raw)
        return clean


def save_config(config):
    clean = validate_config(config)
    with FILE_LOCK:
        atomic_json_write(CONFIG_PATH, clean)
    return clean


def password_record(username, password):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ROUNDS)
    return {"username": username, "rounds": PASSWORD_ROUNDS, "salt": salt.hex(), "password_hash": digest.hex()}


def load_credentials(*, startup=False):
    with FILE_LOCK:
        if CREDENTIALS_PATH.exists():
            record = json.loads(CREDENTIALS_PATH.read_text(encoding="utf-8"))
            if not startup or record["username"] != "admin" or not matches(record, "admin", "admin"):
                return record
        password = secrets.token_urlsafe(24)
        record = password_record("admin", password)
        INITIAL_PASSWORD.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=INITIAL_PASSWORD.parent, delete=False) as f:
            f.write(password + "\n")
        os.replace(f.name, INITIAL_PASSWORD)
        atomic_json_write(CREDENTIALS_PATH, record)
        return record


def matches(record, username, password):
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(record["salt"]), int(record["rounds"])).hex()
    # compare_digest rejects non-ASCII str values with TypeError; compare bytes.
    valid = (hmac.compare_digest(username.encode(), str(record["username"]).encode())
             and hmac.compare_digest(digest.encode(), str(record["password_hash"]).encode()))
    return valid


def check_credentials(username, password):
    record = load_credentials()
    valid = matches(record, username, password) and (username, password) != ("admin", "admin")
    # Transparently resize existing credentials after the next successful sign-in.
    # The username and password remain unchanged.
    if valid and int(record["rounds"]) != PASSWORD_ROUNDS:
        with FILE_LOCK:
            atomic_json_write(CREDENTIALS_PATH, password_record(record["username"], password))
    return valid


def login_attempt(peer, username, password):
    # Reserve an attempt before hashing so concurrent requests cannot bypass the limit.
    with LOGIN_LOCK:
        now = time.monotonic()
        for address, attempts in list(LOGIN_FAILURES.items()):
            attempts[:] = [t for t in attempts if t > now - LOGIN_WINDOW]
            if not attempts:
                del LOGIN_FAILURES[address]
        # Limit each address on its own. A shared cap would let failures from
        # other addresses lock the administrator out.
        if len(LOGIN_FAILURES.get(peer, ())) >= LOGIN_LIMIT:
            return 429
        if peer not in LOGIN_FAILURES and len(LOGIN_FAILURES) >= LOGIN_TRACKED:
            del LOGIN_FAILURES[min(LOGIN_FAILURES, key=lambda address: LOGIN_FAILURES[address][-1])]
        LOGIN_FAILURES.setdefault(peer, []).append(now)
    if not check_credentials(username, password):
        return 401
    with LOGIN_LOCK:
        LOGIN_FAILURES.pop(peer, None)
    return 200


def change_credentials(current_password, username, password, confirmation):
    current = load_credentials()
    if not check_credentials(current["username"], current_password):
        raise ValueError("Current password is incorrect")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        raise ValueError("Username must be 3–32 letters, numbers, dots, dashes, or underscores")
    if len(password) < 12:
        raise ValueError("New password must be at least 12 characters")
    if password != confirmation:
        raise ValueError("New passwords do not match")
    with FILE_LOCK:
        atomic_json_write(CREDENTIALS_PATH, password_record(username, password))
        INITIAL_PASSWORD.unlink(missing_ok=True)
    with SESSION_LOCK:
        SESSIONS.clear()


def new_session(username):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with SESSION_LOCK:
        SESSIONS[token] = {"username": username, "csrf": csrf, "expires": time.time() + SESSION_TTL}
    return token, csrf


def get_session(cookie_header):
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header or "")
        token = cookie["kiosk_session"].value
    except (KeyError, ValueError):
        return None
    with SESSION_LOCK:
        session = SESSIONS.get(token)
        if not session or session["expires"] < time.time():
            SESSIONS.pop(token, None)
            return None
        session["expires"] = time.time() + SESSION_TTL
        return {**session, "token": token}


def run_command(command, timeout=3):
    try:
        environment = os.environ.copy()
        environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False, env=environment)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def human_duration(seconds):
    seconds = int(seconds)
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, _seconds = divmod(seconds, 60)
    return " ".join(part for part in (f"{days}d" if days else "", f"{hours}h" if hours else "", f"{minutes}m") if part) or "under 1m"


def read_meminfo():
    values = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, value = line.split(":", 1)
            values[key] = int(value.strip().split()[0]) * 1024
    except (OSError, ValueError):
        pass
    return values


def current_browser_page():
    if HARDWARE_PROFILE == "zero":
        try:
            return active_pages(load_config())[0]["name"]
        except (OSError, ValueError, IndexError, json.JSONDecodeError):
            return "Not available"
    try:
        with urlopen("http://127.0.0.1:9222/json/list", timeout=2) as response:
            targets = json.load(response)
        return next(target.get("url", "") for target in targets if target.get("type") == "page")
    except (OSError, URLError, ValueError, StopIteration):
        return "Not available"


def system_snapshot():
    mem = read_meminfo()
    total = mem.get("MemTotal", 0)
    available = mem.get("MemAvailable", 0)
    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    disk = shutil.disk_usage("/")
    try:
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        uptime = 0
    try:
        temperature = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
    except (OSError, ValueError):
        temperature = 0
    model = "Raspberry Pi"
    try:
        model = Path("/proc/device-tree/model").read_bytes().rstrip(b"\0").decode()
    except OSError:
        pass
    nm = run_command(["nmcli", "-t", "-f", "GENERAL.CONNECTION,GENERAL.HWADDR,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS", "device", "show", "wlan0"])
    network = {}
    for line in nm.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            network.setdefault(key, []).append(value)
    wifi = run_command(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "no"])
    active_wifi = next((line for line in wifi.splitlines() if line.startswith("*:")), "")
    wifi_parts = active_wifi.split(":")
    ethernet_device = network_device("ethernet", "eth0")
    ethernet_connection = run_command(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", ethernet_device])
    ipv4_addresses = [address for address in run_command(["hostname", "-I"]).split() if ":" not in address]
    services = {name: run_command(["systemctl", "is-active", name]) or "unknown" for name in ("tv-kiosk-web.service", "tv-kiosk-update.timer")}
    remote = "Connected" if Path("/dev/cec0").exists() else "HDMI-CEC unavailable"
    audio = run_command(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]) or "Unavailable"
    commit = run_command(["git", "-c", "safe.directory=/opt/tv-kiosk", "-C", "/opt/tv-kiosk", "rev-parse", "--short", "HEAD"])
    load = os.getloadavg()
    hdmi_connectors = []
    for status_path in sorted(Path("/sys/class/drm").glob("card*-HDMI-A-*/status")):
        try:
            hdmi_connectors.append(f"{status_path.parent.name.split('-', 1)[-1]}: {status_path.read_text().strip()}")
        except OSError:
            pass
    try:
        vpn_data = json.loads(CLOUDCONNEXA_STATUS_PATH.read_text(encoding="utf-8"))
        vpn_status = f"{vpn_data.get('state', 'Unknown')} · {vpn_data.get('detail', '')}".strip(" ·")
    except (OSError, ValueError, json.JSONDecodeError):
        vpn_status = "Not configured"
    return {
        "hostname": socket.gethostname(),
        "model": model,
        "kernel": platform.release(),
        "uptime": human_duration(uptime),
        "temperature": f"{temperature:.1f}°C" if temperature else "Unavailable",
        "load": f"{load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}",
        "memory": f"{(total - available) / 1048576:.0f} MB used / {available / 1048576:.0f} MB available" if total else "Unavailable",
        "swap": f"{(swap_total - swap_free) / 1048576:.0f} MB used / {swap_free / 1048576:.0f} MB available" if swap_total else "Disabled",
        "disk": f"{disk.used / 1073741824:.1f} GB used / {disk.free / 1073741824:.1f} GB available",
        "connection": (network.get("GENERAL.CONNECTION", [""])[0] or "Not connected"),
        "ssid": wifi_parts[1] if len(wifi_parts) > 1 else (network.get("GENERAL.CONNECTION", [""])[0] or "Unavailable"),
        "signal": f"{wifi_parts[2]}%" if len(wifi_parts) > 2 and wifi_parts[2] else "Unavailable",
        "security": wifi_parts[3] if len(wifi_parts) > 3 else "Unavailable",
        "address": ", ".join(ipv4_addresses) or "Unavailable",
        "ethernet": f"{ethernet_device} · {ethernet_connection}" if ethernet_connection and ethernet_connection != "--" else "Not connected",
        "gateway": ", ".join(network.get("IP4.GATEWAY", [])) or "Unavailable",
        "dns": ", ".join(value for key, values in network.items() if key.startswith("IP4.DNS") for value in values) or "Unavailable",
        "mac": ", ".join(network.get("GENERAL.HWADDR", [])) or "Unavailable",
        "current_page": current_browser_page(),
        "web_service": services["tv-kiosk-web.service"],
        "updater": services["tv-kiosk-update.timer"],
        "cloudconnexa": vpn_status,
        "remote": remote,
        "audio": audio.replace("Volume: ", ""),
        "commit": commit or "Unavailable",
        "profile": "Pi Zero · Baiamonte single page" if HARDWARE_PROFILE == "zero" else "Multi-page Raspberry Pi",
        "hdmi_outputs": ", ".join(hdmi_connectors) or "Unavailable",
        **private_hdmi_status(STATE_DIR),
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }


def test_page(url):
    started = time.monotonic()
    try:
        request = Request(url, headers={"User-Agent": "Rahamin-Kiosk/1.0", "Range": "bytes=0-1023"})
        with urlopen(request, timeout=8) as response:
            status = response.status
            response.read(1024)
        return {"ok": 200 <= status < 400, "status": status, "latency_ms": round((time.monotonic() - started) * 1000), "message": "Page responded"}
    except HTTPError as exc:
        return {"ok": False, "status": exc.code, "latency_ms": round((time.monotonic() - started) * 1000), "message": str(exc.reason)}
    except (OSError, URLError) as exc:
        return {"ok": False, "status": 0, "latency_ms": round((time.monotonic() - started) * 1000), "message": str(exc.reason if isinstance(exc, URLError) else exc)}


def nm_value(connection, field):
    return run_command(["nmcli", "-g", field, "connection", "show", connection]) if connection else ""


def connection_name(device, connection_type):
    active = run_command(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", device])
    if active and active != "--":
        return active
    for line in run_command(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"]).splitlines():
        name, _, kind = line.partition(":")
        if kind == connection_type:
            return name
    return ""


def network_device(connection_type, fallback):
    for line in run_command(["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"]).splitlines():
        device, _, kind = line.partition(":")
        if kind == connection_type:
            return device
    return fallback


def network_configuration():
    devices = run_command(["nmcli", "-t", "-f", "DEVICE,TYPE,CONNECTION", "device", "status"])
    connections = run_command(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])

    def active_connection(kind, fallback_kind):
        for line in devices.splitlines():
            parts = line.split(":", 2)
            if len(parts) == 3 and parts[1] == kind and parts[2] and parts[2] != "--":
                return parts[2]
        for line in connections.splitlines():
            name, _, connection_kind = line.partition(":")
            if connection_kind == fallback_kind:
                return name
        return ""

    def properties(connection):
        values = {}
        if connection:
            for line in run_command(["nmcli", "-t", "connection", "show", connection]).splitlines():
                key, separator, value = line.partition(":")
                if separator:
                    values[key] = value
        return values

    wifi_values = properties(active_connection("wifi", "802-11-wireless"))
    ethernet_values = properties(active_connection("ethernet", "802-3-ethernet"))
    wifi_security = wifi_values.get("802-11-wireless-security.key-mgmt", "")

    def value(values, field, default=""):
        return values.get(field, default)

    return {
        "hostname": socket.gethostname(),
        "wifi_enabled": run_command(["nmcli", "radio", "wifi"]) == "enabled",
        "wifi_autoconnect": value(wifi_values, "connection.autoconnect") != "no",
        "wifi_ssid": value(wifi_values, "802-11-wireless.ssid"),
        "wifi_password": "",
        "wifi_security": "open" if not wifi_security else "wpa-psk",
        "wifi_mac_policy": value(wifi_values, "802-11-wireless.cloned-mac-address") or "preserve",
        "wifi_ipv4_mode": value(wifi_values, "ipv4.method") or "auto",
        "wifi_ipv4_address": value(wifi_values, "ipv4.addresses"),
        "wifi_ipv4_gateway": value(wifi_values, "ipv4.gateway"),
        "wifi_ipv4_dns": value(wifi_values, "ipv4.dns").replace(";", ","),
        "wifi_ipv6_mode": value(wifi_values, "ipv6.method") or "auto",
        "wifi_ipv6_address": value(wifi_values, "ipv6.addresses"),
        "wifi_ipv6_gateway": value(wifi_values, "ipv6.gateway"),
        "wifi_ipv6_dns": value(wifi_values, "ipv6.dns").replace(";", ","),
        "ethernet_enabled": value(ethernet_values, "connection.autoconnect") != "no",
        "ethernet_ipv4_mode": value(ethernet_values, "ipv4.method") or "auto",
        "ethernet_ipv4_address": value(ethernet_values, "ipv4.addresses"),
        "ethernet_ipv4_gateway": value(ethernet_values, "ipv4.gateway"),
        "ethernet_ipv4_dns": value(ethernet_values, "ipv4.dns").replace(";", ","),
        "ethernet_ipv6_mode": value(ethernet_values, "ipv6.method") or "auto",
        "ethernet_ipv6_address": value(ethernet_values, "ipv6.addresses"),
        "ethernet_ipv6_gateway": value(ethernet_values, "ipv6.gateway"),
        "ethernet_ipv6_dns": value(ethernet_values, "ipv6.dns").replace(";", ","),
    }


def send_tv_keyboard(text="", key=""):
    if len(text) > 256:
        raise ValueError("TV keyboard text is limited to 256 characters")
    allowed_keys = {"tab": "Tab", "enter": "Return", "escape": "Escape", "backspace": "BackSpace", "left": "Left", "right": "Right", "up": "Up", "down": "Down"}
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    environment.setdefault("WAYLAND_DISPLAY", "wayland-0")
    if text:
        subprocess.run(["wtype", text], check=True, timeout=5, env=environment)
    elif key in allowed_keys:
        name = allowed_keys[key]
        subprocess.run(["wtype", "-P", name, "-p", name], check=True, timeout=5, env=environment)
    else:
        raise ValueError("Unknown TV keyboard command")


def validate_network_request(form):
    data = {
        "hostname": form.get("hostname", "").strip(),
        "wifi_enabled": form.get("wifi_enabled") == "on",
        "wifi_autoconnect": form.get("wifi_autoconnect") == "on",
        "wifi_ssid": form.get("wifi_ssid", "").strip(),
        "wifi_password": form.get("wifi_password", ""),
        "wifi_security": form.get("wifi_security", "wpa-psk"),
        "wifi_mac_policy": form.get("wifi_mac_policy", "preserve"),
        "ethernet_enabled": form.get("ethernet_enabled") == "on",
    }
    for prefix in ("wifi_ipv4", "wifi_ipv6", "ethernet_ipv4", "ethernet_ipv6"):
        data[f"{prefix}_mode"] = form.get(f"{prefix}_mode", "auto")
        data[f"{prefix}_address"] = form.get(f"{prefix}_address", "").strip()
        data[f"{prefix}_gateway"] = form.get(f"{prefix}_gateway", "").strip()
        data[f"{prefix}_dns"] = form.get(f"{prefix}_dns", "").strip()
    if not re.fullmatch(r"(?=.{1,63}$)[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", data["hostname"]):
        raise ValueError("Hostname must contain only letters, numbers, and internal dashes")
    if not 1 <= len(data["wifi_ssid"]) <= 32:
        raise ValueError("Wi-Fi SSID must be 1–32 characters")
    if data["wifi_security"] not in ("wpa-psk", "open"):
        raise ValueError("Unknown Wi-Fi security mode")
    if data["wifi_password"] and not (8 <= len(data["wifi_password"]) <= 63
                                      and data["wifi_password"].isascii() and data["wifi_password"].isprintable()):
        raise ValueError("Wi-Fi password must be 8–63 standard keyboard characters")
    if data["wifi_mac_policy"] not in ("preserve", "permanent", "random"):
        raise ValueError("Unknown Wi-Fi MAC policy")
    for prefix in ("wifi_ipv4", "ethernet_ipv4"):
        if data[f"{prefix}_mode"] not in ("auto", "manual"):
            raise ValueError("IPv4 mode must be automatic or manual")
        if data[f"{prefix}_mode"] == "manual" and not data[f"{prefix}_address"]:
            raise ValueError("A static IPv4 address with prefix is required")
    for prefix in ("wifi_ipv6", "ethernet_ipv6"):
        if data[f"{prefix}_mode"] not in ("auto", "manual", "disabled"):
            raise ValueError("IPv6 mode must be automatic, manual, or disabled")
        if data[f"{prefix}_mode"] == "manual" and not data[f"{prefix}_address"]:
            raise ValueError("A static IPv6 address with prefix is required")
    return data


def page_shell(title, content):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" type="image/svg+xml" href="/pi-tv-kiosk.svg"><title>{html.escape(title)}</title><style>
:root{{--ink:#171f22;--navy:#101c24;--blue:#1c5366;--gold:#d3a94f;--teal:#3d7d7a;--paper:#fbfcfa;--line:#d8e0dd;--muted:#617075;--good:#2f7653;--danger:#9b3d35}}
*{{box-sizing:border-box}}body{{margin:0;background:linear-gradient(140deg,#0c171d,#18323b 55%,#355d59);color:var(--ink);font:15px/1.45 system-ui,-apple-system,sans-serif;min-height:100vh}}
.top{{position:sticky;top:0;z-index:10;background:#09151bdd;border-bottom:1px solid #d3a94f55;color:white;padding:18px max(22px,calc((100% - 1180px)/2));display:flex;align-items:center;justify-content:space-between;backdrop-filter:blur(12px)}}
.brand small,.eyebrow{{display:block;color:var(--gold);letter-spacing:.18em;font-size:10px;font-weight:900}}.brand strong{{font:700 24px Georgia,serif}}.top a{{color:#f7dfaa;text-decoration:none;margin-left:18px;font-weight:700}}
main{{max-width:1180px;margin:25px auto;padding:0 18px 50px}}.hero{{color:white;margin:5px 0 22px}}h1{{font:700 clamp(30px,5vw,50px)/1.05 Georgia,serif;margin:7px 0}}.hero p{{color:#d7e2e1;max-width:780px}}
.card{{background:var(--paper);border:1px solid #ffffff66;border-radius:16px;box-shadow:0 16px 45px #0004;margin:17px 0;overflow:hidden}}.card-head{{padding:18px 22px;border-bottom:1px solid var(--line);background:linear-gradient(90deg,#eef4f1,#fff)}}.card-head h2{{font:700 23px Georgia,serif;margin:2px 0}}.body{{padding:21px 22px}}
.grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}}.stats{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}}.stat{{background:#eef3f1;border:1px solid #d8e2df;border-radius:11px;padding:13px}}.stat small{{display:block;color:var(--muted);font-size:10px;font-weight:900;letter-spacing:.1em}}.stat b{{display:block;margin-top:4px;overflow-wrap:anywhere}}.wide{{grid-column:1/-1}}
label{{font-size:12px;font-weight:850;color:#43545a;letter-spacing:.02em}}input,select{{display:block;width:100%;margin-top:6px;border:1px solid #bdcbc8;border-radius:8px;background:white;padding:11px;font:inherit;color:#172025}}input:focus,select:focus{{outline:3px solid #3d7d7a33;border-color:var(--teal)}}
.page-row{{display:grid;grid-template-columns:auto .65fr 1.45fr auto;gap:12px;align-items:end;padding:15px 0;border-bottom:1px solid #dce5e2}}.page-row:last-child{{border-bottom:0}}.page-number{{align-self:center;width:35px;height:35px;border-radius:50%;display:grid;place-items:center;background:var(--navy);color:white;font-weight:900}}.page-tools{{display:flex;gap:7px;align-items:center;padding-bottom:1px}}.test-result{{font-size:12px;min-width:75px;color:var(--muted)}}
.actions{{display:flex;gap:10px;align-items:center;justify-content:flex-end;margin-top:18px;flex-wrap:wrap}}button,.button{{border:0;border-radius:8px;background:var(--blue);color:white;padding:11px 16px;font-weight:850;cursor:pointer;text-decoration:none}}button.gold{{background:var(--gold);color:#1e180d}}button.secondary,.button.secondary{{background:#e3ece9;color:#24424a}}button.danger{{background:var(--danger)}}.note{{color:var(--muted);font-size:12px}}.flash{{padding:13px 16px;border-radius:9px;background:#dceee4;color:#23583d;margin:14px 0}}.flash.error{{background:#f4dedb;color:var(--danger)}}.check{{display:flex;align-items:center;gap:8px;white-space:nowrap}}.check input{{width:auto;margin:0}}.status-good{{color:var(--good)}}.status-bad{{color:var(--danger)}}footer{{color:#cbd9d7;text-align:center;font-size:12px;margin-top:27px}}
@media(max-width:900px){{.stats{{grid-template-columns:repeat(2,1fr)}}.page-row{{grid-template-columns:auto 1fr}}.page-row label:nth-of-type(2),.page-tools{{grid-column:2}}}}@media(max-width:650px){{.grid,.stats{{grid-template-columns:1fr}}.top{{align-items:flex-start;gap:12px;flex-direction:column}}.actions{{flex-direction:column}}button,.button{{width:100%;text-align:center}}}}
summary{{cursor:pointer;font-weight:700;padding:12px 0;min-height:46px}}
#software details{{border-top:1px solid var(--line);margin-top:10px}}
#software input{{margin-bottom:12px}}
@media(max-width:650px){{
.top{{padding:10px 14px 0;gap:2px}}.top nav{{display:flex;width:100%;justify-content:space-between}}.top a{{margin:0;padding:12px 0}}
main{{margin:14px auto;padding:0 10px max(48px,env(safe-area-inset-bottom));overflow-wrap:anywhere}}
.card-head,.body{{padding:14px}}.card,.hero{{margin:12px 0}}
.stats{{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}}.stat{{padding:9px}}.stat small{{letter-spacing:.04em;font-size:12px}}
.grid,.page-row{{grid-template-columns:minmax(0,1fr)}}.page-row label:nth-of-type(2),.page-tools{{grid-column:1}}
.grid>*,.page-row>*,form,input,select{{min-width:0;max-width:100%}}.check{{white-space:normal;min-height:44px}}.check input{{flex-shrink:0}}
input,select,button,.button{{font-size:16px;min-height:44px}}input[type=checkbox]{{min-height:0}}
.actions,.page-tools{{align-items:stretch;flex-wrap:wrap}}.page-tools>*{{flex:1 1 38%}}
.actions form{{width:100%}}.note,label{{font-size:14px}}#samsung{{scroll-margin-top:125px}}
}}
</style></head><body><header class="top"><div class="brand" style="display:flex;align-items:center;gap:10px"><img src="/pi-tv-kiosk.svg" width="46" height="46" alt=""><div><small>Miami Shores Residence</small><strong>Pi TV Kiosk</strong></div></div><nav><a href="/tv" target="_blank">Open display</a><a href="/admin/config.json">Backup</a><a href="/admin/logout">Sign out</a></nav></header>{content}</body></html>"""


def login_page(message=""):
    notice = f'<div class="flash error">{html.escape(message)}</div>' if message else ""
    content = f"""<main style="max-width:520px"><section class="hero"><span class="eyebrow">SECURE LOCAL CONTROL</span><h1>Pi TV Kiosk</h1><p>Sign in to manage the Samsung TV display.</p></section><section class="card"><div class="card-head"><h2>Administrator sign in</h2></div><div class="body">{notice}<form method="post" action="/admin/login"><label>Username<input name="username" autocomplete="username" required autofocus></label><br><label>Password<input type="password" name="password" autocomplete="current-password" required></label><div class="actions"><button class="gold" type="submit">Sign in</button></div></form></div></section><footer>Pi TV Kiosk secure local administration</footer></main>"""
    return page_shell("Pi TV Kiosk sign in", content)


def setup_page(config):
    snapshot = system_snapshot()
    port = int(config["listen_port"])
    addresses = run_command(["hostname", "-I"]).split()
    links = "".join(f'<div class="stat"><small>ADMIN ADDRESS</small><b>http://{html.escape(address)}:{port}/admin</b></div>' for address in addresses if ":" not in address)
    if not links:
        links = '<div class="stat"><small>NETWORK</small><b>Waiting for a DHCP address…</b></div>'
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="10"><link rel="icon" type="image/svg+xml" href="/pi-tv-kiosk.svg"><title>Configure Pi TV Kiosk</title><style>html,body{{margin:0;min-height:100%;background:linear-gradient(135deg,#071219,#173640 60%,#35625d);color:white;font:22px/1.45 system-ui,sans-serif}}main{{max-width:1300px;margin:auto;padding:7vh 6vw}}.eyebrow{{color:#d3a94f;letter-spacing:.2em;font-size:15px;font-weight:900}}h1{{font:700 clamp(50px,7vw,92px)/1 Georgia,serif;margin:18px 0}}p{{color:#d7e5e3;max-width:1050px}}.steps{{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;margin:40px 0}}.step,.stat{{background:#fff;color:#15252a;border-radius:16px;padding:25px;box-shadow:0 15px 40px #0005}}.step b{{display:block;color:#1c5366;font-size:28px;margin-bottom:8px}}.addresses{{display:grid;grid-template-columns:repeat(2,1fr);gap:16px}}.stat small{{display:block;color:#627579;font-size:13px;font-weight:900;letter-spacing:.12em}}.stat b{{display:block;color:#17252a;font-size:25px;overflow-wrap:anywhere}}footer{{margin-top:35px;color:#b9cfcb}}@media(max-width:800px){{.steps,.addresses{{grid-template-columns:1fr}}}}</style></head><body><main><img src="/pi-tv-kiosk.svg" width="78" height="78" alt=""><span class="eyebrow">Miami Shores Residence • NO KEYBOARD REQUIRED</span><h1>Configure Pi TV Kiosk</h1><p>Ethernet and Wi‑Fi use DHCP automatically. Connect a phone or computer to the same network, then open one of the admin addresses shown below.</p><div class="steps"><div class="step"><b>1. Connect</b>Plug in Ethernet, or use either preloaded <strong>Home</strong> or <strong>Baiamonte</strong> Wi‑Fi.</div><div class="step"><b>2. Sign in</b>Open the admin page and use the login supplied with this image. Without one, read <strong>~/.config/tv-kiosk/initial-admin-password</strong> over SSH; the username is <strong>admin</strong>.</div><div class="step"><b>3. Save</b>Configure the network and display, change the password, then save the settings.</div></div><div class="addresses">{links}<div class="stat"><small>HOSTNAME</small><b>http://{html.escape(snapshot['hostname'])}.local:{port}/admin</b></div></div><footer>This screen refreshes every 10 seconds and disappears after setup is saved.</footer></main></body></html>'''


def stat_card(label, value, key=""):
    return f'<div class="stat"{f" data-status=\"{key}\"" if key else ""}><small>{html.escape(label)}</small><b>{html.escape(str(value))}</b></div>'


COLORS = {"red":"kiosk_home","green":"status_menu","yellow":"status_pi","blue":"status_hdmi"}
SHORTCUTS = {"kiosk_home":"Choose dashboard", "status_menu":"Update & reboot menu",
             "status_pi":"Pi information","status_hdmi":"HDMI diagnostics",
             "toggle_panel":"Dashboard controls","close_panel":"Close controls",
             "play_pause":"Play / pause","zoom_reset":"Reset browser zoom","disabled":"No action"}
SPEEDS = {"250":"Fast","350":"Standard","600":"Slow"}
PROFILES = {"auto":"Auto · learn from buttons","classic":"Samsung Classic · Info","smart":"Samsung Smart Remote · Play/Pause"}


def save_remote(form):
    profile = form.get("profile","auto")
    values = [form.get(key) for key in COLORS]
    speed = form.get("speed")
    enabled = form.get("enabled","off")
    if form.get("restore") == "yes":
        profile = "auto"
        values, speed, enabled = list(COLORS.values()), "350", "on"
    if profile not in PROFILES or speed not in SPEEDS or enabled not in ("on","off") or any(v not in SHORTCUTS for v in values):
        raise ValueError("Choose a supported Samsung shortcut and repeat speed.")
    atomic_text_write(STATE_DIR/"remote-controls"," ".join([enabled,speed,*values])+"\n")
    atomic_text_write(STATE_DIR/"remote-profile",profile+"\n")


def ethernet_panel(session):
    ts = tail_control["status"]()
    stats = "".join(f'<div><small>{label}</small><br>{html.escape(ts["tailscale_"+key])}</div>'
        for key,label in [("state","Tailscale"),("name","Device"),("ip","VPN address"),("version","Version"),("exit","Miami exit"),("test","Last test")]
        if ts["tailscale_"+key])
    buttons = "".join(f'<button type="submit" name="action" value="{action}">{action.title()}</button>'
        for action in tail_control["ACTIONS"] if (action=="enable") != ts["tailscale_enabled"])
    info = port_control["status"]()
    enabled = info["ethernet_vpn_ready"]
    mode = info["ethernet_vpn"]
    radio_states={"capable":"Hotspot capable","unknown":"Unknown","unavailable":"Unavailable","storage":"USB storage mode",
                  "no-interface":"Check driver","no-ap":"No AP mode","incompatible":"Requires 2.4 GHz and WPA2"}
    adapters="".join("<li>"+html.escape(" · ".join(filter(None,[
        "USB" if r["kind"]=="usb" else "Built-in",r["name"],r["driver"],r["usb"],
        r["bands"]+" GHz" if r["bands"] else "",radio_states[r["status"]]])))+"</li>"
        for r in radio_inventory())
    ap=info.get("sharing_v")=="1"
    radios="".join(f'<option value="{key}"{" selected" if info.get("sharing_radio")==key else ""}>{html.escape(label)}</option>'
                   for key,label in port_control["RADIOS"].items())
    sharing=f"""<label>Connection<select name="radio">{radios}</select></label>
    <label>Hotspot name<input name="ssid" maxlength="32" value="{html.escape(info.get('sharing_ssid','Home'))}"></label>
    <label>Hotspot password · required when enabling Wi-Fi sharing<input name="password" type="password" autocomplete="new-password" minlength="8" maxlength="63"></label>
    <p>Auto prefers a supported USB radio. A hotspot may replace the Wi-Fi connection. Use Ethernet for setup.</p>""" if ap else ""
    choices = "".join(f'<option value="{key}"{" selected" if key==mode else ""}{" disabled" if not (enabled or ap) and key!="off" else ""}>{html.escape(label)}</option>'
                      for key,label in port_control["MODES"].items())
    return f"""<section class="card"><div class="card-head"><h2>Tailscale · Miami</h2></div>
    <form class="body" method="post" action="/admin/tailscale">
    <input type="hidden" name="csrf" value="{session['csrf']}">
    <div class="grid">{stats}</div>
    <p>Use Miami HA → Pi TV Kiosk for secure sign-in. Reconnecting, disabling or signing out stops Ethernet sharing.</p>
    <label class="check"><input type="checkbox" name="confirm">Confirm disconnect or sign out</label>
    <div class="actions">{buttons}</div></form></section>
    <section class="card"><div class="card-head"><h2>VPN sharing</h2></div>
    <form class="body" method="post" action="/admin/ethernet-vpn">
    <input type="hidden" name="csrf" value="{session['csrf']}">
    <strong>{html.escape(info['ethernet_vpn_status'])}</strong>
    <h3>Wi-Fi adapters</h3><ul>{adapters or '<li>No radio reported</li>'}</ul>
    <p>Hotspots use 2.4 GHz. Capability does not mean sharing is active.</p>
    <p>Internet only blocks private networks. Full access includes Miami and the local network.</p>
    {sharing}
    <label>Access<select name="mode">{choices}</select></label>
    <label class="check"><input type="checkbox" name="isolated">I’ll unplug Ethernet before enabling, then connect one device directly, never a router or switch.</label>
    <div class="actions"><button type="submit"{" disabled" if not (enabled or ap) and mode=="off" else ""}>Apply VPN sharing</button></div>
    </form></section>"""


def remote_panel(session):
    hints=[]
    for offset in range(2):
        try:
            value=(STATE_DIR/f"remote-detected-{offset}").read_text().strip()
            if value in ("classic","smart"):
                hints.append(f"HDMI {offset+1}: likely {value.title()}")
        except OSError:
            pass
    try:
        profile=(STATE_DIR/"remote-profile").read_text().strip()
    except OSError:
        profile="auto"
    try:
        enabled, speed, *values = (STATE_DIR/"remote-controls").read_text().split()
        if len(values)!=4 or speed not in SPEEDS or any(v not in SHORTCUTS for v in values):
            raise ValueError()
    except (OSError,ValueError):
        enabled,speed,values = "on","350",list(COLORS.values())
    def choices(name, title, options, selected):
        items = "".join(f'<option value="{key}"{" selected" if key==selected else ""}>{html.escape(label)}</option>'
                        for key,label in options.items())
        return f'<label>{title}<select name="{name}">{items}</select></label>'
    controls = "".join(choices(key,key.title()+" button",SHORTCUTS,value) for key,value in zip(COLORS,values))
    try:
        last = (STATE_DIR/"remote-last.status").read_text().strip()[:100]
    except OSError:
        last = "No button reported yet"
    return f'''<form method="post" action="/admin/remote" id="samsung">
    <input type="hidden" name="csrf" value="{html.escape(session['csrf'], quote=True)}">
    <h3>Samsung remote · Anynet+ (HDMI-CEC)</h3>
    <p>Last input: {html.escape(last)}</p>
    <p>{" · ".join(hints) or "Model unknown · using standard keys in Auto"}. Auto learns from key patterns, not a model ID.</p>
    <div class="grid"><label class="check"><input type="checkbox" name="enabled"{" checked" if enabled=="on" else ""}>Enable remote input</label>
    {choices("profile","Remote type",PROFILES,profile)}
    {choices("speed","Button repeat speed",SPEEDS,speed)}{controls}</div>
    <p>Classic uses Info and Smart uses Play/Pause to choose a dashboard. Auto keeps their original actions. Use arrows, OK and Back.</p>
    <p>On a Samsung Smart Remote, press 123 / colors, then choose a color. Only keys forwarded by the TV work. Back closes controls.</p>
    <div class="actions"><button class="secondary" name="restore" value="yes" type="submit">Restore defaults</button>
    <button type="submit">Save remote settings</button></div></form>'''


def software_panel(snapshot, session):
    info = software_snapshot(STATE_DIR)
    keys = (("OS","os"), ("Kernel","kernel"), ("Browser package","browser_version"),
            ("Browser","browser"), ("Admin","web"), ("Reporting timer","reporting"),
            ("Remote","remote"), ("Proxy","proxy"), ("Update timer","updater"),
            ("Last check result","update_state"), ("Last offered","offered"), ("Source","source"))
    cards = stat_card("Installed build",snapshot.get("commit","Unknown"),"commit")
    cards += stat_card("Last offered",info.get("offered","—"))
    cards += stat_card("Last check result",info["update_state"])
    cards += stat_card("Last check",time.strftime("%Y-%m-%d %H:%M UTC",time.gmtime(info["checked"])) if info.get("checked") else "—")
    services = "".join(stat_card(label,info.get(key,"—")) for label,key in keys if key not in ("offered","update_state"))
    history = "".join(f'<li><code>{item["version"]}</code> · {time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(item["at"]))}</li>'
                      for item in info["history"])
    return f'''<section class="card" id="software"><div class="card-head"><h2>Software management</h2></div>
    <div class="body"><div class="stats">{cards}</div>
    <form class="actions" method="post" action="/admin/action">
    <input type="hidden" name="csrf" value="{session['csrf']}"><input type="hidden" name="action" value="force-update">
    <button class="gold" type="submit">Force update now</button></form>
    <details><summary>Services &amp; install history</summary><div class="stats">{services}</div><h3>Recent installations · newest first</h3>
    <ol>{history or "<li>No local history recorded</li>"}</ol>
    </details><details><summary>Install a signed offline update</summary><p>Download the signed ZIP from Miami Home Assistant. Choose it here without unzipping. Installing restarts the display.</p>
    <input type="file" id="package" accept=".zip" aria-label="Signed kiosk update">
    <button type="button" id="install-file">Verify &amp; install</button><p id="install-result" role="status"></p>
    <script>
    document.getElementById("install-file").onclick=async function(){{
      const file=document.getElementById("package").files[0], result=document.getElementById("install-result");
      if(!file || file.size>25231360){{result.textContent="Select a signed kiosk ZIP up to 24 MB.";return}}
      if(!confirm("Install this signed update and restart the kiosk display?"))return;
      this.disabled=true;result.textContent="Verifying…";
      try{{const response=await fetch("/admin/offline-update",{{method:"POST",body:file,
        headers:{{"X-Kiosk-CSRF":document.querySelector('input[name=csrf]').value}},redirect:"error"}});
        result.textContent=await response.text();
      }}catch{{result.textContent="Refresh the admin page to check the installed version."}}
      finally{{this.disabled=false}}
    }};
    </script></details></div></section>'''


def admin_page(config, session, message="", error=False, snapshot=None):
    checkin = "Waiting for first check-in"
    try:
        last = json.loads(Path("/run/tv-kiosk-reporting/last.json").read_text())
        route = last["route"]
        stamp = int(last["at"])
        if route in ("Cloudflare", "LAN"):
            age = max(0, int(time.time()) - stamp)
            checkin = ("● Reporting" if age < 180 else "Last contact") + " via " + route + " · " + time.strftime("%b %d, %H:%M %Z", time.localtime(stamp))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass
    snapshot = snapshot or system_snapshot()
    net = network_configuration()
    notice = f'<div class="flash{" error" if error else ""}">{html.escape(message)}</div>' if message else ""
    page_rows = ""
    page_limit = 1 if HARDWARE_PROFILE == "zero" else MAX_PAGES
    for index, page in enumerate(config["pages"][:page_limit], 1):
        checked = " checked" if page["enabled"] else ""
        page_rows += f'''<div class="page-row"><div class="page-number">{index}</div><label>Page name<input name="page_{index}_name" value="{html.escape(page['name'], quote=True)}"></label><label>Page URL<input type="url" name="page_{index}_url" value="{html.escape(page['url'], quote=True)}" placeholder="http://device.local:port/tv"></label><div class="page-tools"><label class="check"><input type="checkbox" name="page_{index}_enabled"{checked}>Enabled</label><button class="secondary test-page" type="button" data-index="{index}">Test</button><a class="button secondary" href="{html.escape(page['url'], quote=True) if page['url'] else '#'}" target="_blank">Open</a><span class="test-result" id="test-{index}"></span></div></div>'''
    show_checked = " checked" if config["show_status"] else ""
    setup_checked = " checked" if config["setup_complete"] else ""
    zoom_options = "".join(f'<option value="{level}"{" selected" if config["zoom_percent"] == level else ""}>{level}%</option>' for level in ZOOM_LEVELS)
    secondary_zoom_options = "".join(f'<option value="{level}"{" selected" if config["secondary_zoom_percent"] == level else ""}>{level}%</option>' for level in ZOOM_LEVELS)
    hardware = "".join((stat_card("Model", snapshot["model"], "model"), stat_card("Uptime", snapshot["uptime"], "uptime"), stat_card("CPU temperature", snapshot["temperature"], "temperature"), stat_card("Load (1/5/15m)", snapshot["load"], "load"), stat_card("Memory", snapshot["memory"], "memory"), stat_card("Swap", snapshot["swap"], "swap"), stat_card("Storage", snapshot["disk"], "disk"), stat_card("Kernel", snapshot["kernel"], "kernel")))
    network = "".join((stat_card("Hostname", snapshot["hostname"], "hostname"), stat_card("Wi-Fi network", snapshot["ssid"], "ssid"), stat_card("Signal", snapshot["signal"], "signal"), stat_card("Ethernet", snapshot["ethernet"], "ethernet"), stat_card("Security", snapshot["security"], "security"), stat_card("IP addresses", snapshot["address"], "address"), stat_card("Gateway", snapshot["gateway"], "gateway"), stat_card("DNS", snapshot["dns"], "dns"), stat_card("Wi-Fi MAC", snapshot["mac"], "mac")))
    def selected(value, expected):
        return " selected" if value == expected else ""
    def checked(value):
        return " checked" if value else ""
    network_form = f'''<form method="post" action="/admin/network"><input type="hidden" name="csrf" value="{session['csrf']}"><div class="grid"><label>Hostname<input name="hostname" value="{html.escape(net['hostname'], quote=True)}" required></label><label class="check"><input type="checkbox" name="wifi_enabled"{checked(net['wifi_enabled'])}>Wi-Fi radio enabled</label><label>Wi-Fi SSID<input name="wifi_ssid" value="{html.escape(net['wifi_ssid'], quote=True)}" required></label><label>Wi-Fi password<input type="password" name="wifi_password" placeholder="leave blank to keep saved password"></label><label>Wi-Fi security<select name="wifi_security"><option value="wpa-psk"{selected(net['wifi_security'],'wpa-psk')}>WPA/WPA2/WPA3 personal</option><option value="open"{selected(net['wifi_security'],'open')}>Open network</option></select></label><label>Wi-Fi MAC policy<select name="wifi_mac_policy"><option value="preserve"{selected(net['wifi_mac_policy'],'preserve')}>Preserve current MAC</option><option value="permanent"{selected(net['wifi_mac_policy'],'permanent')}>Hardware MAC</option><option value="random"{selected(net['wifi_mac_policy'],'random')}>Random MAC</option></select></label><label class="check"><input type="checkbox" name="wifi_autoconnect"{checked(net['wifi_autoconnect'])}>Connect to Wi-Fi automatically</label></div>
<h3>Wi-Fi IPv4</h3><div class="grid"><label>Mode<select name="wifi_ipv4_mode"><option value="auto"{selected(net['wifi_ipv4_mode'],'auto')}>Automatic (DHCP)</option><option value="manual"{selected(net['wifi_ipv4_mode'],'manual')}>Static</option></select></label><label>Address / prefix<input name="wifi_ipv4_address" value="{html.escape(net['wifi_ipv4_address'], quote=True)}" placeholder="192.168.86.118/24"></label><label>Gateway<input name="wifi_ipv4_gateway" value="{html.escape(net['wifi_ipv4_gateway'], quote=True)}"></label><label>DNS servers<input name="wifi_ipv4_dns" value="{html.escape(net['wifi_ipv4_dns'], quote=True)}" placeholder="1.1.1.1, 8.8.8.8"></label></div>
<h3>Wi-Fi IPv6</h3><div class="grid"><label>Mode<select name="wifi_ipv6_mode"><option value="auto"{selected(net['wifi_ipv6_mode'],'auto')}>Automatic</option><option value="manual"{selected(net['wifi_ipv6_mode'],'manual')}>Static</option><option value="disabled"{selected(net['wifi_ipv6_mode'],'disabled')}>Disabled</option></select></label><label>Address / prefix<input name="wifi_ipv6_address" value="{html.escape(net['wifi_ipv6_address'], quote=True)}"></label><label>Gateway<input name="wifi_ipv6_gateway" value="{html.escape(net['wifi_ipv6_gateway'], quote=True)}"></label><label>DNS servers<input name="wifi_ipv6_dns" value="{html.escape(net['wifi_ipv6_dns'], quote=True)}"></label></div>
<h3>Ethernet</h3><div class="grid"><label class="check"><input type="checkbox" name="ethernet_enabled"{checked(net['ethernet_enabled'])}>Ethernet connection enabled</label><label>IPv4 mode<select name="ethernet_ipv4_mode"><option value="auto"{selected(net['ethernet_ipv4_mode'],'auto')}>Automatic (DHCP)</option><option value="manual"{selected(net['ethernet_ipv4_mode'],'manual')}>Static</option></select></label><label>IPv4 address / prefix<input name="ethernet_ipv4_address" value="{html.escape(net['ethernet_ipv4_address'], quote=True)}"></label><label>IPv4 gateway<input name="ethernet_ipv4_gateway" value="{html.escape(net['ethernet_ipv4_gateway'], quote=True)}"></label><label>IPv4 DNS<input name="ethernet_ipv4_dns" value="{html.escape(net['ethernet_ipv4_dns'], quote=True)}"></label><label>IPv6 mode<select name="ethernet_ipv6_mode"><option value="auto"{selected(net['ethernet_ipv6_mode'],'auto')}>Automatic</option><option value="manual"{selected(net['ethernet_ipv6_mode'],'manual')}>Static</option><option value="disabled"{selected(net['ethernet_ipv6_mode'],'disabled')}>Disabled</option></select></label><label>IPv6 address / prefix<input name="ethernet_ipv6_address" value="{html.escape(net['ethernet_ipv6_address'], quote=True)}"></label><label>IPv6 gateway<input name="ethernet_ipv6_gateway" value="{html.escape(net['ethernet_ipv6_gateway'], quote=True)}"></label><label>IPv6 DNS<input name="ethernet_ipv6_dns" value="{html.escape(net['ethernet_ipv6_dns'], quote=True)}"></label></div><p class="flash error"><strong>Network changes can disconnect this browser.</strong> Verify the SSID, password, static address, gateway, and DNS before applying. The saved Wi-Fi password is never displayed.</p><div class="actions"><button class="danger" type="submit">Apply network configuration</button></div></form>'''
    operations = "".join((stat_card("Display profile", snapshot["profile"], "profile"), stat_card("HDMI outputs", snapshot["hdmi_outputs"], "hdmi_outputs"), stat_card("Current page", snapshot["current_page"], "current_page"), stat_card("HDMI audio", snapshot["audio"], "audio"), stat_card("Samsung remote", snapshot["remote"], "remote"), stat_card("CloudConnexa", snapshot["cloudconnexa"], "cloudconnexa"), stat_card("Web service", snapshot["web_service"], "web_service"), stat_card("Auto-updater", snapshot["updater"], "updater")))
    hdmi_status = "".join(stat_card(title, snapshot.get(key, "Unavailable"), key) for title, key in (
        ("Ports and current modes", "picture_ports"), ("Remote adapter", "remote_adapter"),
        ("Last mapped remote button (UTC)", "remote_last_button"), ("Last picture recovery", "picture_recovery"),
    ))
    playlist_title = "Baiamonte single-page dashboard" if HARDWARE_PROFILE == "zero" else "Up to five full-screen pages"
    playlist_note = "The Pi Zero profile keeps only this page loaded to protect its 512 MB memory." if HARDWARE_PROFILE == "zero" else "Disabled pages stay saved but are skipped by the TV. At least one page must remain enabled."
    # /admin/keyboard only accepts input on the Pi Zero (Cog) profile, so only
    # show the card where it can work.
    tv_keyboard = "" if HARDWARE_PROFILE != "zero" else f'''<section class="card"><div class="card-head"><span class="eyebrow">NO PHYSICAL KEYBOARD NEEDED</span><h2>TV keyboard</h2></div><div class="body"><p class="note">Use this when a displayed page asks you to sign in. Press Tab to move between fields, type below, then send it to the active TV window. Pi TV Kiosk does not save this text.</p><div class="grid"><label class="wide">Text to type on TV<input id="tv-keyboard-text" type="password" autocomplete="off" placeholder="email, username, or password"></label></div><div class="actions"><button type="button" class="secondary tv-key" data-key="tab">Tab</button><button type="button" class="secondary tv-key" data-key="backspace">Backspace</button><button type="button" class="secondary tv-key" data-key="escape">Escape</button><button type="button" class="gold" id="tv-send-text">Send text</button><button type="button" id="tv-enter">Enter</button><span class="note" id="tv-keyboard-result"></span></div></div></section>'''
    if HARDWARE_PROFILE == "zero":
        timing_fields = f'<input type="hidden" name="rotation_seconds" value="{config["rotation_seconds"]}"><input type="hidden" name="transition_seconds" value="{config["transition_seconds"]}"><p class="note wide">Single-page mode does not rotate or periodically reload the cloud dashboard.</p>'
        setup_label = "Setup complete — show the Baiamonte dashboard"
    else:
        timing_fields = f'<label>Rotation time (seconds)<input type="number" min="5" max="3600" name="rotation_seconds" value="{config["rotation_seconds"]}" required></label><label>Transition time (seconds)<input type="number" min="0" max="5" step="0.1" name="transition_seconds" value="{config["transition_seconds"]}" required></label>'
        setup_label = "Setup complete — show the rotating pages"
    remote_help = "Left/Right change pages; Up/Down zoom only the active ADS-B, AIS, or weather map; OK activates controls; Play/Pause pauses or resumes rotation; Fast-forward/Rewind zoom in/out. Samsung reserves the Volume and Channel rockers for television functions."
    second_display = ""
    if KIOSK_VARIANT != "baiamonte" and HARDWARE_PROFILE != "zero":
        second_display = f'''<section class="card"><div class="card-head"><span class="eyebrow">SECOND HDMI • PI 4 / PI 5</span><h2>Baiamonte display on HDMI 2</h2></div><div class="body grid"><label class="check"><input type="checkbox" name="secondary_display_enabled"{' checked' if config['secondary_display_enabled'] else ''}>Enable the independent Baiamonte TV dashboard</label><label class="wide">Baiamonte dashboard URL<input type="url" name="secondary_display_url" value="{html.escape(config['secondary_display_url'], quote=True)}" required></label><label>Second-display zoom<select name="secondary_zoom_percent">{secondary_zoom_options}</select></label><p class="note wide">Available only when a Raspberry Pi 4 or 5 detects two connected HDMI displays. HDMI 1 keeps the primary dashboard; HDMI 2 shows Baiamonte continuously. Pi 3 and Pi Zero ignore this setting safely.</p></div></section>'''
    resolution_controls = ""
    if HARDWARE_PROFILE != "zero":
        options = "".join(f'<option value="{v}"{" selected" if v == config.get("motion","auto") else ""}>{label}</option>' for v,label in MOTION.items())
        resolution_controls = f'<label class="wide">Dashboard motion<select name="motion">{options}</select>Changing motion restarts the browser on all outputs.</label>'
        for port in (1, 2):
            selected = config.get(f"resolution{port}", "auto")
            choices = "".join(f'<option value="{key}"{" selected" if selected == key else ""}>{label}</option>'
                              for key,label in RESOLUTIONS.items())
            resolution_controls += f'<label>HDMI {port} resolution<select name="resolution{port}">{choices}</select></label>'
        resolution_controls = ('<section class="card"><div class="card-head"><h2>Display motion &amp; HDMI resolution</h2></div>'
                               '<div class="body grid">' + resolution_controls +
                               '<p class="note wide">Unsupported modes fall back to Auto. HDMI 2 requires a second output.</p></div></section>')
    kiosk_name = "Miami Shores Residence" if config["title"] == "Rahamin Kiosk" else config["title"]
    hostname = snapshot["hostname"]
    content = f"""<main><section class="hero"><span class="eyebrow">PI TV KIOSK CONTROL CENTER</span><h1>{html.escape(kiosk_name)}</h1><p><strong>Hostname:</strong> {html.escape(hostname)}</p><p><a style="color:inherit" href="#samsung">Samsung remote settings</a></p></section>{notice}
{software_panel(snapshot,session)}
<section class="card"><div class="card-head"><span class="eyebrow">LIVE OPERATIONS</span><h2>Kiosk status</h2></div><div class="body"><div class="stats" id="operations-stats">{operations}</div><div class="actions"><span class="note" id="status-time">Updated {html.escape(snapshot['timestamp'])}</span><button class="secondary" type="button" id="refresh-status">Refresh status</button><form method="post" action="/admin/action"><input type="hidden" name="csrf" value="{session['csrf']}"><input type="hidden" name="action" value="start-display"><button type="submit">Start display</button></form><form method="post" action="/admin/action"><input type="hidden" name="csrf" value="{session['csrf']}"><input type="hidden" name="action" value="stop-display"><button class="secondary" type="submit">Stop display</button></form><form method="post" action="/admin/restart-display"><input type="hidden" name="csrf" value="{session['csrf']}"><button type="submit">Restart display</button></form><form method="post" action="/admin/action" onsubmit="return confirm('Reboot Pi TV Kiosk now?')"><input type="hidden" name="csrf" value="{session['csrf']}"><input type="hidden" name="action" value="reboot"><button class="danger" type="submit">Reboot Pi</button></form></div></div></section>
<section class="card"><div class="card-head"><span class="eyebrow">DISPLAY DIAGNOSTICS</span><h2>HDMI &amp; Remote</h2></div><div class="body"><div class="stats">{hdmi_status}</div>{remote_panel(session)}</div></section>

{tv_keyboard}
{ethernet_panel(session)}
<section class="card"><div class="card-head"><span class="eyebrow">HARDWARE</span><h2>Raspberry Pi health</h2></div><div class="body"><div class="stats" id="hardware-stats">{hardware}</div></div></section>
<section class="card"><div class="card-head"><span class="eyebrow">PI TV KIOSK · MIAMI SHORES RESIDENCE</span><h2>{checkin}</h2></div><div class="body"><details><summary>How to reconnect from your phone</summary><p>When Ethernet and saved Wi-Fi are unavailable, join the Pi-TV network shown on the TV. Use the password on screen and open <strong>http://10.42.0.1</strong>. Choose a network or type a hidden name. Saved networks remain available.</p></details></div></section>
<section class="card"><div class="card-head"><span class="eyebrow">NETWORK STATUS</span><h2>Current connection</h2></div><div class="body"><div class="stats" id="network-stats">{network}</div></div></section>
<section class="card"><div class="card-head"><span class="eyebrow">NETWORK CONFIGURATION</span><h2>Wi-Fi, Ethernet, IPv4, IPv6, DNS, and hostname</h2></div><div class="body">{network_form}</div></section>
<form method="post" action="/admin/settings"><input type="hidden" name="csrf" value="{session['csrf']}"><section class="card"><div class="card-head"><span class="eyebrow">PLAYLIST</span><h2>{playlist_title}</h2></div><div class="body">{page_rows}<p class="note">{playlist_note}</p></div></section>
<section class="card"><div class="card-head"><span class="eyebrow">DISPLAY</span><h2>Pi TV Kiosk appearance, audio, and timing</h2></div><div class="body grid"><label>Display title<input name="title" value="{html.escape(config['title'], quote=True)}" required></label>{timing_fields}<label>Page zoom<select name="zoom_percent">{zoom_options}</select></label><label>HDMI audio volume<input type="number" min="0" max="100" name="audio_volume" value="{config['audio_volume']}" required></label><label class="check"><input type="checkbox" name="audio_enabled"{' checked' if config['audio_enabled'] else ''}>Enable audio through the TV</label><label>Theme<select name="theme"><option value="rahamin"{' selected' if config['theme']=='rahamin' else ''}>Miami Shores</option><option value="midnight"{' selected' if config['theme']=='midnight' else ''}>Midnight aviation</option><option value="coastal"{' selected' if config['theme']=='coastal' else ''}>Miami coastal</option></select></label><label>Screen background<input type="color" name="background" value="{config['background']}"></label><label class="check"><input type="checkbox" name="show_status"{show_checked}>Show page name on pointer movement</label><label class="check"><input type="checkbox" name="setup_complete"{setup_checked}>{setup_label}</label><p class="note wide">HDMI audio uses the Pi's existing hardware output and PipeWire service; no extra media server or transcoding is added. <strong>Samsung remote (Anynet+):</strong> {remote_help}</p></div></section>
{second_display}
{resolution_controls}
<section class="card"><div class="card-head"><span class="eyebrow">SERVER</span><h2>Local administration address</h2></div><div class="body grid"><label>Web port<input type="number" min="1024" max="65535" name="listen_port" value="{config['listen_port']}" required></label><p class="note">Port changes take effect after the Pi restarts. Keep 8999 unless another service requires it.</p></div></section><div class="actions"><a class="button secondary" href="/admin">Discard changes</a><button class="gold" type="submit">Save Pi TV Kiosk settings</button></div></form>
<section class="card"><div class="card-head"><span class="eyebrow">SECURITY</span><h2>Administrator login</h2></div><div class="body"><form class="grid" method="post" action="/admin/credentials"><input type="hidden" name="csrf" value="{session['csrf']}"><label>New username<input name="username" value="{html.escape(session['username'], quote=True)}" required></label><label>Current password<input type="password" name="current_password" required></label><label>New password (12+ characters)<input minlength="12" type="password" name="password" required></label><label>Confirm new password<input type="password" name="confirmation" minlength="12" required></label><div class="actions wide"><button type="submit">Change administrator login</button></div></form></div></section><footer>Pi TV Kiosk • Settings and password changes persist across Miami HA updates</footer></main>
<script>
const csrf={json.dumps(session['csrf'])};
async function tvKeyboard(payload){{const result=document.getElementById('tv-keyboard-result');if(!result)return;result.textContent='Sending…';try{{const response=await fetch('/admin/keyboard',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams({{csrf,...payload}})}});result.textContent=response.ok?'Sent to TV':'Could not send';}}catch(error){{result.textContent='Could not send';}}}}
document.querySelectorAll('.tv-key').forEach(button=>button.addEventListener('click',()=>tvKeyboard({{key:button.dataset.key}})));
document.getElementById('tv-enter')?.addEventListener('click',()=>tvKeyboard({{key:'enter'}}));
document.getElementById('tv-send-text')?.addEventListener('click',()=>{{const input=document.getElementById('tv-keyboard-text');if(input.value){{tvKeyboard({{text:input.value}});input.value='';}}}});
document.querySelectorAll('.test-page').forEach(button=>button.addEventListener('click',async()=>{{const target=document.getElementById('test-'+button.dataset.index);target.textContent='Checking…';try{{const response=await fetch('/admin/test-page?index='+button.dataset.index);const result=await response.json();target.textContent=(result.ok?'✓ ':'✕ ')+(result.status||result.message)+' · '+result.latency_ms+'ms';target.className='test-result '+(result.ok?'status-good':'status-bad')}}catch(error){{target.textContent='Test failed';target.className='test-result status-bad'}}}}));
document.getElementById('refresh-status').addEventListener('click',async()=>{{const response=await fetch('/admin/status');const status=await response.json();Object.entries(status).forEach(([key,value])=>{{const node=document.querySelector('[data-status="'+key+'"] b');if(node)node.textContent=value}});document.getElementById('status-time').textContent='Updated '+status.timestamp;}});
</script>"""
    return page_shell(f"{kiosk_name} ({hostname}) | Pi TV Kiosk", content)


def theme_colors(theme):
    return {"rahamin": ("#080e12", "#d3a94f"), "midnight": ("#05070a", "#7da8d8"), "coastal": ("#071314", "#63b6b1")}[theme]


def active_pages(config):
    pages = [page for page in config["pages"] if page["enabled"]]
    return pages[:1] if HARDWARE_PROFILE == "zero" else pages


def frame_page(url, title, config):
    background, _accent = theme_colors(config["theme"])
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" type="image/svg+xml" href="/pi-tv-kiosk.svg"><title>{html.escape(title)}</title><style>html,body,iframe{{width:100%;height:100%;margin:0;border:0;overflow:hidden;background:{background}}}</style></head><body><iframe src="{html.escape(url, quote=True)}" title="{html.escape(title)}" allow="fullscreen"></iframe></body></html>'''


def rotation_page(config):
    browser_config = {**config, "pages": active_pages(config)}
    data = json.dumps(browser_config, separators=(",", ":")).replace("</", "<\\/")
    background, accent = theme_colors(config["theme"])
    status_display = "block" if config["show_status"] else "none"
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" type="image/svg+xml" href="/pi-tv-kiosk.svg"><title>{html.escape(config['title'])}</title><style>html,body,#stage{{width:100%;height:100%;margin:0;overflow:hidden;background:{html.escape(config['background'])}}}iframe{{position:absolute;inset:0;width:100%;height:100%;border:0;background:{background};opacity:0;transition:opacity {config['transition_seconds']}s ease}}iframe.active{{opacity:1}}#status{{display:{status_display};position:fixed;right:22px;bottom:18px;z-index:5;color:#f6ead2;background:#101c24e8;border-left:4px solid {accent};border-radius:8px;padding:9px 13px;font:700 15px system-ui;opacity:0}}body:hover #status{{opacity:1}}</style></head><body><div id="stage"></div><div id="status"></div><script>const config={data};const stage=document.getElementById('stage');const status=document.getElementById('status');const frames=config.pages.map((page,index)=>{{const frame=document.createElement('iframe');frame.src=page.url;frame.title=page.name;if(index===0)frame.className='active';stage.appendChild(frame);return frame;}});let current=0;function show(index){{frames[current].classList.remove('active');current=index;frames[current].classList.add('active');status.textContent=config.pages[current].name}}status.textContent=config.pages[0].name;setInterval(()=>show((current+1)%frames.length),config.rotation_seconds*1000);</script></body></html>'''


def render_path(path, config):
    if path == "/pi-tv-kiosk.svg":
        return 200, "image/svg+xml", (ROOT / "session/pi-tv-kiosk.svg").read_text(encoding="utf-8")
    if path in ("/", "/tv"):
        return 200, "text/html; charset=utf-8", rotation_page(config)
    if path == "/setup":
        return 200, "text/html; charset=utf-8", setup_page(config)
    if path in ("/airport-tv", "/tv/airport"):
        board = next((page for page in config["pages"] if "airport" in page["name"].lower() and page["url"]), active_pages(config)[0])
        return 200, "text/html; charset=utf-8", frame_page(board["url"], board["name"], config)
    if path == "/healthz":
        return 200, "application/json", '{"status":"ok","name":"Pi TV Kiosk"}'
    return 404, "text/plain; charset=utf-8", "Not found\n"


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, content_type, body, headers=None):
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY" if self.path.startswith("/admin") else "SAMEORIGIN")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'" if self.path.startswith("/admin") else "frame-ancestors 'self'")
        for name, value in headers or []:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def json_reply(self, status, data):
        self.reply(status, "application/json", json.dumps(data, separators=(",", ":")))

    def redirect(self, location, headers=None):
        self.send_response(303)
        self.send_header("Location", location)
        for name, value in headers or []:
            self.send_header(name, value)
        self.end_headers()

    def form(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= 64 * 1024 or self.headers.get("Transfer-Encoding"):
            raise ValueError("Invalid request length")
        return {key: values[-1] for key, values in parse_qs(self.rfile.read(length).decode(), keep_blank_values=True).items()}

    def require_session(self):
        session = get_session(self.headers.get("Cookie"))
        if not session:
            self.redirect("/admin/login")
        return session

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            if path == "/admin/login":
                self.reply(200, "text/html; charset=utf-8", login_page())
                return
            if path == "/admin/logout":
                session = get_session(self.headers.get("Cookie"))
                if session:
                    with SESSION_LOCK:
                        SESSIONS.pop(session["token"], None)
                self.redirect("/admin/login", [("Set-Cookie", "kiosk_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")])
                return
            if path.startswith("/admin"):
                session = self.require_session()
                if not session:
                    return
                if path == "/admin":
                    self.reply(200, "text/html; charset=utf-8", admin_page(load_config(), session))
                elif path == "/admin/status":
                    self.json_reply(200, system_snapshot())
                elif path == "/admin/test-page":
                    query = parse_qs(parsed.query)
                    index = int(query.get("index", ["0"])[0]) - 1
                    config = load_config()
                    if not 0 <= index < MAX_PAGES or not config["pages"][index]["url"]:
                        self.json_reply(400, {"ok": False, "status": 0, "latency_ms": 0, "message": "Page URL is empty"})
                    else:
                        self.json_reply(200, test_page(config["pages"][index]["url"]))
                elif path == "/admin/config.json":
                    self.reply(200, "application/json", json.dumps(load_config(), indent=2) + "\n", [("Content-Disposition", "attachment; filename=pi-tv-kiosk-config.json")])
                else:
                    self.reply(404, "text/plain; charset=utf-8", "Not found\n")
                return
            self.reply(*render_path(path, load_config()))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.reply(500, "text/plain; charset=utf-8", f"Pi TV Kiosk error: {exc}\n")

    def offline_upload(self):
        session = self.require_session()
        if not session:
            return
        if not hmac.compare_digest(self.headers.get("X-Kiosk-CSRF",""), session["csrf"]):
            return self.reply(403,"text/plain","Refresh your admin session.")
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 0 < size <= 24*1024**2+65536 or self.headers.get("Transfer-Encoding"):
                return self.reply(413,"text/plain","Choose a signed kiosk ZIP up to 24 MB.")
            if not Path("/etc/systemd/system/tv-kiosk-action.path").is_file():
                return self.reply(503,"text/plain","Update service not installed.")
            reader = runpy.run_path(str(ROOT/"scripts/miami-release.py"))
            self.connection.settimeout(60)
            with tempfile.TemporaryDirectory() as directory:
                commit, blob = reader["unpack_offline"](self.rfile.read(size), Path(directory))
            current = run_command(["git","-c",f"safe.directory={ROOT}","-C",str(ROOT),"rev-parse","HEAD"])
            if commit == current:
                return self.reply(409,"text/plain","Already installed.")
            pending = STATE_DIR/"offline-update.pending"
            # The updater skips a pending name that isn't a regular file but
            # leaves it in place, which would refuse every upload after it.
            # This folder is the kiosk account's own, so clear it here.
            if pending.is_symlink() or (pending.exists() and not pending.is_file()):
                if pending.is_dir() and not pending.is_symlink():
                    pending.rmdir()
                else:
                    pending.unlink()
            with tempfile.NamedTemporaryFile(dir=STATE_DIR) as tmp:
                tmp.write(blob)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.link(tmp.name,pending)
            if not ACTION_REQUEST_PATH.exists():
                atomic_text_write(ACTION_REQUEST_PATH,"force-update\n")
            return self.reply(202,"text/plain",f"Verified {commit[:7]}. Queued for forward-only installation. Refresh to check the result.")
        except FileExistsError:
            return self.reply(409,"text/plain","An update is already pending.")
        except (ValueError,KeyError,TypeError,zipfile.BadZipFile,RuntimeError,subprocess.SubprocessError):
            return self.reply(400,"text/plain","Invalid package, signature, or checksum.")
        except OSError:
            return self.reply(503,"text/plain","Unable to stage update. Check storage and service status.")

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        if path == "/admin/offline-update":
            return self.offline_upload()
        try:
            form = self.form()
            if path == "/admin/login":
                result = login_attempt(self.client_address[0], form.get("username", ""), form.get("password", ""))
                if result == 429:
                    self.reply(429, "text/html; charset=utf-8", login_page("Too many attempts. Try again in five minutes."))
                elif result == 200:
                    token, _csrf = new_session(form["username"])
                    self.redirect("/admin", [("Set-Cookie", f"kiosk_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}")])
                else:
                    time.sleep(0.5)
                    self.reply(401, "text/html; charset=utf-8", login_page("Incorrect username or password"))
                return
            session = self.require_session()
            if not session:
                return
            if not hmac.compare_digest(form.get("csrf", ""), session["csrf"]):
                self.reply(403, "text/plain; charset=utf-8", "Invalid security token\n")
                return
            if path == "/admin/tailscale":
                action = form.get("action","")
                if action in ("disable","logout","reconnect") and form.get("confirm")!="on":
                    raise ValueError("Confirm disconnection first.")
                message = tail_control["request"](STATE_DIR,action)
                self.reply(200,"text/html; charset=utf-8",admin_page(load_config(),session,message))
            elif path == "/admin/ethernet-vpn":
                if form.get("radio","wired")!="wired" and form.get("mode")!="off":
                    message=port_control["hotspot"](STATE_DIR,form.get("mode"),form.get("radio"),form.get("ssid"),form.get("password"))
                else:
                    message = port_control["request"](STATE_DIR,form.get("mode",""),form.get("isolated")=="on")
                self.reply(200,"text/html; charset=utf-8",admin_page(load_config(), session, message))
            elif path == "/admin/remote":
                save_remote(form)
                self.reply(200, "text/html; charset=utf-8", admin_page(load_config(), session, "Samsung remote settings saved. Changes apply on the next press."))
            elif path == "/admin/settings":
                previous = load_config()
                display_fields = {k:previous[k] for k in ("outputs","mom_single_sites") if k in previous}
                display_fields["motion"] = form.get("motion", previous.get("motion", "auto"))
                for key in ("resolution1","resolution2"):
                    display_fields[key] = form.get(key, previous.get(key, "auto"))
                config = save_config({**display_fields, "title": form.get("title", ""), "listen_port": form.get("listen_port", "8999"), "rotation_seconds": form.get("rotation_seconds", "45"), "transition_seconds": form.get("transition_seconds", "0.7"), "zoom_percent": form.get("zoom_percent", "100"), "audio_enabled": form.get("audio_enabled") == "on", "audio_volume": form.get("audio_volume", "60"), "secondary_display_enabled": form.get("secondary_display_enabled") == "on", "secondary_display_url": form.get("secondary_display_url", "http://192.168.0.10:8123"), "secondary_zoom_percent": form.get("secondary_zoom_percent", "100"), "show_status": form.get("show_status") == "on", "setup_complete": form.get("setup_complete") == "on", "background": form.get("background", "#080706"), "theme": form.get("theme", "rahamin"), "pages": [{"name": form.get(f"page_{i}_name", ""), "url": form.get(f"page_{i}_url", ""), "enabled": form.get(f"page_{i}_enabled") == "on"} for i in range(1, MAX_PAGES + 1)]})
                self.reply(200, "text/html; charset=utf-8", admin_page(config, session, "Settings saved. The live playlist will reload automatically."))
            elif path == "/admin/network":
                if port_control["status"]()["ethernet_vpn"] != "off":
                    raise ValueError("Turn Ethernet VPN off before changing network settings.")
                if not Path("/etc/systemd/system/tv-kiosk-network.path").exists():
                    raise ValueError("The protected network service is not installed yet; allow the Miami HA updater to finish and try again")
                request = validate_network_request(form)
                atomic_json_write(NETWORK_REQUEST_PATH, request)
                self.reply(200, "text/html; charset=utf-8", admin_page(load_config(), session, "Network configuration accepted. It will apply in two seconds and this address may change."))
            elif path == "/admin/credentials":
                change_credentials(form.get("current_password", ""), form.get("username", ""), form.get("password", ""), form.get("confirmation", ""))
                self.redirect("/admin/login")
            elif path == "/admin/restart-display":
                subprocess.run(["pkill", "-x", "chromium"], check=False)
                subprocess.run(["pkill", "-x", "cog"], check=False)
                self.reply(200, "text/html; charset=utf-8", admin_page(load_config(), session, "Display restart requested. The kiosk browser will return automatically."))
            elif path == "/admin/keyboard":
                if HARDWARE_PROFILE != "zero":
                    raise ValueError("TV keyboard is only needed on the Pi Zero profile")
                send_tv_keyboard(form.get("text", ""), form.get("key", ""))
                self.reply(204, "text/plain; charset=utf-8", "")
            elif path == "/admin/action":
                action = form.get("action", "")
                if action not in ("force-update", "reboot", "start-display", "stop-display"):
                    raise ValueError("Unknown system action")
                if not Path("/etc/systemd/system/tv-kiosk-action.path").exists():
                    raise ValueError("The protected system action service is not installed yet; allow the Miami HA updater to finish and try again")
                atomic_text_write(ACTION_REQUEST_PATH, action + "\n")
                messages = {"force-update": "Miami HA update started. Refresh status in about one minute.", "reboot": "Pi TV Kiosk is rebooting. The display and admin page will return automatically.", "start-display": "Display started.", "stop-display": "Display stopped and will remain off across reboots and updates."}
                message = messages[action]
                self.reply(200, "text/html; charset=utf-8", admin_page(load_config(), session, message))
            else:
                self.reply(404, "text/plain; charset=utf-8", "Not found\n")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            session = get_session(self.headers.get("Cookie"))
            if session:
                self.reply(400, "text/html; charset=utf-8", admin_page(load_config(), session, str(exc), True))
            else:
                self.reply(400, "text/html; charset=utf-8", login_page(str(exc)))

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} - {fmt % args}")


if __name__ == "__main__":
    startup_config = load_config()
    load_credentials(startup=True)
    port = int(startup_config.get("listen_port", os.environ.get("KIOSK_PORT", "8999")))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Pi TV Kiosk listening on http://0.0.0.0:{port}")
    server.serve_forever()
