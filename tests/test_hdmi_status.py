import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


status = module("hdmi_status", "scripts/hdmi-status.py")
browser = module("controller", "scripts/browser-controller.py")


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.watcher = self.state / "watcher"
        self.watcher.touch()
        self.origin = "http://192.168.0.10:8101"
        self.tab = {"id": "x", "url": self.origin + "/tv", "type": "page",
                    "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/x"}
        self.call = Mock(return_value={"result": {"value": True}})
        self.runtime = {"DEBUG_PORT":9222, "load_config":lambda:{"pages":[{"url":self.origin}]},
                        "dashboard_origin":browser.dashboard_origin,
                        "devtools":lambda *a, **kw:[self.tab], "websocket_command":self.call}
        self.addCleanup(patch.stopall)
        patch.object(status, "UPDATE_WATCHER", self.watcher).start()

    def act(self, action, now=10):
        return status.card_action(action, 0, self.runtime, self.state, now)

    def test_picker_checks_backup_and_only_updates_requested_hdmi(self):
        sites=status.sites
        cfg=dict(outputs=[dict(sites.LOCAL,primary="baiamonte"),dict(sites.LOCAL,primary="miami")],
                 secondary_display_enabled=True,zoom_percent=90,mom_single_sites=True)
        path=self.state/"kiosk.json"
        cfg=sites.normalize(cfg)
        sites.store(path,cfg)
        self.runtime["load_config"]=lambda:cfg
        self.runtime["tv_available"]=lambda url,key,timeout: url==sites.EDGE["adsb"]
        self.assertTrue(self.act("dashboards"))
        expr=self.call.call_args.args[2]["expression"]
        self.assertIn("Rahamin ADS-B TV",expr)
        self.assertNotIn("Airport TV",expr)
        self.assertTrue(self.act("pick_reboot",11))
        self.assertTrue(self.act("close",12))
        self.assertEqual(json.loads(path.read_text()),cfg)
        self.assertTrue(self.act("dashboards",13))
        self.assertTrue(self.act("left",14))
        self.assertTrue(self.act("arm",15))
        updated=json.loads(path.read_text())
        self.assertEqual(updated["pages"][0]["url"],sites.EDGE["adsb"])
        self.assertEqual(updated["outputs"][0]["primary"],"adsb")
        self.assertEqual(updated["outputs"][1],cfg["outputs"][1])
        self.assertEqual(updated["zoom_percent"],90)
        self.assertFalse((self.state/"action-request").exists())

    def test_picker_secondary_rechecks_at_commit(self):
        sites=status.sites
        cfg=sites.normalize(dict(outputs=[dict(sites.LOCAL,primary="miami"),dict(sites.LOCAL,primary="baiamonte")],
                                 secondary_display_enabled=True))
        path=self.state/"kiosk.json"
        sites.store(path,cfg)
        self.runtime["load_config"]=lambda:cfg
        self.tab["webSocketDebuggerUrl"]="ws://127.0.0.1:9223/devtools/page/x"
        def key(name):
            return status.card_action(name,1,self.runtime,self.state)
        self.runtime["tv_available"]=lambda url,key,timeout:key=="airport"
        self.assertTrue(key("dashboards"))
        self.assertTrue(key("confirm"))
        self.runtime["tv_available"]=lambda *args,**kwargs:False
        self.assertTrue(key("arm"))
        self.assertEqual(json.loads(path.read_text()),cfg)
        self.runtime["tv_available"]=lambda url,key,timeout:key=="airport"
        self.assertTrue(key("dashboards"))
        self.assertTrue(key("pick_update"))
        self.assertTrue(key("arm"))
        changed=json.loads(path.read_text())
        self.assertEqual(changed["pages"],cfg["pages"])
        self.assertEqual(changed["outputs"][1]["primary"],"airport")

    def test_hdmi_card_and_back_have_no_system_side_effect(self):
        self.assertTrue(self.act("hdmi"))
        self.assertIn("HDMI & Remote", self.call.call_args.args[2]["expression"])
        self.assertFalse(self.act("arm"))
        self.assertTrue(self.act("close"))
        self.assertFalse((self.state / "tv-remote-card-0.json").exists())
        self.assertFalse((self.state / "action-request").exists())

    def test_samsung_tester_is_non_destructive(self):
        self.assertTrue(self.act("hdmi"))
        self.assertTrue(self.act("left",11))
        (self.state/"remote-test-0.status").write_text("Green → status_menu")
        self.assertTrue(self.act("testkey",12))
        self.assertIn("status_menu",self.call.call_args.args[2]["expression"])
        self.assertFalse(self.act("arm",13))
        self.assertTrue(self.act("close",14))
        self.assertFalse((self.state/"action-request").exists())

    def test_right_from_blue_falls_back_to_pi_without_arming_update(self):
        self.assertTrue(self.act("hdmi"))
        self.assertTrue(self.act("confirm", 11))
        self.assertIn("Local Pi", self.call.call_args.args[2]["expression"])
        self.assertFalse(self.act("confirm", 12))
        self.assertFalse((self.state / "action-request").exists())

    def test_green_requires_separate_confirmation_for_fixed_system_actions(self):
        request = self.state / "action-request"
        self.assertFalse(self.act("confirm"))
        self.assertTrue(self.act("pi"))
        self.assertFalse(self.act("arm", 11))
        self.assertFalse(request.exists())
        self.assertTrue(self.act("menu", 12))
        self.assertIn("Update & Reboot", self.call.call_args.args[2]["expression"])
        self.assertTrue(self.act("confirm", 13))  # Right before OK just explains the menu.
        self.assertFalse(request.exists())
        self.assertTrue(self.act("arm", 14))
        self.assertIn("Press Right", self.call.call_args.args[2]["expression"])
        self.assertTrue(self.act("arm", 15))  # repeated OK does not run an update
        self.assertFalse(request.exists())
        self.assertTrue(self.act("confirm", 16))
        self.assertEqual(request.read_text(), "force-update\n")
        self.assertFalse(self.act("confirm", 17))
        request.unlink()
        self.assertTrue(self.act("menu", 18))
        self.assertTrue(self.act("pick_reboot", 19))
        self.assertTrue(self.act("arm", 20))
        self.assertIn("Confirm Reboot Pi", self.call.call_args.args[2]["expression"])
        self.assertTrue(self.act("confirm", 21))
        self.assertEqual(request.read_text(), "reboot\n")
        request.write_text("stop-display\n")
        self.assertTrue(self.act("menu", 22))
        self.assertTrue(self.act("arm", 23))
        self.assertTrue(self.act("confirm", 24))
        self.assertEqual(request.read_text(), "stop-display\n")

    def test_back_navigation_or_timeout_prevents_system_action(self):
        self.assertTrue(self.act("menu"))
        self.assertTrue(self.act("pick_reboot", 11))
        self.assertTrue(self.act("arm", 12))
        self.assertTrue(self.act("close", 13))
        self.assertFalse(self.act("confirm", 14))
        self.assertTrue(self.act("menu", 15))
        self.assertTrue(self.act("arm", 16))
        self.assertTrue(self.act("confirm", 34))  # displays expiry, does not enqueue
        self.assertFalse((self.state / "action-request").exists())
        self.tab["url"] = self.origin + "/admin"
        self.assertFalse(self.act("menu", 35))
        self.tab["url"] = self.origin + "/"
        self.tab["webSocketDebuggerUrl"] = "ws://192.168.0.10:9222/devtools/page/x"
        self.assertFalse(self.act("pi", 36))

    def test_only_known_remote_metadata_is_displayed(self):
        (self.state/"cec-button.status").write_text("select|2026-12-02 13:15:00Z\n")
        (self.state/"cec-adapter.status").write_text("/dev/cec0\n")
        (self.state/"hdmi-status.json").write_text(json.dumps({"ports":"HDMI-A-1: 1920x1080"}))
        data = status.values(self.state)
        self.assertIn("OK", data["remote_last_button"])
        self.assertEqual(data["remote_adapter"], "/dev/cec0")
        self.assertIn("1920x1080", data["picture_ports"])
        (self.state/"cec-button.status").write_text("unknown|invalid")
        self.assertNotIn("unknown", status.values(self.state)["remote_last_button"].lower())

    def test_blue_and_yellow_cec_commands_and_back_mapping(self):
        script = (ROOT/"scripts/rahamin-kiosk-remote").read_text().split('echo "Rahamin Kiosk Samsung remote listener starting"')[0]
        fixture = r'''
for key in 'F1 (blue) (71)' 'F4 (yellow) (74)' 'F4 YELLOW (0x74)' 'F2 (red) (72)' 'F3 green (73)' 'function (0x73)' 'function (0x74)' 'exit (d)' 'home (9)' 'power (40)'; do
  cec_action "key pressed: $key"
done
'''
        r = subprocess.run(["/bin/sh","-c",script+fixture],capture_output=True,text=True,check=True)
        self.assertEqual(r.stdout.splitlines(), ["status_hdmi","status_pi","status_pi","kiosk_home","status_menu","status_menu","status_pi","close_panel"])

    def test_red_opens_picker_without_issuing_tv_commands(self):
        script = (ROOT/"scripts/rahamin-kiosk-remote").read_text().split('echo "Rahamin Kiosk Samsung remote listener starting"')[0]
        fixture = r"""
systemctl(){ printf 'controller %s\n' "$*"; }
status_card(){ printf 'card %s\n' "$1"; }
has_status_card(){ return 1; }
KIOSK_VARIANT=rahamin
KIOSK_PANEL_CEC_DEVICE=/dev/cec1
cec_device=/dev/cec0
send_action kiosk_home
cec_device=/dev/cec1
send_action kiosk_home
"""
        r = subprocess.run(["/bin/sh","-c",script+fixture],capture_output=True,text=True,check=True)
        self.assertEqual(r.stdout.splitlines(), [
            "card dashboards", "card dashboards"
        ])
        self.assertIn('signal.SIGURG, request_page("home")', (ROOT/"scripts/browser-controller.py").read_text())


