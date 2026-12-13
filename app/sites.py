"""Single-site HDMI configuration shared by the browser, admin and CEC."""
import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from urllib.parse import urlparse

LOCAL = {"miami": "http://192.168.86.10:8106/", "baiamonte": "http://192.168.0.10:8101/"}
MTLS = {"miami": "http://127.0.0.1:18206/", "baiamonte": "http://127.0.0.1:18201/"}
EDGE = {"miami": "http://127.0.0.1:18106/", "baiamonte": "http://127.0.0.1:18101/"}


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def store(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, indent=2)
        tmp.write("\n")
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def backup(path, raw):
    dest = path.with_suffix(".before-sites.json")
    if "outputs" not in raw and not dest.exists():
        store(dest, raw)


def normalize(raw):
    data = dict(raw)
    if "outputs" not in data:
        pages = [p for p in data.get("pages", []) if p.get("enabled", True)]
        if not pages or len(data.get("pages", [])) > 5 or not pages[0].get("url"):
            raise ValueError("A dashboard URL is required")
        url = pages[0]["url"]
        second = data.get("secondary_display_url", LOCAL["baiamonte"])
        outputs = []
        for i, address in enumerate((url, second)):
            parsed = urlparse(address)
            site = "baiamonte" if i or "baiamonte" in str(pages[0].get("name", "")).lower() or parsed.port in (18101, 8101, 8123) else "miami"
            if parsed.port in (8106, 18106):
                site = "miami"
            routes = dict(LOCAL)
            if (address.rstrip("/") not in [u.rstrip("/") for u in EDGE.values()]
                    and address.rstrip("/") != "http://192.168.0.10:8123"
                    and not (not i and parsed.hostname in ("192.168.86.155", "192.168.86.196", "127.0.0.1")
                             and parsed.port in (8998, 8999, 18998, 18999, 18199))):
                routes[site] = address
            outputs.append(dict(routes, primary=site))
        data["outputs"] = outputs
    outputs = data["outputs"]
    if not isinstance(outputs, list) or len(outputs) != 2:
        raise ValueError("Two HDMI settings required")
    for output in outputs:
        if not isinstance(output, dict) or output.get("primary") not in LOCAL:
            raise ValueError("Choose Miami or Baiamonte")
        for name in LOCAL:
            url = output.get(name)
            if not isinstance(url, str) or not url or any(c.isspace() for c in url):
                raise ValueError("Invalid dashboard URL")
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.port == 0:
                raise ValueError("Invalid dashboard address")
    first, second = outputs
    key = first["primary"]
    data["pages"] = [dict(name=key.title(), url=first[key], enabled=True)]
    data["secondary_display_url"] = second[second["primary"]]
    return data
