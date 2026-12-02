"""Verify that Samsung panel actions stay within the local Mom dashboard."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mom_dashboard_panel", ROOT / "scripts/mom-dashboard-panel.py")
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class MomPanelRemoteTests(unittest.TestCase):
    def test_mom_image_provisions_only_the_remote_variant_without_relaxing_env_security(self):
        provisioning = (ROOT / "scripts/apply-system-config.sh").read_text()
        unit = (ROOT / "systemd/tv-kiosk-remote-mom.conf").read_text()
        self.assertEqual(unit, "[Service]\nEnvironment=KIOSK_VARIANT=mom\n")
        begin = provisioning.index('REMOTE_UNIT="/home/$KIOSK_USER/.config/systemd/user/tv-kiosk-remote.service"')
        end = provisioning.index('AUDIO_UNIT=', begin)
        scope = provisioning[begin:end]
        self.assertIn('mom:*"Raspberry Pi 4"*|mom:*"Raspberry Pi 5"*', scope)
        self.assertIn('"$REMOTE_DROPIN/50-mom-panel.conf"', scope)
        self.assertNotIn('chmod', scope)

    @staticmethod
    def target(port, url=panel.MOM_PANEL_ORIGIN + "/", id="testBaiamonte"):
        return {"type": "page", "url": url, "id": id, "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/{id}"}

    def test_libcec_mapped_input_dispatch_routes_panel_controls_for_mom(self):
        launcher = (ROOT / "scripts" / "rahamin-kiosk-remote").read_text()
        funcs = launcher.split('echo "Rahamin Kiosk Samsung remote listener starting"', 1)[0]
        shell = funcs + """
timeout() { printf 'panel-action %s\\n' "$4"; }
wtype() { printf 'existing-keys %s\\n' "$*"; }
for fixture in   'key pressed: exit (d) current(0) duration(0)'   'key pressed: return (d)'   'key pressed: back (d)'   'key pressed: root menu (9)'   'key pressed: display information (35)'   'key pressed: backward (4c)'   'key pressed: up (1)'   'key released: exit (d) D:100ms'   'key pressed: backward special (00)'; do
    action="$(cec_action "$fixture")"
    [ -n "$action" ] && send_action "$action"
done
"""
        result = subprocess.run(["/bin/sh", "-c", "KIOSK_VARIANT=mom\n" + shell], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [
            "panel-action close", "panel-action close", "panel-action close",
            "panel-action toggle",
            "existing-keys -M ctrl -P minus -p minus -m ctrl",
            "panel-action previous_control",
            "existing-keys -M ctrl -P minus -p minus -m ctrl",
        ])

    def test_baiamonte_preserves_tv_menu_and_routes_back_and_select(self):
        launcher = (ROOT / "scripts" / "rahamin-kiosk-remote").read_text()
        funcs = launcher.split('echo "Rahamin Kiosk Samsung remote listener starting"', 1)[0]
        shell = funcs + """
timeout() { printf 'panel-action %s\\n' "$4"; }
wtype() { printf 'key %s\\n' "$*"; }
for fixture in \
  'key pressed: root menu (9)' \
  'key pressed: exit (d)' \
  'key pressed: up (1)' \
  'key pressed: down (2)' \
  'key pressed: left (3)' \
  'key pressed: right (4)' \
  'key pressed: select (0)'; do
    action="$(cec_action "$fixture")"
    [ -n "$action" ] && send_action "$action"
done
"""
        result = subprocess.run(["/bin/sh", "-c", "KIOSK_VARIANT=baiamonte\n" + shell], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [
            "panel-action close", "panel-action previous_control",
            "panel-action next_control", "panel-action decrease", "panel-action increase",
            "panel-action select_or_open",
        ])

    def test_rahamin_and_auto_dispatch_panel_actions_but_keep_unhandled_keys(self):
        launcher = (ROOT / "scripts" / "rahamin-kiosk-remote").read_text()
        funcs = launcher.split('echo "Rahamin Kiosk Samsung remote listener starting"', 1)[0]
        shell = funcs + """
