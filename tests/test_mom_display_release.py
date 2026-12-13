"""Regression checks for the isolated Mom display profile."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mom_browser_controller", ROOT / "scripts/browser-controller.py")
controller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(controller)


class MomDisplayReleaseTests(unittest.TestCase):
    def test_connected_without_identification_is_not_disconnected(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(controller,"DRM_CONNECTORS",Path(tmp)):
            port = Path(tmp)/"card1-HDMI-A-2"
            port.mkdir()
            (port/"edid").write_bytes(b"")
            for state, label in [("disconnected","Disconnected"),("connected","Connected, no EDID")]:
                (port/"status").write_text(state)
                self.assertEqual(controller.link_label("HDMI-A-2",controller.hdmi_links()),label)

    def test_single_tv_switch_keeps_secondary_assignment_and_scale(self):
        cfg = dict(secondary_display_enabled=True,secondary_display_url="http://second/",
                   secondary_zoom_percent=90,zoom_percent=100,pages=[dict(url="http://first/")])
        on_second = controller.mom_single_config(cfg,"HDMI-A-2")
        self.assertEqual(on_second["pages"][0]["url"],"http://second/")
        self.assertEqual(on_second["zoom_percent"],90)
        self.assertIs(controller.mom_single_config(cfg,"HDMI-A-1"),cfg)
        self.assertEqual(cfg["pages"][0]["url"],"http://first/")
        recovery = controller.MomHotplugRecovery()
        with patch.object(controller,"mom_physical_hdmi",return_value={"HDMI-A-2"}), \
                patch.object(controller,"display_outputs",return_value=[self.a2]):
            self.assertFalse(recovery.ready(0,"HDMI-A-1"))
            self.assertTrue(recovery.ready(5,"HDMI-A-1"))
            self.assertFalse(recovery.ready(10,"HDMI-A-2"))

    def test_independent_resolutions_use_advertised_modes_and_actual_offset(self):
        modes = "".join(f"HDMI-A-{n}\n  3840x2160 px, 60.000000 Hz (preferred, current)\n"
                        "  1920x1080 px, 59.940000 Hz\n  1280x720 px, 60.000000 Hz\n" for n in (1,2))
        with patch.object(controller,"dual_hdmi_capable",return_value=True), \
             patch.object(controller,"mom_physical_hdmi",return_value=set(controller.MOM_OUTPUTS)), \
             patch.object(controller,"mom_xwayland_ready",return_value=True), \
             patch.object(controller.subprocess,"run",return_value=MagicMock(stdout=modes,returncode=0)) as run:
            cfg = {"secondary_display_enabled":True,"resolutions":("1080p","1080p")}
            _, outputs = controller.mom_display_plan(cfg)
            self.assertEqual([o["width"] for o in outputs],[1920,1920])
            args = run.call_args.args[0]
            self.assertEqual(args.count("1920x1080@59.940000Hz"),2)
            self.assertIn("1920,0",args)
            cfg["resolutions"] = ("720p","1440p")
            _, outputs = controller.mom_display_plan(cfg)
            self.assertEqual([o["width"] for o in outputs],[1280,3840])
            self.assertIn("--preferred",run.call_args.args[0])

    def test_502_returns_to_display_loop_to_pick_up_repaired_settings(self):
        process = MagicMock()
        process.poll.side_effect = [None, 1]
        with patch.object(controller,"KIOSK_VARIANT","mom"), patch.object(controller,"running",True), \
             patch.object(controller,"page_reachable",return_value=False), patch.object(controller.time,"sleep"):
            self.assertEqual(controller.wait_for_page("http://127.0.0.1:18101",process),"")
            self.assertEqual(process.poll.call_count,1)

    a1 = {"name": "HDMI-A-1", "width": 3840, "height": 2160}
    a2 = {"name": "HDMI-A-2", "width": 3840, "height": 2160}

    def test_identical_real_edid_on_two_inputs_counts_as_two_but_forced_edid_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            for index in (1, 2):
                path = p / f"card1-HDMI-A-{index}"
                path.mkdir()
                (path / "status").write_text("connected\n")
            edid = bytes.fromhex("00ffffffffffff00") + bytes(119)
            edid += bytes([-sum(edid) % 256])
            (p / "card1-HDMI-A-1/edid").write_bytes(b"")
            (p / "card1-HDMI-A-2/edid").write_bytes(edid)
            with patch.object(controller, "DRM_CONNECTORS", p):
                self.assertEqual(controller.mom_physical_hdmi(), {"HDMI-A-2"})
                (p / "card1-HDMI-A-1/edid").write_bytes(edid)
                self.assertEqual(controller.mom_physical_hdmi(), {"HDMI-A-1", "HDMI-A-2"})

    def test_forced_output_cannot_displace_the_only_real_panel(self):
        with (
            patch.object(controller, "dual_hdmi_capable", return_value=True),
            patch.object(controller, "mom_physical_hdmi", return_value={"HDMI-A-2"}),
            patch.object(controller, "display_outputs", return_value=[self.a1, self.a2]),
            patch.object(controller, "mom_xwayland_ready", return_value=True) as x11,
            patch.object(controller.subprocess, "run", return_value=MagicMock(returncode=0)) as command,
        ):
            self.assertEqual(controller.mom_display_plan({"secondary_display_enabled": True}), ("HDMI-A-2", []))
        x11.assert_not_called()
        self.assertEqual(command.call_args.args[0], [
            "wlr-randr", "--output", "HDMI-A-2", "--on", "--pos", "0,0", "--output", "HDMI-A-1", "--off",
        ])

    def test_both_real_panels_and_usable_x11_follow_exact_miami_layout(self):
        with (
            patch.object(controller, "dual_hdmi_capable", return_value=True),
            patch.object(controller, "mom_physical_hdmi", return_value={"HDMI-A-1", "HDMI-A-2"}),
            patch.object(controller, "display_outputs", return_value=[self.a2, self.a1]),
            patch.object(controller, "mom_xwayland_ready", return_value=True),
            patch.object(controller.subprocess, "run", return_value=MagicMock(returncode=0)) as command,
        ):
            self.assertEqual(controller.mom_display_plan({"secondary_display_enabled": True}), ("HDMI-A-1", [self.a1, self.a2]))
        self.assertEqual(command.call_args.args[0], [
            "wlr-randr", "--output", "HDMI-A-1", "--on", "--pos", "0,0",
            "--output", "HDMI-A-2", "--on", "--pos", "3840,0",
        ])

    def test_no_display_env_uses_fallback_without_probing_unknown_xserver(self):
        with patch.dict(controller.os.environ, {}, clear=True), patch.object(controller.subprocess, "run") as command:
            self.assertFalse(controller.mom_xwayland_ready())
        command.assert_not_called()

    def test_layout_rejection_falls_back_to_single_screen(self):
        with (
            patch.object(controller, "dual_hdmi_capable", return_value=True),
            patch.object(controller, "mom_physical_hdmi", return_value={"HDMI-A-1", "HDMI-A-2"}),
            patch.object(controller, "display_outputs", return_value=[self.a1, self.a2]),
            patch.object(controller, "mom_xwayland_ready", return_value=True),
            patch.object(controller.subprocess, "run", side_effect=[MagicMock(returncode=1), MagicMock(returncode=0)]) as command,
        ):
            self.assertEqual(controller.mom_display_plan({"secondary_display_enabled": True}), ("HDMI-A-1", []))
        self.assertEqual(command.call_count, 2)
        self.assertEqual(command.call_args.args[0][-3:], ["--output", "HDMI-A-2", "--off"])

    def test_secondary_failure_at_entry_point_loads_real_miami_page_in_native_wayland(self):
        conf = json.loads((ROOT / "config/kiosk-mom.json").read_text())
        secondary = MagicMock()
        secondary.poll.return_value = 1
        primary = MagicMock()
        primary.poll.return_value = None
        def show(*args, **kwargs):
            controller.running = False
            return "primary"
        with (
            patch.object(controller, "KIOSK_VARIANT", "mom"),
            patch.object(controller, "running", True),
            patch.object(controller, "load_config", return_value=conf),
            patch.object(controller, "configure_audio"),
            patch.object(controller, "mom_display_plan", side_effect=[("HDMI-A-1", [self.a1, self.a2]), ("HDMI-A-1", [])]) as plan,
            patch.object(controller, "mom_secondary_reachable", return_value=False),
            patch.object(controller, "launch_chromium", side_effect=[secondary, primary]) as launch,
            patch.object(controller, "wait_for_chromium", side_effect=[RuntimeError("secondary failed"), None]),
            patch.object(controller, "enforce_fullscreen"),
            patch.object(controller, "time") as mock_time,
            patch.object(controller, "show_page", side_effect=show) as show_page,
        ):
            mock_time.monotonic.return_value = 10
            controller.supervise()
        self.assertEqual([call.kwargs["dual"] for call in launch.call_args_list], [True, False])
        self.assertFalse(plan.call_args.kwargs["allow_dual"])
        self.assertEqual(show_page.call_args.args[0], conf["pages"][0]["url"])
        self.assertFalse(show_page.call_args.kwargs["preserve_app_window"])

    def test_late_real_second_input_reloads_through_supervisor(self):
        conf = json.loads((ROOT / "config/kiosk-mom.json").read_text())
        self.assertTrue(conf["secondary_display_enabled"])
        physical_a2 = self.a2["name"]
        physical_a1 = self.a1["name"]
        start_primary, secondary, dual_primary = [MagicMock() for _ in range(3)]
        for process in (start_primary, secondary, dual_primary):
            process.poll.return_value = None

        class Clock:
            now = 0
            def monotonic(self):
                return self.now
            def sleep(self, seconds):
                self.now += seconds
                if self.now > 35:
                    self.fail_test()
            def fail_test(self):
                raise AssertionError("Supervisor did not recover late HDMI input")

        clock = Clock()
        first_page_modes = []
        def show(*args, **kwargs):
            dual = kwargs["preserve_app_window"]
            first_page_modes.append(dual)
            if dual:
                controller.running = False
            return "primary"

        def physical():
            # A1 is forced-but-EDID-less until 6 seconds after the controller
            # has loaded the secondary dashboard on actual A2.
            return {physical_a2} if clock.now < 6 else {physical_a1, physical_a2}

        with (
            patch.object(controller, "KIOSK_VARIANT", "mom"),
            patch.object(controller, "running", True),
            patch.object(controller, "BOOT_MIN_SECONDS", 0),
            patch.object(controller.HdmiPictureRecovery, "tick"),
            patch.object(controller, "load_config", return_value=conf),
            patch.object(controller, "configure_audio"),
            patch.object(controller, "dual_hdmi_capable", return_value=True),
            patch.object(controller, "mom_physical_hdmi", side_effect=physical),
            patch.object(controller, "display_outputs", return_value=[self.a1, self.a2]),
            patch.object(controller, "mom_xwayland_ready", return_value=True),
            patch.object(controller.subprocess, "run", return_value=MagicMock(returncode=0)) as command,
            patch.object(controller, "mom_secondary_reachable", return_value=True),
            patch.object(controller, "launch_chromium", side_effect=[start_primary, secondary, dual_primary]) as launch,
            patch.object(controller, "wait_for_chromium"),
            patch.object(controller, "place_dual_windows", return_value=True),
            patch.object(controller, "enforce_fullscreen"),
            patch.object(controller, "time", clock),
            patch.object(controller, "page_reachable", return_value=True),
            patch.object(controller, "show_page", side_effect=show),
        ):
            controller.supervise()
        self.assertEqual(first_page_modes, [False, True])
        self.assertEqual([c.kwargs["output_name"] for c in launch.call_args_list], [physical_a2, physical_a2, physical_a1])
        self.assertEqual([c.kwargs["dual"] for c in launch.call_args_list], [False, True, True])
        self.assertTrue(start_primary.terminate.called)
        self.assertGreaterEqual(clock.now, 15)
        self.assertEqual(command.call_count, 2)
        self.assertTrue(all("--mode" not in c.args[0] and "--preferred" not in c.args[0] for c in command.call_args_list))

    def test_hotplug_preserves_stable_fallback_after_failed_retry(self):
        a1, a2 = [self.a1["name"], self.a2["name"]]
        physical = {a2}
        recovery = controller.MomHotplugRecovery()
        with (
            patch.object(controller, "mom_physical_hdmi", side_effect=lambda: physical.copy()) as read_edid,
            patch.object(controller, "display_outputs", return_value=[self.a1, self.a2]) as compositor,
            patch.object(controller, "mom_xwayland_ready", return_value=True) as x11,
        ):
            self.assertFalse(recovery.ready(0))
            self.assertFalse(recovery.ready(1))
            self.assertFalse(recovery.ready(5))
            self.assertEqual(read_edid.call_count, 2)
            compositor.assert_not_called()
            x11.assert_not_called()
            physical.add(a1)
            self.assertFalse(recovery.ready(10))
            self.assertTrue(recovery.ready(15))
            # Startup fails. Unchanged topology will never retry repeatedly,
            # even well after the cooldown. Neither will a short false EDID.
            for second in range(20, 120, 5):
                self.assertFalse(recovery.ready(second))
            physical.remove(a1)
            self.assertFalse(recovery.ready(120))
            physical.add(a1)
            self.assertFalse(recovery.ready(125))
            self.assertFalse(recovery.ready(130))
            self.assertEqual(x11.call_count, 1)
            # A genuine one-screen interval arms a single bounded retry.
            physical.remove(a1)
            self.assertFalse(recovery.ready(135))
            self.assertFalse(recovery.ready(140))
            physical.add(a1)
            self.assertFalse(recovery.ready(145))
            self.assertTrue(recovery.ready(150))
            physical.remove(a1)
            self.assertFalse(recovery.ready(155))
            self.assertFalse(recovery.ready(160))
            physical.add(a1)
            self.assertFalse(recovery.ready(165))
            self.assertFalse(recovery.ready(170))
            self.assertFalse(recovery.ready(205))
            self.assertTrue(recovery.ready(210))

    def test_hotplug_does_not_restart_until_compositor_and_xwayland_can_start(self):
        recovery = controller.MomHotplugRecovery()
        with (
            patch.object(controller, "mom_physical_hdmi", return_value=set(controller.MOM_OUTPUTS)),
            patch.object(controller, "display_outputs", side_effect=[[self.a2], [self.a1, self.a2], [self.a1, self.a2]]),
            patch.object(controller, "mom_xwayland_ready", side_effect=[False, True]) as x11,
        ):
            self.assertFalse(recovery.ready(0))
            self.assertFalse(recovery.ready(5))
            x11.assert_not_called()
            self.assertFalse(recovery.ready(10))
            self.assertTrue(recovery.ready(15))

    def test_403_and_cross_origin_access_login_are_not_reported_healthy(self):
        url = "http://127.0.0.1:18101/"
        with patch.object(controller, "urlopen", side_effect=HTTPError(url, 403, "Forbidden", None, None)):
            self.assertFalse(controller.mom_secondary_reachable(url))
        result = MagicMock()
        result.status = 200
        result.geturl.return_value = "https://example.cloudflareaccess.com/login"
        with patch.object(controller, "urlopen", return_value=MagicMock(__enter__=lambda _: result)) as request:
            self.assertFalse(controller.mom_secondary_reachable(url))
        self.assertEqual(request.call_args.args[0].get_method(), "GET")

    def test_root_provision_is_mom_only_and_uses_graphical_display_not_a_fabricated_value(self):
        install = (ROOT / "scripts/install-mom-xwayland.sh").read_text()
        startup = (ROOT / "session/labwc-autostart-mom").read_text()
        self.assertIn('mom:*"Raspberry Pi 4"*|mom:*"Raspberry Pi 5"*', install)
        self.assertIn('"$(id -u)" -ne 0', install)
        self.assertIn("xwayland", install)
        self.assertIn("import-environment DISPLAY", startup)
        self.assertNotIn("DISPLAY=:0", startup)
