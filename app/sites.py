"""Single-site HDMI configuration shared by the browser, admin and CEC."""
import fcntl
import json
import os
import tempfile
from copy import deepcopy
from contextlib import contextmanager
from urllib.parse import urlparse

COMBINED = "baiamonte_miami"
MOTION = ("auto", "full", "reduced")


def motion_mode(choice, model):
    if choice in ("full", "reduced"):
        return choice
    return "reduced" if "raspberry pi 3" in model.lower() else "full"


PAIR = ("baiamonte", "miami")
LOCAL = {"miami": "http://192.168.86.10:8106/", "baiamonte": "http://192.168.0.10:8101/"}
MTLS = {"miami": "http://127.0.0.1:18206/", "baiamonte": "http://127.0.0.1:18201/"}
EDGE = {"miami": "http://127.0.0.1:18106/", "baiamonte": "http://127.0.0.1:18101/"}
EXTRA = {
    "airport": ("Airport TV", "http://192.168.86.155:8999/tv", "Rahamin ADS-B · Airport TV"),
    "baiamonte_ais": ("Baiamonte AIS", "http://192.168.0.10:8999/tv", "Baiamonte AIS · TV Map"),
    "adsb": ("Rahamin ADS-B TV", "http://192.168.86.155:8998/tv", "Rahamin ADS-B · TV Map"),
    "ais": ("AIS TV", "http://192.168.86.196:8999/tv?area=miami", "Rahamin AIS · TV Map"),
}
LOCAL.update({key:value[1] for key,value in EXTRA.items()})
EDGE.update(airport="http://127.0.0.1:18999/tv", adsb="http://127.0.0.1:18998/tv",
            ais="http://127.0.0.1:18199/tv?area=miami")


def label(site):
    if site == COMBINED:
        return "Baiamonte/Miami"
    return EXTRA[site][0] if site in EXTRA else site.title()


def routes(site):
    return [mapping[site] for mapping in (LOCAL, EDGE, MTLS) if site in mapping]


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
    # Migrations compare raw against disk before committing. Enriching the
    # nested outputs in place would make an unchanged file look modified.
    data = deepcopy(raw)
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
        if not isinstance(output, dict) or output.get("primary") not in (*LOCAL, COMBINED):
            raise ValueError("Choose a supported dashboard")
        for key in EXTRA:
            output[key] = LOCAL[key]
        for name in LOCAL:
            url = output.get(name)
            if not isinstance(url, str) or not url or any(c.isspace() for c in url):
                raise ValueError("Invalid dashboard URL")
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.port == 0:
                raise ValueError("Invalid dashboard address")
    first, second = outputs
    key = first["primary"]
    def start(output):
        site = output["primary"]
        return LOCAL[PAIR[0]] if site == COMBINED else output[site]
    data["pages"] = [dict(name=label(key), url=start(first), enabled=True)]
    data["secondary_display_url"] = start(second)
    return data