timeout() { if [ "${OPEN_PANEL:-0}" = 1 ]; then printf 'panel %s\\n' "$4"; else return 1; fi; }
wtype() { printf 'key %s\\n' "$*"; }
systemctl() { printf 'fallback %s\\n' "$*"; }
KIOSK_PANEL_CEC_DEVICE=/dev/cec1
cec_device=/dev/cec1
OPEN_PANEL=1
for fixture in 'key pressed: root menu (9)' 'key pressed: right (4)' 'key pressed: exit (d)'; do
    action="$(cec_action "$fixture")"
    [ -n "$action" ] && send_action "$action"
done
OPEN_PANEL=0
send_action next_page
send_action select
send_action up
OPEN_PANEL=1
cec_device=/dev/cec0
send_action toggle_panel
send_action next_page
cec_device=/dev/cec1
KIOSK_PANEL_CEC_DEVICE=
send_action toggle_panel
send_action next_page
"""
        for variant in ("rahamin", "auto"):
            with self.subTest(variant=variant):
                result = subprocess.run(
                    ["/bin/sh", "-c", f"KIOSK_VARIANT={variant}\n" + shell],
                    capture_output=True, text=True, check=True,
                )
                self.assertEqual(result.stdout.splitlines(), [
                    "panel increase", "panel close",
                    "fallback --user kill --kill-whom=main --signal=SIGUSR1 tv-kiosk-browser.service",
                    "fallback --user kill --kill-whom=main --signal=SIGUSR1 tv-kiosk-browser.service",
                ])

    @unittest.skipUnless(shutil.which("node"), "node is required for DOM behavior test")
    def test_back_and_x_close_without_reopening_from_queued_center_or_info(self):
        port = panel.DEBUG_PORT
        with (
            patch.object(panel, "KIOSK_VARIANT", "mom"),
            patch.object(panel, "devtools", side_effect=lambda *a, **kw: [self.target(port)] if kw["port"] == port else []),
            patch.object(panel, "websocket_command", return_value={"result": {"value": True}}) as command,
        ):
            expressions = {}
            for key in ("close", "toggle", "select_or_open"):
                self.assertTrue(panel.mom_panel_action(key))
                expressions[key] = command.call_args.args[2]["expression"]

        script = "const actions=" + json.dumps(expressions) + ";"
        script += """
const assert = require('node:assert/strict');
const location = {origin:'http://127.0.0.1:18101', pathname:'/'};
let now = 2000;
Date.now = () => now;
const panel = {
    hidden:false,
    dataset:{},
    querySelectorAll:() => [close]
};
const close = {id:'controlClose', tagName:'BUTTON', getClientRects:() => [1],
    click:() => {panel.hidden=true;}};
const controls = {tvControlPanel:panel, controlClose:close,
    controlToggle:{click:() => {panel.hidden=!panel.hidden;}}};
const document = {title:'Tenuta Baiamonte Live', visibilityState:'visible',
    activeElement:close, getElementById:id => controls[id]};
