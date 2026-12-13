#!/usr/bin/env python3
"""Private kiosk status and bounded interactions for locally paired TV remotes."""
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"app"))
import sites
STATE = Path(os.environ.get("KIOSK_STATE_DIR", Path.home() / ".config" / "tv-kiosk"))
UPDATE_WATCHER = Path("/etc/systemd/system/tv-kiosk-action.path")
BUTTONS = {
    "close_panel": "Back", "toggle_panel": "Info", "select": "OK",
    "up": "Up", "down": "Down", "previous_page": "Left / Previous",
    "next_page": "Right / Next", "play_pause": "Play / Pause",
    "zoom_in": "Zoom in", "zoom_out": "Zoom out", "zoom_reset": "Reset zoom",
}
TTL = 35
ARM_MAX = 12


def read_data(path, limit=2048):
    with path.open(encoding="utf-8") as source:
        return source.read(limit)


def values(state=STATE):
    result = {"picture_ports": "Waiting for display status", "picture_recovery": "Not reported",
              "remote_adapter": "Not reported", "remote_last_button": "No mapped button received yet"}
    try:
        p = state / "hdmi-status.json"
        data = json.loads(read_data(p))
        if time.time() - p.stat().st_mtime < 90:
            for key in ("ports", "recovery"):
                if isinstance(data.get(key), str):
                    result["picture_" + key] = data[key][:240]
        else:
            result["picture_ports"] = "Display status is stale"
    except (OSError, ValueError, AttributeError):
        pass
    try:
        device = read_data(state / "cec-adapter.status").strip()
        if re.fullmatch(r"/dev/cec[0-9]{1,3}", device):
            result["remote_adapter"] = device
    except (OSError, ValueError):
        pass
    try:
        key, stamp = read_data(state / "cec-button.status").strip().split("|", 1)
        if key in BUTTONS and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp):
            result["remote_last_button"] = f"{BUTTONS[key]} · {stamp}"
    except (OSError, ValueError):
        pass
    return result


def measured(path, convert, fallback="Unavailable"):
    try:
        return convert(read_data(Path(path), 8192))
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return fallback


