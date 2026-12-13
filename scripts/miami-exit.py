"""Dedicated Tailscale network namespace. Operator-installed only; no host default route change."""
import runpy
from pathlib import Path
import signal
import subprocess
from contextlib import ExitStack

port = runpy.run_path(str(Path(__file__).with_name("ethernet-vpn.py")))
run, change, stop = (port[k] for k in ("run","change","stop"))
NS, VPN, CLIENT, PEER = (port[k] for k in ("NS","VPN","CLIENT","PEER"))
GATEWAY = "172.31.249.5"
AP = str(port["AP"])
# Forwarded client packets must never use the namespace's ordinary internet route.
GUARD = f"""table inet pitv_guard {{
 chain forward {{
  type filter hook forward priority -50; policy drop;
  iifname "uplink" ip saddr {CLIENT} oifname "tailscale0" accept
  iifname "uplink" ip saddr {AP} oifname "tailscale0" accept
  iifname "tailscale0" ip daddr {AP} oifname "uplink" ct state established,related accept
  iifname "tailscale0" ip daddr {CLIENT} oifname "uplink" ct state established,related accept
 }}
 chain input {{
  type filter hook input priority -50; policy accept;
  iifname "tailscale0" drop
  iifname "uplink" ip saddr {CLIENT} drop
  iifname "uplink" ip saddr {AP} drop
 }}
 chain nat {{
  type nat hook postrouting priority srcnat; policy accept;
  oifname "tailscale0" ip saddr {CLIENT} masquerade
  oifname "tailscale0" ip saddr {AP} masquerade
 }}
}}
"""
HOST = f"""table inet pitv_transit {{
 set radios {{ type ifname; }}
 set wired {{ type ifname; }}
 chain input {{
  type filter hook input priority -60; policy accept;
  iifname "{VPN}" drop
 }}
 chain forward {{
  type filter hook forward priority -60; policy accept;
  iifname "{VPN}" ip daddr {CLIENT} oifname "eth0" ct state established,related accept
  iifname "{VPN}" ip daddr {AP} oifname @radios ct state established,related accept
  iifname "{VPN}" ip saddr {PEER} oifname {{ "wlan0", "eth0" }} accept
  iifname "{VPN}" drop
  iifname @radios ip saddr {AP} accept
  iifname {{ "wlan0", "eth0" }} ip daddr {PEER} oifname "{VPN}" ct state established,related accept
  iifname "eth0" ip daddr {AP} oifname @radios ct state established,related accept
  iifname @wired ip saddr {CLIENT} accept
  iifname "eth0" meta nfproto ipv4 drop
  iifname "wlan0" ip daddr {CLIENT} oifname "eth0" ct state established,related accept
  iifname "wlan0" meta nfproto ipv4 drop
 }}
 chain nat {{
  type nat hook postrouting priority srcnat; policy accept;
  iifname "{VPN}" ip saddr {PEER} oifname {{ "wlan0", "eth0" }} masquerade
 }}
}}
"""


def shutdown(*_):
    raise SystemExit


def main():
    signal.signal(signal.SIGTERM,shutdown)
    if Path("/proc/sys/net/ipv4/ip_forward").read_text().strip() != "0":
        raise RuntimeError("Requires a non-router kiosk")
    if "pitv_transit" in run("nft","list","tables"):
        raise RuntimeError("Existing gateway rules; inspect before restarting")
    if "172.31.249." in run("ip","-4","route","show","table","all"):
        raise RuntimeError("Transit route already in use")
    run("nft","-c","-f","-",data=HOST)
    with ExitStack() as stack:
        run("ip","netns","add",NS)
        stack.callback(run,"ip","netns","del",NS)
        def inside(*args,**kwargs):
            return run("ip","netns","exec",NS,*args,**kwargs)
        inside("nft","-f","-",data=GUARD)
        run("nft","-f","-",data=HOST)
        stack.callback(run,"nft","delete","table","inet","pitv_transit")
        run("ip","link","add",VPN,"type","veth","peer","name","uplink","netns",NS)
        stack.callback(run,"ip","link","del",VPN)
        run("ip","addr","add",GATEWAY+"/30","dev",VPN)
        run("ip","link","set",VPN,"up")
        inside("ip","link","set","lo","up")
        inside("ip","addr","add",PEER+"/30","dev","uplink")
        inside("ip","link","set","uplink","up")
        inside("ip","route","add","default","via",GATEWAY)
        inside("ip","route","add",CLIENT+"/32","via",GATEWAY)
        inside("ip","rule","add","pref","100","to",CLIENT+"/32","lookup","main")
        inside("sysctl","-qw","net.ipv4.ip_forward=1")
        inside("ip","route","add",AP,"via",GATEWAY)
        inside("ip","rule","add","pref","101","to",AP,"lookup","main")
        devices=[VPN,"wlan0"]
        if "dev eth0 " in run("ip","-4","route","get","1.1.1.1")+" ":
            devices.append("eth0")
        for dev in devices:
            if not Path("/sys/class/net",dev).exists():
                continue
            change(stack,dev,"forwarding","1")
        port["CAPABILITY"].touch(mode=0o600)
        stack.callback(port["CAPABILITY"].unlink,missing_ok=True)
        daemon = subprocess.Popen(["ip","netns","exec",NS,"/usr/local/lib/pi-tv-port/tailscaled",
            "--state=/var/lib/pitv-exit/tailscaled.state","--socket=/run/pitv-exit/tailscaled.sock",
            "--no-logs-no-support"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        stack.callback(stop,daemon)
        daemon.wait()
        raise RuntimeError("Tailscale stopped")


if __name__=="__main__":
    main()