const act = (name) => eval(actions[name]);
assert.equal(act('close'),true);
assert.equal(act('close'),false);
now += 450;
assert.equal(act('toggle'),true);
assert.equal(act('select_or_open'),true);
assert.equal(panel.hidden,true);
now += 700;
assert.equal(act('select_or_open'),true);
assert.equal(panel.hidden,false);
now += 1600;
assert.equal(act('select_or_open'),true); // center on focused X
assert.equal(panel.hidden,true);
now += 500;
assert.equal(act('select_or_open'),true);
assert.equal(act('toggle'),true);
assert.equal(panel.hidden,true);
"""
        subprocess.run(["node", "-"], input=script, text=True, check=True)

    def test_rahamin_requires_the_enabled_exact_private_secondary(self):
        approved = panel.BAIAMONTE_TV_ORIGIN
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "kiosk.json"
            for enabled, url, allow in (
                (True, approved, True),
                (True, approved + "/tv", True),
                (False, approved, False),
                ("true", approved, False),
                (True, approved + "/private", False),
                (True, approved + "/?page=private", False),
                (True, "https://tenutabaiamonte.example/tv", False),
                (True, "http://192.168.0.10:8123", False),
            ):
                with self.subTest(enabled=enabled, url=url):
                    path.write_text(json.dumps({"secondary_display_enabled": enabled, "secondary_display_url": url}))
                    port = panel.DEBUG_PORT + 1
                    with (
                        patch.object(panel, "KIOSK_VARIANT", "rahamin"),
                        patch.object(panel, "CONFIG_PATH", path),
                        patch.object(panel, "devtools", return_value=[self.target(port, url, id="BaiamonteSecond")]) as pages,
                        patch.object(panel, "websocket_command", return_value={"result": {"value": True}}) as command,
                    ):
                        self.assertEqual(panel.mom_panel_action("toggle"), allow)
                    if allow:
                        pages.assert_called_once_with("/json/list", timeout=0.5, port=port)
                        command.assert_called_once()
                        self.assertEqual(command.call_args.args[0], f"ws://127.0.0.1:{port}/devtools/page/BaiamonteSecond")
                    else:
                        pages.assert_not_called()
                        command.assert_not_called()

    def test_rahamin_never_reaches_primary_or_unapproved_second_tab(self):
        approved = panel.BAIAMONTE_TV_ORIGIN
        for candidate in (
            self.target(panel.DEBUG_PORT, approved),
            self.target(panel.DEBUG_PORT + 1, "http://192.168.86.196/tv"),
            self.target(panel.DEBUG_PORT + 1, approved + "/admin"),
        ):
            with (
                patch.object(panel, "KIOSK_VARIANT", "auto"),
                patch.object(panel, "rahamin_secondary_panel_url", return_value=approved),
                patch.object(panel, "devtools", return_value=[candidate]),
                patch.object(panel, "websocket_command") as command,
            ):
                self.assertFalse(panel.mom_panel_action("toggle"))
            command.assert_not_called()

    def test_only_matching_target_local_socket_is_used_in_either_layout(self):
        for designated in (panel.DEBUG_PORT, panel.DEBUG_PORT + 1):
            with self.subTest(designated=designated):
                def targets(_path, *, timeout, port):
                    decoy = self.target(port, url="http://127.0.0.1:18998/tv", id="Miami")
                    return [decoy, self.target(port)] if port == designated else [decoy]
                with (
                    patch.object(panel, "KIOSK_VARIANT", "mom"),
                    patch.object(panel, "devtools", side_effect=targets),
                    patch.object(panel, "websocket_command", return_value={"result": {"value": True}}) as command,
                ):
                    self.assertTrue(panel.mom_panel_action("close"))
                args, _ = command.call_args
                self.assertEqual(args[0], self.target(designated)["webSocketDebuggerUrl"])
                self.assertEqual(args[1], "Runtime.evaluate")
                self.assertIn("controlClose", args[2]["expression"])
                self.assertIn("panel.hidden", args[2]["expression"])

    def test_baiamonte_uses_only_the_enabled_configured_page(self):
        port = panel.DEBUG_PORT
        configured = "http://192.168.0.10:8101"
        with (
            patch.object(panel, "KIOSK_VARIANT", "baiamonte"),
            patch.object(panel, "baiamonte_panel_url", return_value=configured),
            patch.object(panel, "devtools", return_value=[self.target(port, configured + "/")]),
            patch.object(panel, "websocket_command", return_value={"result": {"value": True}}) as command,
        ):
            self.assertTrue(panel.mom_panel_action("next_control"))
        args, _ = command.call_args
        self.assertIn("next_control", args[2]["expression"])
        self.assertIn("querySelectorAll('select,input,button')", args[2]["expression"])

    def test_baiamonte_managed_edge_and_lan_panel_targets_stay_bounded(self):
        port = panel.DEBUG_PORT
        edge = "http://127.0.0.1:18101/tv"
        lan = "http://192.168.0.10:8101/tv"
        for urls, expected in (
            ([edge], True),
            ([lan], True),
            ([edge, lan], False),
            (["http://192.168.0.10:8101/other"], False),
            (["http://192.168.0.99:8101/tv"], False),
        ):
            with self.subTest(urls=urls):
                tabs = [self.target(port, url, f"page{i}") for i, url in enumerate(urls)]
                with (
                    patch.object(panel, "KIOSK_VARIANT", "baiamonte"),
                    patch.object(panel, "baiamonte_panel_url", return_value=edge),
                    patch.object(panel, "devtools", return_value=tabs),
                    patch.object(panel, "websocket_command", return_value={"result": {"value": True}}) as command,
                ):
                    self.assertEqual(panel.mom_panel_action("toggle"), expected)
                if expected:
                    origin = urls[0].rsplit("/", 1)[0]
                    self.assertIn(f'location.origin !== "{origin}"', command.call_args.args[2]["expression"])
                    self.assertIn('location.pathname.replace', command.call_args.args[2]["expression"])
                else:
                    command.assert_not_called()

    def test_no_action_in_other_profiles_or_with_ambiguous_or_untrusted_targets(self):
        port = panel.DEBUG_PORT
        bad = self.target(port)
        bad["webSocketDebuggerUrl"] = bad["webSocketDebuggerUrl"].replace("127.0.0.1", "203.0.113.8")
        wrong_port = self.target(port + 9)
        malformed = self.target(port)
        malformed["webSocketDebuggerUrl"] = malformed["webSocketDebuggerUrl"].replace(str(port), "abc")
        for variant, action, targets in (
            ("unrelated", "toggle", [[self.target(port)], []]),
            ("mom", "bad-action", [[self.target(port)], []]),
            ("mom", "toggle", [[bad, wrong_port, malformed], []]),
            ("mom", "toggle", [[self.target(port)], [self.target(port + 1)]]),
            ("mom", "toggle", [[self.target(port, "https://tenutabaiamonte.example/")], []]),
        ):
            with self.subTest(variant=variant, action=action, targets=targets):
                with (
                    patch.object(panel, "KIOSK_VARIANT", variant),
                    patch.object(panel, "devtools", side_effect=targets),
                    patch.object(panel, "websocket_command") as command,
                ):
                    self.assertFalse(panel.mom_panel_action(action))
                command.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node is optional for direct DOM-script evaluation")
    def test_evaluates_fixed_existing_actions_and_blocks_stale_document(self):
        for action, origin, title, visible, initially_hidden, allowed in (
            ("toggle", panel.MOM_PANEL_ORIGIN, "Tenuta Baiamonte Live", True, True, True),
            ("toggle", panel.MOM_PANEL_ORIGIN, "Tenuta Baiamonte Live", True, False, True),
            ("close", panel.MOM_PANEL_ORIGIN, "Tenuta Baiamonte Live", True, False, True),
            ("close", panel.MOM_PANEL_ORIGIN, "Tenuta Baiamonte Live", True, True, False),
            ("toggle", "http://127.0.0.1:18998", "Tenuta Baiamonte Live", True, False, False),
            ("toggle", panel.MOM_PANEL_ORIGIN, "Cloudflare Access", True, False, False),
            ("toggle", panel.MOM_PANEL_ORIGIN, "Tenuta Baiamonte Live", False, True, False),
        ):
            with self.subTest(action=action, origin=origin, title=title, visible=visible, initially_hidden=initially_hidden):
                port = panel.DEBUG_PORT
                def command(_url, _method, params, *, timeout):
                    expected_button = "controlToggle" if action == "toggle" and initially_hidden else "controlClose"
                    state = {
                        "location": {"origin": origin, "pathname": "/"},
                        "title": title, "visibility": "visible" if visible else "hidden",
                        "hidden": initially_hidden, "button": expected_button,
                    }
                    js = """
const vm = require('node:vm');
const cfg = STATE;
const localPanel = {hidden: cfg.hidden, dataset: {}};
let clicks = 0;
const document = {title: cfg.title, visibilityState: cfg.visibility,
  getElementById(id) {
    if (id === 'tvControlPanel') return localPanel;
    if (id === cfg.button) return {click() { clicks++; }};
    return null;
  }};
const result = vm.runInNewContext(EXPRESSION, {location: cfg.location, document});
console.log(JSON.stringify({result, clicks}));
""".replace("STATE", json.dumps(state)).replace("EXPRESSION", json.dumps(params["expression"]))
                    res = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True)
                    answer = json.loads(res.stdout)
                    self.assertEqual(answer["clicks"], int(allowed))
                    return {"result": {"value": answer["result"]}}
                with (
                    patch.object(panel, "KIOSK_VARIANT", "mom"),
                    patch.object(panel, "devtools", side_effect=[[self.target(port)], []]),
                    patch.object(panel, "websocket_command", side_effect=command),
                ):
                    self.assertEqual(panel.mom_panel_action(action), allowed)
