import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "app" / "server.py"
CONFIG_EDIT = ROOT / "scripts" / "kiosk-config-edit.py"


def load_server(tmp, profile="multi"):
    os.environ["KIOSK_HARDWARE_PROFILE"] = profile
    os.environ["KIOSK_STATE_DIR"] = tmp
    os.environ["KIOSK_CONFIG"] = str(Path(tmp) / "kiosk.json")
    os.environ["KIOSK_CREDENTIALS"] = str(Path(tmp) / "admin.json")
    spec = importlib.util.spec_from_file_location("kiosk_server_review", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AdminPageFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()
        for key in ("KIOSK_HARDWARE_PROFILE", "KIOSK_STATE_DIR", "KIOSK_CONFIG", "KIOSK_CREDENTIALS"):
            os.environ.pop(key, None)

    def test_remote_form_sends_session_csrf_token(self):
        server = load_server(self.tmp.name)
        form = server.remote_panel({"csrf": "token-123"})
        self.assertIn('action="/admin/remote"', form)
        self.assertIn('<input type="hidden" name="csrf" value="token-123">', form)

    def test_non_ascii_login_is_rejected_without_error(self):
        server = load_server(self.tmp.name)
        self.assertFalse(server.check_credentials("é", "x"))
        self.assertFalse(server.check_credentials("admin", "pässword"))
        self.assertFalse(server.check_credentials("admin", "admin"))

    def test_initial_admin_rotation_and_lockout(self):
        server = load_server(self.tmp.name)
        server.atomic_json_write(server.CREDENTIALS_PATH, server.password_record("admin", "admin"))
        server.load_credentials(startup=True)
        password = server.INITIAL_PASSWORD.read_text().strip()
        self.assertNotEqual(password, "admin")
        with patch.object(server.time, "monotonic", return_value=10):
            for _ in range(5):
                self.assertEqual(server.login_attempt("phone", "admin", "wrong"), 401)
            self.assertEqual(server.login_attempt("phone", "admin", password), 429)
            self.assertEqual(server.login_attempt("other", "admin", password), 200)
        with patch.object(server.time, "monotonic", return_value=311):
            self.assertEqual(server.login_attempt("phone", "admin", password), 200)

    def test_negative_length_rejected_before_read(self):
        server = load_server(self.tmp.name)
        handler = object.__new__(server.Handler)
        handler.headers = {"Content-Length": "-1"}
        with self.assertRaises(ValueError):
            handler.form()

    def test_package_failure_precedes_merge_and_mom_skips_openvpn(self):
        updater = (ROOT / "scripts/update-kiosk.sh").read_text()
        self.assertLess(updater.index('sh -eu -c "$packages"'), updater.index("git merge --ff-only"))
        package = (ROOT / "scripts/install-required-packages.sh").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            # No tools in PATH; fake apt only, never run a real install.
            fake = Path(tmp) / "apt-get"
            fake.write_text('#!/bin/sh\necho "$@"\n[ "$1" = update ]\n')
            fake.chmod(0o700)
            for variant in ("mom", "rahamin"):
                result = subprocess.run(["/bin/sh", "-c", package], capture_output=True, text=True,
                                        env={"KIOSK_VARIANT":variant, "PATH":tmp})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("install -y", result.stdout)
                self.assertEqual("openvpn" in result.stdout, variant != "mom")

    def test_tv_keyboard_card_only_on_pi_zero(self):
        source = SERVER.read_text(encoding="utf-8")
        self.assertIn('tv_keyboard = "" if HARDWARE_PROFILE != "zero" else', source)
        # The endpoint still refuses other profiles.
        self.assertIn('if HARDWARE_PROFILE != "zero":\n                    raise ValueError("TV keyboard', source)


class RootFileTrustFixes(unittest.TestCase):
    def test_refuses_root_owned_config_for_non_root_kiosk(self):
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location("config_edit", CONFIG_EDIT)
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kiosk.json"
            path.write_text("{}")
            meta = list(path.stat())
            meta[4] = 0
            with patch.object(helper.os, "fstat", return_value=os.stat_result(meta)):
                self.assertFalse(helper.edit("dual-hdmi", path, 1001, 1001))
            self.assertEqual(path.read_text(), "{}")

    def run_edit(self, mode, path):
        return subprocess.run([sys.executable, "-I", str(CONFIG_EDIT), mode, str(path),
                               str(os.getuid()), str(os.getgid())], capture_output=True, text=True)

    def test_config_edit_updates_regular_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kiosk.json"
            path.write_text(json.dumps({"pages": [{"enabled": True, "url": "http://192.168.0.10:8123/x"}]}))
            self.assertEqual(self.run_edit("baiamonte-edge", path).returncode, 0)
            self.assertEqual(json.loads(path.read_text())["pages"][0]["url"], "http://127.0.0.1:18101")
            self.assertEqual(self.run_edit("dual-hdmi", path).returncode, 0)
            self.assertTrue(json.loads(path.read_text())["secondary_display_enabled"])

    def test_dual_hdmi_marker_requires_successful_edit_after_home_repair(self):
        script = (ROOT / "scripts/apply-system-config.sh").read_text()
        start = script.index("DUAL_HDMI_DEFAULT_MARKER=")
        self.assertLess(script.index('touch "$STATE_DIR/home-ownership-v1"'), start)
        block = script[start:script.index("\nesac", start)+5]
        block = block.replace("/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json", "$STATE_DIR/kiosk.json")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kiosk.json"
            marker = Path(tmp) / "dual-hdmi-default-v1"
            def run(uid):
                env = dict(os.environ, APP_DIR=str(ROOT), STATE_DIR=tmp, KIOSK_VARIANT="rahamin",
                           HARDWARE_MODEL="Raspberry Pi 4 Model B", KIOSK_UID=str(uid), KIOSK_GID=str(os.getgid()))
                return subprocess.run(["sh", "-eu", "-c", block], env=env, capture_output=True, text=True)
            self.assertEqual(run(os.getuid()).returncode, 0)
            self.assertFalse(marker.exists())
            path.write_text("{}")
            refused = run(os.getuid()+1)
            # A refusal is reported and retried; it must not stop the rest of setup.
            self.assertEqual(refused.returncode, 0)
            self.assertIn("kiosk.json not edited", refused.stderr)
            self.assertIn("will retry", refused.stderr)
            self.assertFalse(marker.exists())
            self.assertEqual(run(os.getuid()).returncode, 0)
            self.assertTrue(marker.exists())
            self.assertTrue(json.loads(path.read_text())["secondary_display_enabled"])
            path.write_text('{"secondary_display_enabled": false}')
            self.assertEqual(run(os.getuid()).returncode, 0)
            self.assertFalse(json.loads(path.read_text())["secondary_display_enabled"])

    def test_config_edit_does_not_follow_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "protected.json"
            original = json.dumps({"pages": [], "keep": "me"})
            target.write_text(original)
            link = Path(tmp) / "kiosk.json"
            link.symlink_to(target)
            self.assertNotEqual(self.run_edit("dual-hdmi", link).returncode, 0)
            self.assertEqual(target.read_text(), original)
            link.unlink()
            os.link(target, link)
            self.assertNotEqual(self.run_edit("dual-hdmi", link).returncode, 0)
            self.assertEqual(target.read_text(), original)

    def test_baiamonte_edge_rejects_hostnames_that_break_nginx_config(self):
        script = (ROOT / "scripts" / "rahamin-kiosk-baiamonte-edge").read_text(encoding="utf-8")
        code = re.search(r"<<'PY'\n(.*?)\nPY\n", script, re.S).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "edge.py"
            helper.write_text(code)

            def accepts(origin):
                env = Path(tmp) / "edge.env"
                env.write_text(f"BAIAMONTE_CLOUD_ORIGIN={origin}\n"
                               "CLOUDFLARE_ACCESS_CLIENT_ID=abcdefgh.access\n"
                               "CLOUDFLARE_ACCESS_CLIENT_SECRET=abcdefghsecret\n")
                result = subprocess.run([sys.executable, "-I", str(helper), str(env), str(Path(tmp) / "out.conf")],
                                        capture_output=True, text=True)
                return result.returncode == 0

            self.assertTrue(accepts("https://tv.example.com"))
            for origin in ("https://tv.example.com;evil", "'https://a.com;include x;#'", 'https://a.com";x'):
                self.assertFalse(accepts(origin), origin)

    def test_updater_log_is_not_written_by_root_in_kiosk_folder(self):
        updater = (ROOT / "scripts" / "update-kiosk.sh").read_text(encoding="utf-8")
        self.assertIn("UPDATE_LOG_DIR=/var/log/tv-kiosk", updater)
        self.assertNotIn("/home/kiosk/.config/tv-kiosk/update.log", updater)
        self.assertNotIn("-o kiosk -g kiosk /dev/null \"$UPDATE_LOG\"", updater)
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        self.assertNotIn('chown "$KIOSK_USER:$KIOSK_USER" "$KIOSK_CONFIG"', setup)
        self.assertEqual(setup.count("kiosk-config-edit.py"), 2)


if __name__ == "__main__":
    unittest.main()


class FollowUpFixes(unittest.TestCase):
    def test_setup_screen_no_longer_offers_rejected_default_login(self):
        source = SERVER.read_text(encoding="utf-8")
        self.assertNotIn("admin / admin", source)
        self.assertIn("initial-admin-password", source)

    def test_refused_config_edit_does_not_abort_system_setup(self):
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        for line in setup.splitlines():
            if "kiosk-config-edit.py" in line:
                stripped = line.strip()
                self.assertTrue(stripped.startswith("if ") or stripped.endswith("||"), line)
        # Under set -eu, a command in an if-condition or before || does not exit.
        script = 'set -eu\nif false; then :; else echo retry; fi\nfalse || echo warned\necho reached\n'
        result = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.stdout.split(), ["retry", "warned", "reached"])

    def test_offline_upload_clears_invalid_pending_placeholder(self):
        source = SERVER.read_text(encoding="utf-8")
        self.assertIn("pending.is_symlink() or (pending.exists() and not pending.is_file())", source)

    def test_admin_rejects_non_ascii_wifi_password(self):
        source = SERVER.read_text(encoding="utf-8")
        self.assertIn('data["wifi_password"].isascii()', source)