def pi_rows():
    def memory(s):
        fields = dict((k, int(v)) for k, v in re.findall(r"^(MemTotal|MemAvailable):\s*(\d+)", s, re.M))
        return f"{(fields['MemTotal']-fields['MemAvailable'])//1024} / {fields['MemTotal']//1024} MB used"
    disk = shutil.disk_usage("/")
    try:
        version = subprocess.run(
            ["git", "-c", "safe.directory=/opt/tv-kiosk", "-C", "/opt/tv-kiosk", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        ).stdout.strip()
        if not re.fullmatch(r"[a-f0-9]{7,40}", version):
            version = "Unavailable"
    except (OSError, subprocess.SubprocessError):
        version = "Unavailable"
    return [
        ("Uptime", measured("/proc/uptime", lambda s: f"{int(float(s.split()[0]))//3600} h {int(float(s.split()[0]))//60%60} min")),
        ("CPU temperature", measured("/sys/class/thermal/thermal_zone0/temp", lambda s: f"{int(s)/1000:.1f} °C")),
        ("Memory", measured("/proc/meminfo", memory)),
        ("Storage free", f"{disk.free / 2**30:.1f} GB"),
        ("Installed version", version),
    ]


def atomic_write(path, payload, *, no_replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".status-", mode="w", encoding="utf-8", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            if no_replace:
                os.link(tmp, path)
            else:
                os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def show_expression(origin, title, rows, hint, close=False, require=False):
    return """(() => {
      if (location.origin !== %s || document.visibilityState !== 'visible' || !document.body ||
          /^\\/(?:admin|setup|login|auth)(?:\\/|$)/.test(location.pathname)) return false;
      const id = 'rahamin-local-status-card';
      let card=document.getElementById(id);
      if (%s) { if (!card) return false; card.remove(); return true; }
      if (%s && !card) return false;
      if (!card) {
        card=document.createElement('aside'); card.id=id; card.setAttribute('role','status');
        Object.assign(card.style,{position:'fixed',zIndex:'2147483647',right:'3vw',top:'10vh',
          width:'min(45vw,840px)',maxHeight:'75vh',overflow:'auto',padding:'clamp(16px,2.3vw,55px)',
          background:'#10212a',color:'#fff',border:'2px solid #ebc771',borderRadius:'12px',
          boxShadow:'0 12px 50px #000a',font:'clamp(16px,1.25vw,34px) system-ui',textAlign:'left'});
        document.body.appendChild(card);
      }
      card.replaceChildren();
      const header=document.createElement('h2'); header.textContent=%s;
      header.style.margin='0 0 .65em'; card.appendChild(header);
      for (const [label,value] of %s) {
        const line=document.createElement('div'), key=document.createElement('strong');
        key.textContent=label+(value?': ':''); line.appendChild(key); line.appendChild(document.createTextNode(value));
        if(label.startsWith('› ')) Object.assign(line.style,{background:'#ebc771',color:'#10212a',borderRadius:'8px',padding:'.3em .5em'});
        line.style.marginBottom='.4em'; card.appendChild(line);
      }
      const tip=document.createElement('p'); tip.textContent=%s; tip.style.color='#ebc771';
      tip.style.margin='1em 0 0'; card.appendChild(tip);
      clearTimeout(card.kioskStatusTimer); card.kioskStatusTimer=setTimeout(()=>card.remove(),35000);
      return true;
    })()""" % tuple(json.dumps(x, ensure_ascii=True) for x in (origin, close, require, title, rows, hint))


def available(runtime, keys):
    from concurrent.futures import ThreadPoolExecutor
    def probe(key):
        for url in sites.routes(key):
            if runtime["tv_available"](url,key,timeout=0.85):
                return url
        return None
    with ThreadPoolExecutor(max_workers=6) as pool:
        return {key:url for key,url in zip(keys,pool.map(probe,keys)) if url}


def card_action(action, offset, runtime, state=STATE, now=None):
    """The local CEC listener requests only a selected fixed action after explicit confirmation."""
    port = runtime["DEBUG_PORT"] + offset
    try:
        config = runtime["load_config"]()
        configured = [p["url"] for p in config.get("pages", [])]
        if config.get("secondary_display_enabled"):
            configured.append(config["secondary_display_url"])
        allowed = {runtime["dashboard_origin"](u) for u in configured}
        if any(config.get("combined", ())):
            allowed.update(runtime["dashboard_origin"](u) for k in sites.PAIR for u in sites.routes(k))
        for site in sites.LOCAL:
            routes = sites.routes(site)
            if any(u.rstrip("/") == r.rstrip("/") for u in configured for r in routes):
                allowed.update(runtime["dashboard_origin"](r) for r in routes)
        if "http://127.0.0.1:18101" in allowed:
            allowed.add("http://192.168.0.10:8101")
        allowed.discard(None)
        targets = [p for p in runtime["devtools"]("/json/list", port=port, timeout=0.5) if p.get("type") == "page"]
        if len(targets) != 1:
            return False
        target = targets[0]
        origin = runtime["dashboard_origin"](target.get("url"))
        ws = urlparse(target.get("webSocketDebuggerUrl", ""))
        tab = target.get("id")
        if (not origin or origin not in allowed or not isinstance(tab, str) or
                ws.scheme != "ws" or ws.netloc != f"127.0.0.1:{port}" or
                ws.path != f"/devtools/page/{tab}" or ws.query or ws.fragment):
            return False
        now = time.monotonic() if now is None else now
        marker = state / f"tv-remote-card-{offset}.json"

        if action.startswith("key:"):
            keys = {"previous_page":("ArrowLeft",37),"next_page":("ArrowRight",39),
                    "up":("ArrowUp",38),"down":("ArrowDown",40),"select":("Enter",13),
                    "close_panel":("Escape",27),"toggle_panel":("ContextMenu",93),
                    "play_pause":(" ",32),"zoom_in":("ArrowUp",38),"zoom_out":("ArrowDown",40)}
            name=action[4:]
            if name not in keys:
                return False
            check = """(() => {if (document.visibilityState!=='visible'||location.origin!==%s||
              /^\\/(admin|setup|login|auth)(\\/|$)/.test(location.pathname)) return 'blocked';
              return document.getElementById('tvControlPanel')?.hidden ? 'closed':'ready';})()""" % json.dumps(origin)
            result=runtime["websocket_command"](ws.geturl(),"Runtime.evaluate",
                {"expression":check,"returnByValue":True},timeout=0.7).get("result",{}).get("value")
            if result not in ("closed","ready"):
                return False
            if name=="select" and result=="closed":
                name="toggle_panel"
            key,vk=keys[name]
            for event in ("keyDown","keyUp"):
                runtime["websocket_command"](ws.geturl(),"Input.dispatchKeyEvent",
                    dict(type=event,key=key,code="Space" if key==" " else key,
                         windowsVirtualKeyCode=vk,nativeVirtualKeyCode=vk),timeout=0.7)
            return True

        def show(title="", rows=(), hint="", close=False, require=False):
            expr = show_expression(origin, title, rows, hint, close, require)
            reply = runtime["websocket_command"](ws.geturl(), "Runtime.evaluate",
                {"expression": expr, "returnByValue": True}, timeout=0.5)
            return reply.get("result", {}).get("value") is True

        actions = {"force-update": "Force Update", "reboot": "Reboot Pi"}

        def write_card(kind, **extra):
            atomic_write(marker, json.dumps({"tab": tab, "url": target.get("url"),
                                              "opened": now, "kind": kind, **extra}))

        def show_menu(selected, hint="Up: Force Update · Down: Reboot · OK: select · Back: close", require=False):
            return show("Update & Reboot",
                        [(label, "Selected" if key == selected else "") for key, label in actions.items()],
                        hint, require=require)

        path = state/"kiosk.json"
        def picker(keys, selected, current, note="↑ ↓ Choose · OK Switch · Back Cancel"):
            rows = []
            for key in keys:
                name = sites.label(key)
                rows.append((("› " if selected==key else "")+name,"Current" if key==current else ""))
            if show(f"Choose dashboard · HDMI {offset+1}",rows,note,require=True):
                write_card("dashboards",keys=keys,selected=selected,current=current)
                return True
            marker.unlink(missing_ok=True)
            return False

        if action=="dashboards":
            marker.unlink(missing_ok=True)
            cfg = sites.normalize(json.loads(path.read_text()))
            if offset and not cfg.get("secondary_display_enabled"):
                return False
            current = cfg["outputs"][offset]["primary"]
            if not show("Choose dashboard",[],"Checking local and backup connections…"):
                return False
            live = available(runtime,[k for k in sites.LOCAL if k!=current])
            keys = [k for k in sites.LOCAL if k==current or k in live]
            if current==sites.COMBINED or (runtime.get("HARDWARE_PROFILE")!="zero" and
                                           all(k==current or k in live for k in sites.PAIR)):
                keys.insert(2,sites.COMBINED)
            return picker(keys,current,current) if live else picker(keys,current,current,"No other dashboards responding · Back to close")
        if action in ("close", "home"):
            marker.unlink(missing_ok=True)
            closed = show(close=True)
            if action == "close":
                return closed
            if offset != 1:
                return closed
            # Only the verified secondary adapter reaches this path.
            expr = "location.origin === " + json.dumps(origin) + " && document.visibilityState === 'visible' && (setTimeout(()=>location.reload(),0),true)"
            reply = runtime["websocket_command"](ws.geturl(), "Runtime.evaluate",
                {"expression": expr, "returnByValue": True}, timeout=0.5)
            return reply.get("result", {}).get("value") is True
        if action in ("hdmi", "pi", "menu"):
            marker.unlink(missing_ok=True)
            if action == "hdmi":
                v = values(state)
                rows = [("HDMI ports", v["picture_ports"]), ("CEC adapter", v["remote_adapter"]),
                        ("Last mapped button", v["remote_last_button"]), ("Picture recovery", v["picture_recovery"])]
                shown = show("HDMI & Remote", rows, "Left: Samsung button test · Right: Local Pi · Back: close")
            elif action == "pi":
                shown = show("Local Pi", pi_rows(), "Back closes this card.")
            else:
                shown = show_menu("force-update")
            if shown:
                write_card(action)
            return shown
        if action not in ("arm", "confirm", "pick_update", "pick_reboot","left","testkey"):
            return False
        try:
            card = json.loads(read_data(marker))
        except (OSError, ValueError):
            return False
        if (card.get("tab") != tab or card.get("url") != target.get("url") or
                not 0 <= now-card.get("opened", -1000) < TTL):
            marker.unlink(missing_ok=True)
            return False
        if card.get("kind")=="dashboards":
            keys,selected,current = card["keys"],card["selected"],card["current"]
            if selected not in keys or any(k not in (*sites.LOCAL,sites.COMBINED) for k in keys):
                return False
            if action!="arm":
                step = -1 if action in ("left","pick_update") else 1
                return picker(keys,keys[(keys.index(selected)+step)%len(keys)],current)
            if selected==current:
                marker.unlink(missing_ok=True)
                return show(close=True,require=True)
            start = sites.PAIR[0] if selected==sites.COMBINED else selected
            route = available(runtime,[start]).get(start)
            if not route:
                return picker([k for k in keys if k!=selected],current,current,"Dashboard unavailable · choose another")
            if not show("Switching dashboard",[],selected.replace("_"," ").title(),require=True):
                return False
            marker.unlink(missing_ok=True)
            with sites.lock(path):
                raw = json.loads(path.read_text())
                cfg = sites.normalize(raw)
                output = cfg["outputs"][offset]
                if output["primary"]!=current or (offset and not cfg.get("secondary_display_enabled")):
                    return show("Display changed",[],"Open the menu again.")
                output["primary"]=selected
                if selected!=sites.COMBINED:
                    output[selected]=sites.LOCAL[selected]
                cfg=sites.normalize(cfg)
                if offset:
                    cfg["pages"]=raw["pages"]
                else:
                    cfg["secondary_display_url"]=raw.get("secondary_display_url",cfg["secondary_display_url"])
                if cfg.get("mom_single_sites"):
                    if offset:
                        cfg["secondary_display_url"]=route
                    else:
                        cfg["pages"][0]["url"]=route
                sites.backup(path,raw)
                sites.store(path,cfg)
            return True
        if (card.get("kind")=="hdmi" and action=="left") or (card.get("kind")=="tester" and action=="testkey"):
            count=card.get("count",0)+int(action=="testkey")
            value=read_data(state/f"remote-test-{offset}.status",100).strip() if count else "Press a button"
            rows=[("Accepted presses",str(count)),("Input",value),("Display",f"HDMI {offset+1}")]
            if show("Samsung · Button test",rows,"Back exits · No dashboard or system actions while testing",require=True):
                write_card("tester",count=count)
                return True
            marker.unlink(missing_ok=True)
            return False
        if action in ("left","testkey"):
            return False
        if card.get("kind") == "hdmi" and action == "confirm":
            if show("Local Pi", pi_rows(), "Back closes this card.", require=True):
                write_card("pi")
                return True
            marker.unlink(missing_ok=True)
            return False
        if card.get("kind") != "menu":
            return False
        selected = card.get("selected", "force-update")
        if selected not in actions:
            return False
        if action in ("pick_update", "pick_reboot"):
            selected = "force-update" if action == "pick_update" else "reboot"
            if show_menu(selected, require=True):
                write_card("menu", selected=selected)
                return True
            return False
        if not UPDATE_WATCHER.is_file():
            return show_menu(selected, "System actions are unavailable on this kiosk. Back closes.", require=True)
        if action == "arm":
            where = "This will restart the Pi and briefly blank the display." if selected == "reboot" else "An update may briefly interrupt the display."
            if show("Confirm " + actions[selected], [],
                    where + " Press Right within 12 seconds to confirm. Back cancels.", require=True):
                write_card("menu", selected=selected, armed=now)
                return True
            marker.unlink(missing_ok=True)
            return False
        armed = card.get("armed")
        if armed is None or not 0 <= now-armed <= ARM_MAX:
            if show_menu(selected, "Press OK first, then Right to confirm. Back closes.", require=True):
                write_card("menu", selected=selected)
                return True
            return False
        if not show("Update & Reboot", [], "Submitting " + actions[selected] + "…", require=True):
            return False
        marker.unlink(missing_ok=True)
        try:
            atomic_write(state / "action-request", selected + "\n", no_replace=True)
        except OSError:
            show("Update & Reboot", [], "Action was not queued. Use Admin to check. Back closes.")
        return True
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
        return False


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[2] not in ("0", "1"):
        raise SystemExit(1)
    runtime = runpy.run_path(str(Path(__file__).with_name("browser-controller.py")))
    raise SystemExit(0 if card_action(sys.argv[1], int(sys.argv[2]), runtime) else 1)
