import importlib.util
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "browser-controller.py"
spec = importlib.util.spec_from_file_location("browser_controller", MODULE_PATH)
controller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(controller)


class BrowserControllerTests(unittest.TestCase):
    def test_compositor_idle_cursor(self):
        root = ET.parse(MODULE_PATH.parents[1] / "session/labwc-rc.xml")
        self.assertEqual(root.findtext("mouse/hideCursor"), "yes")
        self.assertEqual(root.findtext("mouse/hideCursorDelay"), "3000")

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_cursor_idle_and_relaunch(self):
        subprocess.run(["node", "-e", """
const assert = require('node:assert/strict'), vm = require('node:vm');
const guard = """ + json.dumps(controller.CURSOR_GUARD) + """;
for (let launch=0; launch<2; launch++) {
    const events = {}, timers = new Map();
    let style, id = 0;
    const page = vm.createContext({
        document: {adoptedStyleSheets:[]},
        CSSStyleSheet:class {
            constructor(){style=this;this.disabled=false}
            replaceSync(text){this.textContent=text}
        },
        window:{addEventListener(name, fn){assert(!events[name]); events[name]=fn}},
        clearTimeout(id){timers.delete(id)},
        setTimeout(fn, ms){assert.equal(ms,3000); timers.set(++id,fn); return id}
    });
    vm.runInContext(guard, page);
    assert.match(style.textContent, /cursor: none/);
    assert.equal(style.disabled, false);
    events.pointermove();
    assert.equal(page.document.adoptedStyleSheets.pop(),style);
    assert.equal(vm.runInContext(guard + '42', page), 42);
    assert.equal(page.document.adoptedStyleSheets[0],style);
    assert.equal(style.disabled, true);
    events.pointerdown();
    events.wheel();
    assert.equal(timers.size,1);
    timers.get(id)();
    assert.equal(style.disabled, false);
}
"""], check=True, timeout=5)

    @patch.object(controller,"STEADY_DISPLAY_ID","TEST7500")
    def test_frame_aircraft_only_in_known_frame(self):
        url=controller.sites.LOCAL["miami"]
        items=[dict(type="page",url=url,webSocketDebuggerUrl="ws://main"),
               dict(type="iframe",url=controller.sites.LOCAL["adsb"],webSocketDebuggerUrl="ws://air"),
               dict(type="iframe",url=controller.sites.LOCAL["adsb"]+"-other",webSocketDebuggerUrl="ws://other")]
        with patch.object(controller,"devtools",return_value=items),patch.object(controller,"websocket_command") as ws:
            controller.show_kiosk_badge({},url,"TEST7500")
            self.assertEqual([c.args[0] for c in ws.call_args_list],["ws://air","ws://main"])
            ws.reset_mock()
            controller.show_kiosk_badge({},url,"OTHER")
            self.assertEqual([c.args[0] for c in ws.call_args_list],["ws://main"])

    @patch.object(controller,"STEADY_DISPLAY_ID","TEST7500")
    def test_frame_secondary_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(controller,"STATE_DIR",Path(tmp)), patch.object(
                controller,"kiosk_badge_id",return_value="TEST7500") as badge, patch.object(
                controller,"display_size",return_value=(3840,2160)) as size, patch.object(controller.subprocess,"Popen") as popen:
            for role,dual,expected in [("primary",True,False),("secondary",True,True),("secondary",False,False)]:
                controller.launch_chromium(role=role,dual=dual)
                self.assertEqual("--disable-gpu" in popen.call_args.args[0],expected)
                self.assertEqual("--disable-gpu-rasterization" in popen.call_args.args[0],role=="primary" and dual)
            size.return_value=(1920,1080)
            controller.launch_chromium(role="secondary",dual=True)
            self.assertNotIn("--disable-gpu",popen.call_args.args[0])
            badge.return_value="OTHER"
            size.return_value=(3840,2160)
            controller.launch_chromium(role="secondary",dual=True)
            self.assertNotIn("--disable-gpu",popen.call_args.args[0])

    def test_motion_on_both_outputs(self):
        for model,choice,reduced in [(4,"auto",False),(5,"auto",False),(3,"auto",True),
                                     (4,"reduced",True),(3,"full",False)]:
            with tempfile.TemporaryDirectory() as tmp, patch.object(controller,"STATE_DIR",Path(tmp)), patch.object(
                    controller,"hardware_model",return_value=f"Raspberry Pi {model} Model B"), patch.object(
                    controller,"display_size",return_value=(3840,2160)), patch.object(controller.subprocess,"Popen") as popen:
                for role in ("primary","secondary"):
                    controller.launch_chromium(role=role,dual=model!=3,motion=choice)
                    flags=popen.call_args.args[0]
                    self.assertEqual("--force-prefers-reduced-motion" in flags,reduced)
                    self.assertEqual("--force-prefers-no-reduced-motion" in flags,not reduced)

    def test_periodic_placement_only_corrects_drift(self):
        outputs = [dict(width=3840, height=2160)] * 2
        for x, expected in [(3840,False),(0,True)]:
            def run(args, **kwargs):
                if args[1]=="search":
                    return MagicMock(stdout=args[-1])
                pos = 0 if args[-1]=="11" else x
                return MagicMock(returncode=0, stdout=f"X={pos}\nY=0\nWIDTH=3840\nHEIGHT=2160\n")
            with patch.object(controller.subprocess, "run", side_effect=run) as calls:
                self.assertTrue(controller.place_dual_windows(outputs, MagicMock(pid=11),
                                MagicMock(pid=22), periodic=True))
                self.assertEqual(any(c.args[0][1]=="windowmove" for c in calls.call_args_list), expected)
                self.assertEqual(any(c.args[0][1]=="windowraise" for c in calls.call_args_list), expected)

    def test_missing_window_does_not_stall_periodic_checks(self):
        with patch.object(controller.subprocess,"run",return_value=MagicMock(stdout="")) as run:
            self.assertFalse(controller.place_dual_windows([{"width":1920}]*2,
                MagicMock(pid=11), MagicMock(pid=22), periodic=True))
            self.assertEqual(run.call_count,1)

    def test_boot_only_updates_local_splash(self):
        tab = {"type":"page", "url":"https://example.org/", "webSocketDebuggerUrl":"local"}
        with patch.object(controller,"devtools",return_value=[tab]), patch.object(
                controller,"websocket_command") as send, patch.object(
                controller,"kiosk_badge_ipv4",return_value="192.168.86.60"):
            controller.boot_status(9222,"Checking")
            send.assert_not_called()
            tab["url"] = controller.BOOT_URI + "?variant=auto"
            with patch.object(controller.socket, "gethostname", return_value="office-pi"):
                controller.boot_status(9222,"Checking")
            js = send.call_args.args[2]["expression"]
            self.assertIn('"hostname": "office-pi"',js)
            self.assertNotIn('"target":',js)
            self.assertIn("192.168.86.60",js)
            self.assertIn("location.href",js)
            self.assertNotIn("127.0.0.1",js)

    def test_tile_health(self):
        monitor = controller.TileHealth()
        def sample(now, i=0, stamp=1, pause=False):
            return monitor.observe("miami",[stamp,[1,2],i,pause,25],now)["state"]
        self.assertEqual(sample(1),"checking")
        self.assertEqual(sample(11,1),"moving")
        self.assertEqual(sample(21,0,2),"checking")
        self.assertEqual(sample(31,pause=True),"paused")
        for now in range(41,150,10):
            state = sample(now)
        self.assertEqual(state,"unchanged")
        self.assertEqual(sample(190),"checking")

    def test_combined_observes_enabled_tiles_pause_and_reload(self):
        rotation = controller.CombinedRotation()
        def step(i, stamp=1, paused=False):
            return rotation.complete([stamp,["0","2","5"],i,paused,25],0)
        self.assertFalse(step(0))
        self.assertFalse(step(2))
        self.assertFalse(step(0))
        self.assertFalse(step(1))
        self.assertFalse(step(2,paused=True))
        self.assertFalse(step(2))
        self.assertTrue(step(0))
        self.assertFalse(step(1))
        self.assertFalse(step(2,stamp=2))
        self.assertFalse(step(0,stamp=2))

    def test_combined_independent_output_wraps_and_fallback(self):
        first, second = controller.CombinedRotation(), controller.CombinedRotation()
        local = controller.sites.LOCAL
        def targets(path,port):
            return [dict(type="page",url=first.url,webSocketDebuggerUrl="ws://test")]
        with patch.object(controller,"preferred_route",side_effect=local.get), \
             patch.object(controller,"rotation_available",return_value=True) as ready, \
             patch.object(controller,"devtools",side_effect=targets), \
             patch.object(controller,"websocket_command") as ws:
            self.assertEqual(first.tick(9222,0),local["baiamonte"])
            self.assertEqual(second.tick(9223,0),local["baiamonte"])
            for t,i in enumerate([0,1,0,0,1,0,1,0],1):
                ready.return_value = t!=6
                ws.return_value={"result":{"value":[1,["a","b"],i,False,30]}}
                self.assertEqual(first.tick(9222,t),local["miami" if 3<=t<8 else "baiamonte"])
            self.assertEqual(second.url,local["baiamonte"])

    def test_combined_config_and_single_tile(self):
        sites = controller.sites
        cfg=sites.normalize({"outputs":[dict(sites.LOCAL,primary=sites.COMBINED)]*2})
        self.assertEqual(cfg["pages"][0]["name"],"Baiamonte/Miami")
        self.assertEqual(cfg["secondary_display_url"],sites.LOCAL["baiamonte"])
        self.assertEqual(sites.normalize(cfg),cfg)
        r=controller.CombinedRotation()
        self.assertEqual([r.complete([1,["only"],0,False,35],t) for t in (0,34,35)],[False,False,True])

    @patch.object(controller,"STEADY_DISPLAY_ID","TEST7500")
    def test_steady_rendering_is_board_specific(self):
        self.assertTrue(controller.dashboard_watch("TEST7500").startswith("window.__pitvSteady=true;"))
        for other in (None, "OTHER001", "Test room"):
            self.assertEqual(controller.dashboard_watch(other), controller.OUTAGE_WATCH)

    def test_badge_identifier_is_stable_and_distinguishes_boards(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = [Path(directory) / name for name in ("a", "b")]
            first.write_bytes(b"one\0")
            second.write_bytes(b"two\0")
            self.assertRegex(controller.kiosk_badge_id((first,)), r"^[A-F0-9]{8}$")
            self.assertEqual(controller.kiosk_badge_id((first,)), controller.kiosk_badge_id((first,)))
            self.assertNotEqual(controller.kiosk_badge_id((first,)), controller.kiosk_badge_id((second,)))

    def test_badge_does_not_enter_external_or_admin_pages(self):
        for url in ("https://example.org/", "http://192.168.86.60:8999/admin",
                    "http://192.168.0.10:8101/setup", "file:///tmp/x", "http://u:p@127.0.0.1/"):
            self.assertIsNone(controller.dashboard_origin(url))
        self.assertEqual(controller.dashboard_origin("http://192.168.0.10:8101/tv"),
                         "http://192.168.0.10:8101")

    def test_badge_updates_only_one_matching_dashboard_target(self):
        url = "http://192.168.0.10:8101/tv"
        targets = [{"type": "page", "url": url, "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/example"}]
        with patch.object(controller, "devtools", return_value=targets), patch.object(
            controller, "websocket_command", return_value={"result": {"value": "Office · 1234ABCD · 192.168.86.60"}}
        ) as command:
            self.assertTrue(controller.show_kiosk_badge({"title": "Office"}, url, "1234ABCD", local_ip="192.168.86.60"))
            self.assertIn("badge.style.right", command.call_args.args[2]["expression"])
            self.assertFalse(controller.show_kiosk_badge({"title": "Office"}, "http://192.168.86.60/", "1234ABCD"))
            self.assertEqual(command.call_count, 1)

    def test_remote_signals_select_previous_and_next_pages(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn("signal.SIGUSR1, request_page(1)", source)
        self.assertIn("signal.SIGUSR2, request_page(-1)", source)
        self.assertIn("Remote selected page", source)

    def test_chromium_launch_forces_fullscreen(self):
        fake = MagicMock()
        with tempfile.TemporaryDirectory() as directory, patch.object(controller, "STATE_DIR", Path(directory)), patch.object(controller, "display_size", return_value=(1920, 1080)), patch.object(controller.subprocess, "Popen", return_value=fake) as popen:
            self.assertIs(controller.launch_chromium(125), fake)
        command = popen.call_args.args[0]
        self.assertIn("--kiosk", command)
        self.assertIn("--start-fullscreen", command)
        self.assertIn("--start-maximized", command)
        self.assertIn("--window-position=0,0", command)
        self.assertIn("--window-size=1920,1080", command)
        self.assertIn("--force-device-scale-factor=1.25", command)
        self.assertIn("--autoplay-policy=no-user-gesture-required", command)
        self.assertIn("--disable-background-timer-throttling", command)
        self.assertIn("--disable-backgrounding-occluded-windows", command)
        self.assertIn("--disable-renderer-backgrounding", command)
        self.assertIn("--disk-cache-size=268435456", command)
        self.assertIn("--renderer-process-limit=3", command)
        self.assertNotIn("--incognito", command)
        self.assertIn("--app=file://", command[-1])
        self.assertTrue(command[-1].endswith("/session/boot.html?profile=multi&variant=auto"))
        self.assertNotIn("--mute-audio", command)

    def test_fullscreen_is_idempotently_enforced_through_chromium(self):
        with (
            patch.object(controller, "devtools", return_value=[{"id": "page-1", "type": "page"}]),
            patch.object(controller, "devtools_command", return_value={"windowId": 42, "bounds": {"windowState": "normal"}}) as command,
        ):
            self.assertTrue(controller.ensure_fullscreen())
        self.assertEqual(command.call_args_list[0].args[:2], ("Browser.getWindowForTarget", {"targetId": "page-1"}))
        self.assertEqual(command.call_args_list[1].args[:2], ("Browser.setWindowBounds", {"windowId": 42, "bounds": {"windowState": "fullscreen"}}))

    def test_already_fullscreen_window_is_not_toggled_off(self):
        with (
            patch.object(controller, "devtools", return_value=[{"id": "page-1", "type": "page"}]),
            patch.object(controller, "devtools_command", return_value={"windowId": 42, "bounds": {"windowState": "fullscreen"}}) as command,
        ):
            self.assertTrue(controller.ensure_fullscreen())
        self.assertEqual(command.call_count, 1)

    def test_fullscreen_acknowledgement_timeout_is_nonfatal(self):
        with patch.object(controller, "ensure_fullscreen", side_effect=[TimeoutError("slow"), True]) as ensure:
            controller.enforce_fullscreen((9222, 9223))
        self.assertEqual([call.args[0] for call in ensure.call_args_list], [9222, 9223])

    def test_chromium_can_disable_audio_without_extra_processes(self):
        fake = MagicMock()
        with tempfile.TemporaryDirectory() as directory, patch.object(controller, "STATE_DIR", Path(directory)), patch.object(controller, "display_size", return_value=(1920, 1080)), patch.object(controller.subprocess, "Popen", return_value=fake) as popen:
            controller.launch_chromium(100, False)
        self.assertIn("--mute-audio", popen.call_args.args[0])

    def test_pi_zero_uses_one_renderer_and_smaller_cache(self):
        fake = MagicMock()
        with tempfile.TemporaryDirectory() as directory, patch.object(controller, "STATE_DIR", Path(directory)), patch.object(controller, "display_size", return_value=(1920, 1080)), patch.object(controller.subprocess, "Popen", return_value=fake) as popen:
            controller.launch_chromium(100, True, "zero")
        command = popen.call_args.args[0]
        self.assertIn("--renderer-process-limit=1", command)
        self.assertIn("--disk-cache-size=134217728", command)
        self.assertIn("--enable-low-end-device-mode", command)
        self.assertIn("--process-per-site", command)
        self.assertIn("--js-flags=--max-old-space-size=192", command)
        self.assertIn("--app=file://", command[-1])
        self.assertTrue(command[-1].endswith("/session/boot.html?profile=zero&variant=auto"))

    def test_baiamonte_pi_three_uses_constrained_chromium(self):
        fake = MagicMock()
        with tempfile.TemporaryDirectory() as directory, patch.object(controller, "STATE_DIR", Path(directory)), patch.object(controller, "KIOSK_VARIANT", "baiamonte"), patch.object(controller, "hardware_model", return_value="Raspberry Pi 3 Model B Rev 1.2"), patch.object(controller, "display_size", return_value=(1920, 1080)), patch.object(controller.subprocess, "Popen", return_value=fake) as popen:
            controller.launch_chromium(100, True, hardware_profile="multi")
        command = popen.call_args.args[0]
        self.assertIn("--enable-low-end-device-mode", command)
        self.assertIn("--disable-smooth-scrolling", command)
        self.assertIn("--process-per-site", command)
        self.assertIn("--renderer-process-limit=2", command)
        self.assertIn("--disk-cache-size=134217728", command)
        self.assertIn("--js-flags=--max-old-space-size=256", command)

    def test_pi_zero_uses_armv6_compatible_fullscreen_cog(self):
        fake = MagicMock()
        with patch.object(controller.subprocess, "Popen", return_value=fake) as popen:
            self.assertIs(controller.launch_cog("https://cloud.example/tv"), fake)
        command = popen.call_args.args[0]
        environment = popen.call_args.kwargs["env"]
        self.assertEqual(command, [
            "cog",
            "--platform=wl",
            "--enable-page-cache=false",
            "--enable-offline-web-application-cache=true",
            "--enable-smooth-scrolling=false",
            "https://cloud.example/tv",
        ])
        self.assertEqual(environment["COG_PLATFORM_WL_VIEW_FULLSCREEN"], "1")

    def test_load_config_filters_disabled_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "kiosk.json"
            path.write_text(json.dumps({"rotation_seconds": 25, "pages": [
                {"name": "One", "url": "http://one.test", "enabled": True},
                {"name": "Two", "url": "http://two.test", "enabled": False},
                {"name": "Three", "url": "http://three.test", "enabled": True},
            ]}), encoding="utf-8")
            with patch.object(controller, "CONFIG_PATH", path):
                config = controller.load_config()
        self.assertEqual([page["name"] for page in config["pages"]], ["One", "Three"])
        self.assertEqual(config["zoom_percent"], 100)
        self.assertTrue(config["audio_enabled"])
        self.assertEqual(config["audio_volume"], 60)

    def test_pi_zero_loads_only_first_enabled_page(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "kiosk.json"
            path.write_text(json.dumps({"setup_complete": True, "pages": [
                {"name": "Baiamonte", "url": "https://cloud.example/tv", "enabled": True},
                {"name": "Heavy map", "url": "https://map.example/tv", "enabled": True},
            ]}), encoding="utf-8")
            with patch.object(controller, "CONFIG_PATH", path), patch.object(controller, "HARDWARE_PROFILE", "zero"):
                config = controller.load_config()
        self.assertEqual(config["pages"], [{"name": "Baiamonte", "url": "https://cloud.example/tv"}])

    def test_baiamonte_uses_private_hostname_only_while_vpn_is_connected(self):
        with tempfile.TemporaryDirectory() as directory:
            status = Path(directory) / "cloudconnexa.json"
            status.write_text('{"state":"VPN connected"}\n', encoding="utf-8")
            with patch.object(controller, "KIOSK_VARIANT", "baiamonte"), patch.object(controller, "CLOUDCONNEXA_STATUS", status):
                self.assertEqual(
                    controller.resolved_dashboard_url("http://192.168.0.10:8123"),
                    "http://ha.dashboard.baiamonte:8123",
                )
                self.assertEqual(
                    controller.resolved_dashboard_url("https://example.com"),
                    "https://example.com",
                )

            status.write_text('{"state":"Local LAN"}\n', encoding="utf-8")
            with patch.object(controller, "KIOSK_VARIANT", "baiamonte"), patch.object(controller, "CLOUDCONNEXA_STATUS", status):
                self.assertEqual(
                    controller.resolved_dashboard_url("http://192.168.0.10:8123"),
                    "http://192.168.0.10:8123",
                )

    def test_baiamonte_managed_edge_falls_back_on_outage_and_recovers(self):
        edge = "http://127.0.0.1:18101/tv?display=office#inside"
        direct = "http://192.168.0.10:8101/tv?display=office#inside"
        route = controller.BaiamonteLanRoute()
        with (
            patch.object(controller, "KIOSK_VARIANT", "baiamonte"),
            patch.object(controller, "baiamonte_lan_route", route),
            patch.object(controller, "baiamonte_lan_tv_reachable", side_effect=[True, False, True]) as probe,
            patch.object(controller.time, "monotonic", side_effect=[10, 11, 26, 27, 42]),
        ):
            self.assertEqual(
                [controller.resolved_dashboard_url(edge) for _ in range(5)],
                [direct, direct, edge, edge, direct],
            )
        self.assertEqual(probe.call_count, 3)

    def test_baiamonte_route_does_not_probe_for_mom_or_custom_urls(self):
        edge = "http://127.0.0.1:18101"
        with patch.object(controller.baiamonte_lan_route, "available") as probe:
            for variant in ("mom", "rahamin", "auto"):
                with patch.object(controller, "KIOSK_VARIANT", variant):
                    self.assertEqual(controller.resolved_dashboard_url(edge), edge)
            with patch.object(controller, "KIOSK_VARIANT", "baiamonte"):
                for url in (
                    "https://edge.example/tv",
                    "http://127.0.0.1:18101/custom",
                    "http://127.0.0.1:18101/tv;custom",
                    "http://127.0.0.1:18102/tv",
                    "http://user@127.0.0.1:18101/tv",
                ):
                    self.assertEqual(controller.resolved_dashboard_url(url), url)
        probe.assert_not_called()

    def test_baiamonte_probe_identifies_dashboard_without_tokens_or_redirects(self):
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.getheader.return_value = "text/html; charset=utf-8"
        response.read.return_value = b'<meta name="baiamonte-version" content="1.11.164"><meta name="application-name" content="Baiamonte Live">'
        with patch.object(controller, "HTTPConnection", return_value=connection) as connect:
            response.status = 200
            self.assertTrue(controller.baiamonte_lan_tv_reachable())
            connect.assert_called_once_with("192.168.0.10", 8101, timeout=2)
            connection.request.assert_called_once_with("GET", "/tv", headers={"Accept": "text/html"})
            response.read.assert_called_once_with(2048)
            connection.close.assert_called_once()
            response.status = 302
            self.assertFalse(controller.baiamonte_lan_tv_reachable())
            response.status = 200
            response.read.return_value = b"<html>Generic server or login page</html>"
            self.assertFalse(controller.baiamonte_lan_tv_reachable())
            connection.request.side_effect = TimeoutError
            self.assertFalse(controller.baiamonte_lan_tv_reachable())

    def test_display_size_uses_current_hdmi_mode(self):
        result = MagicMock(stdout="HDMI-A-1\n  3840x2160 px, 60.000000 Hz (current)\n")
        with patch.object(controller.subprocess, "run", return_value=result):
            self.assertEqual(controller.display_size(), (3840, 2160))

    def test_pi_four_dual_hdmi_uses_isolated_baiamonte_app(self):
        fake = MagicMock()
        with tempfile.TemporaryDirectory() as directory, patch.object(controller, "STATE_DIR", Path(directory)), patch.object(controller, "display_size", return_value=(1920, 1080)), patch.object(controller.subprocess, "Popen", return_value=fake) as popen:
            controller.launch_chromium(110, False, role="secondary", url="http://192.168.0.10:8123", output_name="HDMI-A-2", output_x=1920, dual=True)
        command = popen.call_args.args[0]
        self.assertIn("--class=BaiamonteSecondary", command)
        self.assertIn("--remote-debugging-port=9223", command)
        self.assertIn("--app=http://192.168.0.10:8123", command)
        self.assertIn("--ozone-platform=x11", command)
        self.assertIn("--window-position=1920,0", command)
        self.assertIn("--mute-audio", command)
        self.assertNotIn("--start-maximized", command)
        self.assertTrue(any("chromium-profile-secondary" in item for item in command))
        self.assertNotIn("--kiosk", command)

    def test_second_hdmi_is_limited_to_pi_four_and_five(self):
        with patch.dict(controller.os.environ, {"KIOSK_HARDWARE_MODEL": "Raspberry Pi 4 Model B Rev 1.5"}):
            self.assertTrue(controller.dual_hdmi_capable())
        with patch.dict(controller.os.environ, {"KIOSK_HARDWARE_MODEL": "Raspberry Pi 5 Model B Rev 1.0"}):
            self.assertTrue(controller.dual_hdmi_capable())
        with patch.dict(controller.os.environ, {"KIOSK_HARDWARE_MODEL": "Raspberry Pi 3 Model B Rev 1.2"}):
            self.assertFalse(controller.dual_hdmi_capable())

    def test_dual_output_parser_keeps_both_hdmi_connectors(self):
        result = MagicMock(stdout=(
            "HDMI-A-1\n  1920x1080 px, 60.000000 Hz (current, preferred)\n  Position: 0,0\n"
            "HDMI-A-2\n  3840x2160 px, 30.000000 Hz (current, preferred)\n  Position: 1920,0\n"
        ))
        with patch.object(controller.subprocess, "run", return_value=result):
            self.assertEqual(controller.display_outputs(), [
                {"name": "HDMI-A-1", "width": 1920, "height": 1080},
                {"name": "HDMI-A-2", "width": 3840, "height": 2160},
            ])

    def test_dual_window_placement_matches_browser_processes_and_covers_outputs(self):
        outputs = [
            {"name": "HDMI-A-1", "width": 1920, "height": 1080},
            {"name": "HDMI-A-2", "width": 3840, "height": 2160},
        ]
        primary = MagicMock(pid=1111)
        secondary = MagicMock(pid=2222)
        searches = [MagicMock(stdout="101\n"), MagicMock(stdout="202\n")]
        with patch.object(controller.subprocess, "run", side_effect=searches + [MagicMock(), MagicMock(), MagicMock()]) as run:
            self.assertTrue(controller.place_dual_windows(outputs, primary, secondary))
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn(["xdotool", "search", "--onlyvisible", "--pid", "1111"], commands)
        self.assertIn(["xdotool", "search", "--onlyvisible", "--pid", "2222"], commands)
        self.assertTrue(any(command[:4] == ["xdotool", "windowmove", "202", "1920"] for command in commands))
        self.assertFalse(any("--sync" in command for command in commands))
        self.assertFalse(any("windowstate" in command for command in commands))

    def test_dual_window_placement_timeout_is_nonfatal(self):
        outputs = [
            {"name": "HDMI-A-1", "width": 1920, "height": 1080},
            {"name": "HDMI-A-2", "width": 1920, "height": 1080},
        ]
        primary = MagicMock(pid=1111)
        secondary = MagicMock(pid=2222)
        searches = [MagicMock(stdout="101\n"), MagicMock(stdout="202\n")]
        timeout = controller.subprocess.TimeoutExpired(["xdotool"], 3)
        with patch.object(controller.subprocess, "run", side_effect=searches + [timeout]):
            self.assertFalse(controller.place_dual_windows(outputs, primary, secondary))

    def test_dual_geometry_is_reasserted_after_page_navigation(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn("next_geometry_check", source)
        self.assertIn("place_dual_windows(outputs, process, secondary_process)", source)
        self.assertIn("enforce_fullscreen((DEBUG_PORT, DEBUG_PORT + 1) if dual else (DEBUG_PORT,))", source)

    def test_devtools_accepts_plain_text_activation_response(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"Target activated"
        with patch.object(controller, "urlopen", return_value=response):
            self.assertEqual(controller.devtools("/json/activate/example"), "Target activated")

    def test_page_reachability_retries_network_failures_but_accepts_http_responses(self):
        response = MagicMock()
        response.__enter__.return_value = response
        with patch.object(controller, "urlopen", return_value=response):
            self.assertTrue(controller.page_reachable("http://example.test/tv"))
        with patch.object(controller, "urlopen", side_effect=controller.HTTPError("http://example.test/tv", 401, "Unauthorized", {}, None)):
            self.assertTrue(controller.page_reachable("http://example.test/tv"))
        with patch.object(controller, "urlopen", side_effect=controller.HTTPError("http://example.test/tv", 503, "Unavailable", {}, None)):
            self.assertFalse(controller.page_reachable("http://example.test/tv"))
        with patch.object(controller, "urlopen", side_effect=controller.URLError("offline")):
            self.assertFalse(controller.page_reachable("http://example.test/tv"))

    def test_visible_offline_banner_is_detected_through_devtools(self):
        target = {"id": "page-1", "type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/page-1"}
        with (
            patch.object(controller, "devtools", return_value=[target]),
            patch.object(controller, "websocket_command", return_value={"result": {"type": "boolean", "value": True}}) as command,
        ):
            self.assertTrue(controller.page_reports_offline("page-1"))
        self.assertEqual(command.call_args.args[1], "Runtime.evaluate")
        self.assertIn("getElementById('offline')", command.call_args.args[2]["expression"])

    def test_cloudflare_and_chromium_error_pages_are_detected_through_devtools(self):
        target = {"id": "page-1", "type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/page-1"}
        with (
            patch.object(controller, "devtools", return_value=[target]),
            patch.object(controller, "websocket_command", return_value={"result": {"type": "boolean", "value": True}}) as command,
        ):
            self.assertTrue(controller.page_reports_transient_error("page-1"))
        expression = command.call_args.args[2]["expression"]
        self.assertTrue(expression.startswith(controller.CURSOR_GUARD))
        self.assertIn("#cf-error-details", expression)
        self.assertIn("this site can’t be reached", expression)
        self.assertIn("err_connection_", expression)

    def test_dual_display_controller_recovers_transient_cloudflare_errors(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn("Transient Cloudflare/network error on primary display; reloaded automatically", source)
        self.assertIn("Transient Cloudflare/network error on secondary display; reloaded automatically", source)
        self.assertIn("TRANSIENT_ERROR_RESTART_COUNT", source)

    def test_controller_keeps_boot_screen_and_retries_single_page_sites(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn("wait_for_page(raw_config[\"pages\"][0][\"url\"], process)", source)
        self.assertIn("Kiosk page connection restored; reloaded automatically", source)
        self.assertIn("Kiosk page reported a stale connection; reloaded automatically", source)
        self.assertIn("Baiamonte second display connection restored; reloaded automatically", source)

    def test_chromium_startup_allows_slow_dual_4k_profiles(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn("range(240)", source)
        self.assertIn("wait_for_chromium(secondary_process, DEBUG_PORT + 1)", source)

    def test_replace_tab_keeps_only_one_full_page_loaded(self):
        targets = [
            {"id": "new", "type": "page"},
            {"id": "blank", "type": "page"},
            {"id": "worker", "type": "service_worker"},
        ]
        with (
            patch.object(controller, "open_tab", return_value={"id": "new"}) as opened,
            patch.object(controller, "activate") as activated,
            patch.object(controller, "close") as closed,
            patch.object(controller, "devtools", return_value=targets),
        ):
            result = controller.replace_tab("http://example.test/tv", "old")

        self.assertEqual(result, "new")
        opened.assert_called_once_with("http://example.test/tv", port=controller.DEBUG_PORT)
        activated.assert_called_once_with("new", port=controller.DEBUG_PORT)
        self.assertEqual([call.args[0] for call in closed.call_args_list], ["old", "blank"])
        self.assertTrue(all(call.kwargs == {"port": controller.DEBUG_PORT} for call in closed.call_args_list))

    def test_dual_display_navigation_preserves_borderless_app_window(self):
        target = {"id": "app-window", "type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/app-window"}
        with (
            patch.object(controller, "devtools", return_value=[target]),
            patch.object(controller, "websocket_command") as command,
            patch.object(controller, "activate") as activate,
        ):
            result = controller.navigate_app_window("http://example.test/tv")
        self.assertEqual(result, "app-window")
        command.assert_called_once_with(target["webSocketDebuggerUrl"], "Page.navigate", {"url": "http://example.test/tv"}, timeout=12)
        activate.assert_called_once_with("app-window", port=controller.DEBUG_PORT)

    def test_slow_dual_navigation_acknowledgement_does_not_restart_browser(self):
        target = {"id": "app-window", "type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/app-window"}
        with (
            patch.object(controller, "devtools", return_value=[target]),
            patch.object(controller, "websocket_command", side_effect=TimeoutError("slow")),
            patch.object(controller, "activate", side_effect=TimeoutError("slow")),
        ):
            self.assertEqual(controller.navigate_app_window("http://example.test/tv"), "app-window")

    def test_show_page_uses_app_navigation_only_when_requested(self):
        with patch.object(controller, "navigate_app_window", return_value="app") as navigate, patch.object(controller, "replace_tab", return_value="tab") as replace:
            self.assertEqual(controller.show_page("http://example.test", preserve_app_window=True), "app")
            self.assertEqual(controller.show_page("http://example.test", preserve_app_window=False), "tab")
        navigate.assert_called_once()
        replace.assert_called_once()


if __name__ == "__main__":
    unittest.main()