class LoginLimitPerAddress(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()
        for key in ("KIOSK_HARDWARE_PROFILE", "KIOSK_STATE_DIR", "KIOSK_CONFIG", "KIOSK_CREDENTIALS"):
            os.environ.pop(key, None)

    def test_failures_elsewhere_do_not_lock_out_the_administrator(self):
        from unittest.mock import patch
        server = load_server(self.tmp.name)
        with patch.object(server, "check_credentials", side_effect=lambda u, p: p == "right"), \
             patch.object(server.time, "monotonic", return_value=10):
            for n in range(60):
                for _ in range(5):
                    self.assertEqual(server.login_attempt(f"10.0.0.{n}", "admin", "wrong"), 401)
            self.assertEqual(server.login_attempt("10.0.1.1", "admin", "right"), 200)
            self.assertEqual(server.login_attempt("10.0.0.1", "admin", "right"), 429)

    def test_tracked_addresses_stay_bounded(self):
        from unittest.mock import patch
        server = load_server(self.tmp.name)
        with patch.object(server, "LOGIN_TRACKED", 3), \
             patch.object(server, "check_credentials", return_value=False), \
             patch.object(server.time, "monotonic", side_effect=range(100, 200)):
            for n in range(5):
                server.login_attempt(f"10.0.0.{n}", "admin", "wrong")
        self.assertEqual(sorted(server.LOGIN_FAILURES), ["10.0.0.2", "10.0.0.3", "10.0.0.4"])
