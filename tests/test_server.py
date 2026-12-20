import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "app" / "server.py"


class KioskServerTests(unittest.TestCase):
    def test_web_service_keeps_privilege_isolation_for_admin_helpers(self):
        service = (MODULE_PATH.parents[1] / "systemd" / "tv-kiosk-web.service").read_text()
        self.assertIn("NoNewPrivileges=true", service)
        self.assertIn("PrivateTmp=true", service)

        source = MODULE_PATH.read_text()
        self.assertIn("atomic_text_write(ACTION_REQUEST_PATH", source)
        self.assertNotIn('subprocess.run(["sudo", "-n", str(helper), action]', source)
        self.assertNotIn('subprocess.run(["sudo", "-n", "/usr/local/sbin/rahamin-kiosk-network"', source)

    def test_default_playlist_contains_both_weather_pages(self):
        default = json.loads((MODULE_PATH.parents[1] / "config" / "kiosk.json").read_text(encoding="utf-8"))
        weather = {page["name"]: page for page in default["pages"][3:]}
        self.assertEqual(weather["Miami Weather"]["url"], "http://192.168.86.196:8999/miami")
        self.assertEqual(weather["Sicily Weather"]["url"], "http://192.168.86.196:8999/sicily")
        self.assertTrue(all(page["enabled"] for page in weather.values()))
        self.assertEqual(default["rotation_seconds"], 45)

    def test_pi_zero_default_contains_one_baiamonte_page(self):
        default = json.loads((MODULE_PATH.parents[1] / "config" / "kiosk-zero.json").read_text(encoding="utf-8"))
        self.assertEqual(len(default["pages"]), 1)
        self.assertEqual(default["pages"][0]["name"], "Baiamonte TV Dashboard")

    def test_mom_variant_uses_dual_display_default(self):
        self.assertEqual(self.module.default_config_name("mom", "multi"), "kiosk-mom.json")
        default = json.loads((MODULE_PATH.parents[1] / "config" / "kiosk-mom.json").read_text(encoding="utf-8"))
        self.assertTrue(default["secondary_display_enabled"])
        self.assertEqual(len([page for page in default["pages"] if page["enabled"]]), 5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config = {
            "title": "Test Kiosk",
            "listen_port": 8999,
            "rotation_seconds": 25,
            "transition_seconds": 0.7,
            "zoom_percent": 100,
            "audio_enabled": True,
            "audio_volume": 60,
            "show_status": True,
            "background": "#080706",
            "theme": "rahamin",
            "pages": [
                {"name": "One", "url": "http://example.test/one", "enabled": True},
                {"name": "Two", "url": "http://example.test/two", "enabled": False},
                {"name": "Airport Board", "url": "http://example.test/board", "enabled": True},
                {"name": "Four", "url": "", "enabled": False},
                {"name": "Five", "url": "", "enabled": False},
            ],
        }
        config_path = Path(self.tmp.name) / "kiosk.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        os.environ["KIOSK_CONFIG"] = str(config_path)
        os.environ["KIOSK_CREDENTIALS"] = str(Path(self.tmp.name) / "admin.json")
        spec = importlib.util.spec_from_file_location("kiosk_server", MODULE_PATH)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.config = self.module.load_config()

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("KIOSK_CONFIG", None)
        os.environ.pop("KIOSK_CREDENTIALS", None)

    def get(self, path):
        status, _content_type, body = self.module.render_path(path, self.config)
        return status, body

    def test_rotation_page_includes_enabled_pages_only(self):
        status, body = self.get("/tv")
        self.assertEqual(status, 200)
        self.assertIn("example.test/one", body)
        self.assertNotIn("example.test/two", body)
        self.assertIn("example.test/board", body)
        self.assertIn('"rotation_seconds":25', body)

    def test_airport_aliases_show_only_board(self):
        for path in ("/airport-tv", "/tv/airport"):
            status, body = self.get(path)
            self.assertEqual(status, 200)
            self.assertIn("example.test/board", body)
            self.assertNotIn("example.test/one", body)

    def test_health(self):
        status, body = self.get("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok", "name": "Pi TV Kiosk"})

    def test_unique_admin_login_and_change(self):
        self.module.load_credentials(startup=True)
        initial = self.module.INITIAL_PASSWORD
        self.assertEqual(initial.stat().st_mode & 0o777, 0o600)
        password = initial.read_text().strip()
        with self.assertRaises(ValueError):
            self.module.change_credentials(password, "captain", "too-short", "too-short")
        self.module.change_credentials(password, "captain", "new-long-secret", "new-long-secret")
        self.assertFalse(initial.exists())
        self.assertFalse(self.module.check_credentials("admin", "admin"))
        self.assertTrue(self.module.check_credentials("captain", "new-long-secret"))

    def test_pi_tv_icon(self):
        status, body = self.get("/pi-tv-kiosk.svg")
        self.assertEqual(status, 200)
        self.assertIn("<svg", body)

    def test_admin_page_uses_pi_tv_name_and_management_sections(self):
        _token, csrf = self.module.new_session("admin")
        body = self.module.admin_page(self.config, {"username": "admin", "csrf": csrf})
        self.assertIn("Pi TV Kiosk", body)
        self.assertIn("Miami Shores Residence", body)
        self.assertIn("/pi-tv-kiosk.svg", body)
        self.assertIn("Rotation time", body)
        self.assertIn("Page zoom", body)
        self.assertIn("HDMI audio volume", body)
        self.assertIn("Enable audio through the TV", body)
        self.assertIn("Samsung remote (Anynet+)", body)
        self.assertIn("Fast-forward/Rewind zoom in/out", body)
        self.assertIn("Web port", body)
        self.assertIn("Up to five full-screen pages", body)
        self.assertIn("NETWORK CONFIGURATION", body)
        self.assertIn("Raspberry Pi health", body)
        self.assertIn("Force update now", body)
        self.assertIn("Start display", body)
        self.assertIn("Stop display", body)
        self.assertIn("Reboot Pi", body)
        self.assertIn("Change administrator login", body)
        self.assertIn("Baiamonte display on HDMI 2", body)
        self.assertIn("PI 4 / PI 5", body)
        self.assertIn("CloudConnexa", body)

    def test_authenticated_admin_identifies_each_kiosk_without_assuming_tv_size(self):
        _token, csrf = self.module.new_session("admin")
        session = {"username": "admin", "csrf": csrf}
        snapshot = {**self.module.system_snapshot(), "hostname": "bai-office-32"}
        office = self.module.admin_page(
            {**self.config, "title": "Baiamonte Office 32 & TV"}, session, snapshot=snapshot
        )
        big_screen = self.module.admin_page(
            {**self.config, "title": "Baiamonte Big Samsung"}, session,
            snapshot={**snapshot, "hostname": "bai-big-samsung"},
        )
        self.assertIn("<h1>Baiamonte Office 32 &amp; TV</h1>", office)
        self.assertIn("<strong>Hostname:</strong> bai-office-32", office)
        self.assertIn("<title>Baiamonte Office 32 &amp; TV (bai-office-32) | Pi TV Kiosk</title>", office)
        self.assertIn("<h1>Baiamonte Big Samsung</h1>", big_screen)
        self.assertNotIn("bai-office-32", big_screen)
        self.assertNotIn("SAMSUNG 75-INCH DISPLAY", office)
        self.assertNotIn("bai-office-32", self.module.login_page())
        self.assertNotIn("bai-office-32", self.get("/healthz")[1])

    def test_baiamonte_admin_documents_arrow_map_zoom(self):
        _token, csrf = self.module.new_session("admin")
        original = self.module.KIOSK_VARIANT
        try:
            self.module.KIOSK_VARIANT = "baiamonte"
            body = self.module.admin_page(self.config, {"username": "admin", "csrf": csrf})
        finally:
            self.module.KIOSK_VARIANT = original
        self.assertIn("Left/Right change pages", body)
        self.assertIn("Up/Down zoom only the active ADS-B, AIS, or weather map", body)
        self.assertIn("Play/Pause pauses or resumes rotation", body)
        self.assertIn("Volume and Channel rockers", body)

    def test_rejects_non_http_page_url(self):
        broken = dict(self.config)
        broken["pages"] = [dict(page) for page in self.config["pages"]]
        broken["pages"][0]["url"] = "file:///etc/passwd"
        with self.assertRaises(ValueError):
            self.module.validate_config(broken)

    def test_migrates_three_old_pages_to_five(self):
        old = {**self.config, "pages": self.config["pages"][:3]}
        for page in old["pages"]:
            page.pop("enabled", None)
        migrated = self.module.validate_config(old)
        self.assertEqual(len(migrated["pages"]), 5)
        self.assertTrue(all(page["enabled"] for page in migrated["pages"][:3]))
        self.assertFalse(any(page["enabled"] for page in migrated["pages"][3:]))

    def test_requires_at_least_one_enabled_page(self):
        broken = {**self.config, "pages": [{**page, "enabled": False} for page in self.config["pages"]]}
        with self.assertRaises(ValueError):
            self.module.validate_config(broken)

    def test_accepts_only_supported_zoom_levels(self):
        self.assertEqual(self.module.validate_config({**self.config, "zoom_percent": 125})["zoom_percent"], 125)
        with self.assertRaises(ValueError):
            self.module.validate_config({**self.config, "zoom_percent": 123})

    def test_validates_hdmi_audio_settings(self):
        configured = self.module.validate_config({**self.config, "audio_enabled": False, "audio_volume": 75})
        self.assertFalse(configured["audio_enabled"])
        self.assertEqual(configured["audio_volume"], 75)
        with self.assertRaises(ValueError):
            self.module.validate_config({**self.config, "audio_volume": 101})

    def test_validates_second_hdmi_baiamonte_settings(self):
        configured = self.module.validate_config({
            **self.config,
            "secondary_display_enabled": True,
            "secondary_display_url": "http://192.168.0.10:8123",
            "secondary_zoom_percent": 110,
        })
        self.assertTrue(configured["secondary_display_enabled"])
        self.assertEqual(configured["secondary_zoom_percent"], 110)
        with self.assertRaises(ValueError):
            self.module.validate_config({**self.config, "secondary_display_url": "file:///tmp/dashboard"})

    def test_validates_full_network_request(self):
        form = {
            "hostname": "rahamin-kiosk",
            "wifi_enabled": "on",
            "wifi_autoconnect": "on",
            "wifi_ssid": "Home",
            "wifi_password": "",
            "wifi_security": "wpa-psk",
            "wifi_mac_policy": "preserve",
            "ethernet_enabled": "on",
            "wifi_ipv4_mode": "auto",
            "wifi_ipv6_mode": "auto",
            "ethernet_ipv4_mode": "manual",
            "ethernet_ipv4_address": "192.168.86.50/24",
            "ethernet_ipv4_gateway": "192.168.86.1",
            "ethernet_ipv4_dns": "1.1.1.1",
            "ethernet_ipv6_mode": "disabled",
        }
        result = self.module.validate_network_request(form)
        self.assertEqual(result["ethernet_ipv4_address"], "192.168.86.50/24")
        self.assertTrue(result["wifi_enabled"])


if __name__ == "__main__":
    unittest.main()
