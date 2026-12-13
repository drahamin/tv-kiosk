#!/usr/bin/env python3
"""Offline TV-assisted Wi-Fi setup. No dependency on the installed app."""
import html
import os
import secrets
import socket
import string
import subprocess
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

HERE = Path(__file__).resolve().parent
IP = "10.42.0.1"
RUN = Path("/run/NetworkManager/system-connections")
AP = "Pi TV Setup"
FIRST = "--firstboot" in sys.argv


def nm(*args):
    result = subprocess.run(["nmcli", "--wait", "25", *args], timeout=32,
                            capture_output=True, text=True, errors="replace")
    return result.stdout.strip() if not result.returncode else None


def online():
    rows = nm("-t", "-f", "TYPE,STATE,CONNECTION", "device", "status")
    if rows is None:
        raise RuntimeError("NetworkManager not ready")
    return any(row.startswith(("wifi:connected:", "ethernet:connected:"))
               and row not in ("wifi:connected:" + AP,"wifi:connected:Pi TV Miami AP") for row in (rows or "").splitlines())


def validate(fields):
    ssid = fields.get("ssid") or fields.get("nearby","")
    password = fields.get("password", "")
    if not 1 <= len(ssid.encode()) <= 32 or not ssid.strip() or not ssid.isprintable():
        raise ValueError()
    if not 8 <= len(password) <= 63 or not password.isascii() or not password.isprintable():
        raise ValueError()
    return ssid, password, fields.get("hidden") == "yes"


def activate(ssid, password, hidden=False, ap=False, save_only=False):
    ident = str(uuid.uuid4())
    directory = Path("/etc/NetworkManager/system-connections") if save_only else RUN
    path = directory / f"pi-tv-{ident}.nmconnection"
    name = AP if ap else "Pi TV WiFi " + ident[:8]
    mode = "ap\nband=bg" if ap else "infrastructure"
    ipv4 = "shared\naddress1=" + IP + "/24" if ap else "auto"
    key = password.replace("\\", "\\\\").replace(" ", "\\s")
    encoded = "".join(f"{byte};" for byte in ssid.encode())
    config = f"""[connection]
id={name}
uuid={ident}
type=wifi
interface-name=wlan0
autoconnect={"true" if save_only else "false"}
[wifi]
mode={mode}
ssid={encoded}
hidden={str(hidden).lower()}
[wifi-security]
key-mgmt=wpa-psk
psk={key}
[ipv4]
method={ipv4}
[ipv6]
method={"disabled" if ap else "auto"}
"""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("x") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(config)
    success = False
    try:
        if nm("connection","load",str(path)) is None:
            return None
        if save_only:
            success = True
            return ident
        if nm("connection","up","uuid",ident,"ifname","wlan0") is None:
            return None
        if not ap:
            if nm("connection","modify","--temporary","uuid",ident,"connection.autoconnect","yes",
                  "connection.autoconnect-priority","30") is None:
                return None
            if nm("connection","clone","uuid",ident,"Pi TV Saved "+ident[:8]) is None:
                return None
        success = True
        return ident
    finally:
        if not success:
            nm("connection","delete","uuid",ident)
            path.unlink(missing_ok=True)


class Setup(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *args):
        pass

    def reply(self, page, status=200):
        body = page.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != IP or self.path != "/":
            return self.reply("Open http://10.42.0.1/",404)
        self.reply(self.server.page)

    def do_POST(self):
        if (self.headers.get("Host") != IP or self.path != "/connect"
                or self.headers.get("Origin") != "http://" + IP
                or self.headers.get_content_type() != "application/x-www-form-urlencoded"):
            return self.reply("Reopen setup.",403)
        try:
            length = int(self.headers.get("Content-Length","0"))
            if not 0 < length <= 1024:
                raise ValueError()
            fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=5,
                              errors="strict", strict_parsing=True)
            fields = {k:v[0] for k,v in fields.items()}
            if not secrets.compare_digest(fields.get("token","").encode(), self.server.token.encode()):
                return self.reply("Refresh setup.",403)
            self.server.requested = validate(fields)
        except ValueError:
            return self.reply("Check the Wi-Fi name and WPA2 password. Go back and try again.",400)
        self.reply("<meta name=viewport content='width=device-width'><body style='background:#10171e;color:white;font:18px system-ui;padding:10%'><h2>Connecting…</h2>Check the TV. If setup returns, reconnect your phone and try again.</body>")


def portal(network, password, nearby, message):
    model = Path("/proc/device-tree/model").read_bytes().strip(b"\0").decode(errors="replace")
    options = "".join('<option>'+html.escape(s)+'</option>' for s in sorted(set(nearby)) if s.strip() and s.isprintable())
    with HTTPServer((IP,80),Setup) as server:
        server.socket.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b"wlan0\0")
        server.timeout = 2
        server.requested = None
        server.token = secrets.token_hex(24)
        server.page = string.Template((HERE/"setup-wifi.html").read_text()).substitute(
            network=network, token=server.token, options=options, message=message,
            model=html.escape(model.split(" Rev")[0]), version="First installation" if FIRST else "Wi-Fi recovery")
        with open("/dev/tty1" if FIRST else "/dev/tty8","w") as tv:
            tv.write(f"\033[2J\033[H\n  PI TV KIOSK   /   WI-FI SETUP\n\n  {message}\n\n"
                     f"  1. Join {network} on your phone\n  2. Password: {password}\n"
                     f"  3. Stay connected and open http://{IP}/\n\n  Saved networks retry in 5 minutes.\n")
        end = time.monotonic()+300
        while time.monotonic()<end and not online():
            server.handle_request()
            if server.requested:
                time.sleep(2)
                return server.requested


def main():
    os.umask(0o077)
    os.environ["LC_ALL"]="C.UTF-8"
    os.environ.pop("LANGUAGE", None)
    if online() or not Path("/sys/class/net/wlan0").exists():
        return
    if not FIRST:
        for _ in range(6):
            time.sleep(10)
            if online():
                return
    network = "Pi-TV-" + Path("/etc/machine-id").read_text().strip()[-6:].upper()
    password = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(14))
    message = "No saved network connected."
    while not online():
        try:
            nearby = nm("-t","--escape","no","-f","SSID","device","wifi","list","ifname","wlan0","--rescan","yes")
        except subprocess.TimeoutExpired:
            nearby = ""
        if online():
            return
        active = activate(network,password,ap=True)
        if not active:
            raise SystemExit("Wi-Fi setup unavailable; retrying.")
        vt = None
        try:
            if not FIRST:
                vt = Path("/sys/class/tty/tty0/active").read_text().strip()[3:]
                subprocess.run(["chvt","8"],check=True,timeout=5)
            request = portal(network,password,(nearby or "").splitlines(),message)
        finally:
            nm("connection","delete","uuid",active)
            with open("/dev/tty1" if FIRST else "/dev/tty8","w") as tv:
                tv.write("\033[2J\033[H  Checking network...\n")
            if vt and vt.isdigit():
                subprocess.run(["chvt",vt],timeout=5)
        if online():
            return
        if request:
            if activate(*request):
                return
            message = "Could not join. Check the Wi-Fi name and password."
        else:
            nm("device","set","wlan0","autoconnect","yes")
            time.sleep(35)
            if not FIRST:
                return


if __name__ == "__main__":
    main()