class PictureRecoveryTests(unittest.TestCase):
    def test_stalled_connected_output_retries_only_while_missing_mode(self):
        a="HDMI-A-1"
        modes={a:None}
        with tempfile.TemporaryDirectory() as d, patch.object(browser,"STATE_DIR",Path(d)), \
             patch.object(browser,"hdmi_links",return_value={a:True}), \
             patch.object(browser,"current_hdmi_modes",return_value=modes), \
             patch.object(browser,"apply_layout",return_value=False) as apply:
            feature=browser.HdmiPictureRecovery({a:9222},[{"name":a,"mode_args":["--mode","1920x1080"]}])
            for now in range(0,100,5):
                feature.tick(now)
            self.assertEqual(apply.call_count,4)
            self.assertEqual(apply.call_args_list[0].args[0][-2:],["--mode","1920x1080"])
            modes[a]="1920x1080 @ 60 Hz"
            feature.tick(160)
            self.assertEqual(apply.call_count,4)

    def test_current_mode_is_never_replaced_by_preferred_only(self):
        output = "HDMI-A-1 display\n  3840x2160 px, 60.000000 Hz (preferred)\n  1920x1080 px, 59.940000 Hz (current)\nHDMI-A-2 display\n  1920x1080 px, 60.000000 Hz (preferred)\n"
        with patch.object(browser.subprocess, "run", return_value=Mock(stdout=output, returncode=0)):
            self.assertEqual(browser.current_hdmi_modes(), {"HDMI-A-1":"1920x1080 @ 59.94 Hz", "HDMI-A-2":None})

    def test_primary_stays_untouched_when_secondary_reconnects(self):
        a, b = "HDMI-A-1", "HDMI-A-2"
        with tempfile.TemporaryDirectory() as d, patch.object(browser,"STATE_DIR",Path(d)), \
             patch.object(browser,"hdmi_links",side_effect=[{a:True,b:True}]*2+[ {a:True,b:False} ]*2+[{a:True,b:True}]*3), \
             patch.object(browser,"current_hdmi_modes",return_value={a:"1920x1080 @ 60 Hz",b:None}), \
             patch.object(browser.subprocess,"run",return_value=Mock(returncode=0)) as cmd, \
             patch.object(browser,"ensure_fullscreen") as full:
            feature=browser.HdmiPictureRecovery({a:9222,b:9223})
            for now in range(0,35,5):
                feature.tick(now)
            cmd.assert_called_once()
            self.assertEqual(cmd.call_args.args[0], ["wlr-randr","--output",b,"--on","--preferred"])
            full.assert_called_once_with(9223)
            self.assertIn(b, feature.last_recovery)

    def test_unassigned_or_flickering_second_output_is_not_enabled(self):
        a, b = "HDMI-A-1", "HDMI-A-2"
        with tempfile.TemporaryDirectory() as d, patch.object(browser,"STATE_DIR",Path(d)), \
             patch.object(browser,"hdmi_links",side_effect=[{a:True,b:True}]*2+[{a:False,b:False}]+[{a:True,b:False}]+[{a:True,b:True}]*3), \
             patch.object(browser,"current_hdmi_modes",return_value={a:"1920x1080",b:None}), \
             patch.object(browser.subprocess,"run") as cmd, patch.object(browser,"ensure_fullscreen") as full:
            feature=browser.HdmiPictureRecovery({a:9222})
            for now in range(0,35,5):
                feature.tick(now)
            cmd.assert_not_called()
            full.assert_not_called()
