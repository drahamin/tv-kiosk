import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RemoteControlTests(unittest.TestCase):
    def test_cec_watchdog_addresses(self):
        functions=(ROOT/"scripts/rahamin-kiosk-remote").read_text().split('echo "Rahamin Kiosk Samsung remote listener starting"')[0]
        output=subprocess.check_output(["sh","-c",functions+"""
timeout() { printf 'Physical Address : %s\nLogical Address Mask : %s\n' "$addr" "$mask"; }
addr=1.0.0.0
for mask in 0x0000 0x8000 0x0010; do cec_health test; done
addr=f.f.f.f
cec_health test
timeout() { return 1; }
cec_health test
"""],text=True)
        self.assertEqual(output.splitlines(),["unregistered","unregistered","ready","offline","unknown"])

    def test_numeric_cec_aliases_and_reserved_tv_buttons(self):
        functions=(ROOT/"scripts/rahamin-kiosk-remote").read_text().split('echo "Rahamin Kiosk Samsung remote listener starting"')[0]
        result=subprocess.run(["sh","-c",functions+"""
for key in 00 01 02 03 04 0d 2b 30 31 35 61 71 72 73 74 09 34 40 41 42; do
  cec_action "key pressed: unknown (0x$key)"
done
"""],text=True,capture_output=True,check=True)
        self.assertEqual(result.stdout.splitlines(),"select up down previous_page next_page close_panel select zoom_in zoom_out toggle_panel play_pause status_hdmi kiosk_home status_menu status_pi".split())

    def test_duplicate_frames_held_keys_and_second_tap(self):
        functions=(ROOT/"scripts/rahamin-kiosk-remote").read_text().split('echo "Rahamin Kiosk Samsung remote listener starting"')[0]
        script=functions+"""
repeat_ms=350
for physical in next_page up select Red play_pause; do
  for now_ms in 10000 10004 10420 10900; do
    accept_press && echo "$physical"
  done
  held_action=
  now_ms=11500
  accept_press && echo "$physical"
done
"""
        result=subprocess.run(["sh","-c",script],text=True,capture_output=True,check=True)
        self.assertEqual(result.stdout.splitlines(),[k for k in ("next_page","up","select","Red","play_pause") for _ in range(2)])

    def test_learning_requires_two_samples_and_manual_wins(self):
        functions=(ROOT/"scripts/rahamin-kiosk-remote").read_text().split('echo "Rahamin Kiosk Samsung remote listener starting"')[0]
        with tempfile.TemporaryDirectory() as directory:
            for manual,expected in [(False,"kiosk_home"),(True,"play_pause")]:
                if manual:
                    (Path(directory)/"remote-profile").write_text("classic\n")
                result=subprocess.run(["sh","-c",functions+"""
learn_remote 'key pressed: play/pause (44)'
echo "$detected"
learn_remote 'key pressed: play/pause (44)'
action=play_pause
remote_settings
echo "$detected $action"
"""],env={"KIOSK_STATE_DIR":directory},text=True,capture_output=True,check=True)
                self.assertEqual(result.stdout.splitlines(),["auto","smart "+expected])

    def test_addressed_adapter_outranks_earlier_bus_scan(self):
        source = (ROOT / "scripts" / "rahamin-kiosk-remote").read_text(encoding="utf-8")
        functions = source.split('echo "Rahamin Kiosk Samsung remote listener starting"', 1)[0]
        helpers = """
timeout() { shift; "$@"; }
cec_ctl() {
  printf 'address %s\\n' "$2" >> "$TRACE"
  if [ "$2" = "$ADDRESSED" ]; then
    printf 'Physical Address: 2.0.0.0\\n'
  else
    printf 'Physical Address: f.f.f.f\\n'
  fi
}
cec_client() {
  for value in "$@"; do device=$value; done
  printf 'scan %s\\n' "$device" >> "$TRACE"
  if [ "$device" = "$BUS_TV" ]; then printf 'device #0: TV\\n'; fi
}
find_cec_device
"""
        cases = (
            ("/dev/null /dev/zero", "/dev/zero", "/dev/null", "/dev/zero",
             ["address /dev/null", "address /dev/zero"]),
            ("/dev/null /dev/zero", "", "/dev/null", "/dev/null",
             ["address /dev/null", "address /dev/zero", "scan /dev/null"]),
            ("/dev/null /dev/zero", "", "/dev/zero", "/dev/zero",
             ["address /dev/null", "address /dev/zero", "scan /dev/null", "scan /dev/zero"]),
            ("/dev/null /dev/zero", "", "", "",
             ["address /dev/null", "address /dev/zero", "scan /dev/null", "scan /dev/zero"]),
            ("/dev/null", "", "", "/dev/null", ["address /dev/null", "scan /dev/null"]),
        )
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace"
            for devices, addressed, bus_tv, selected, order in cases:
                with self.subTest(devices=devices, addressed=addressed, bus_tv=bus_tv):
                    trace.write_text("")
                    fixture = functions.replace("/dev/cec*", devices).replace("cec-ctl", "cec_ctl").replace("cec-client", "cec_client")
                    result = subprocess.run(
                        ["/bin/sh", "-c", fixture + helpers],
                        env={"TRACE": str(trace), "ADDRESSED": addressed, "BUS_TV": bus_tv},
                        capture_output=True, text=True, check=True,
                    )
                    self.assertEqual(result.stdout.strip(), selected)
                    self.assertEqual(trace.read_text().splitlines(), order)

    def test_samsung_remote_controls_navigation_and_zoom(self):
        script = (ROOT / "scripts" / "rahamin-kiosk-remote").read_text(encoding="utf-8")
        for command in ("key pressed: up", "key pressed: select", "key pressed: channel up", "key pressed: channel down", "key pressed: number0"):
            self.assertIn(command, script)
        self.assertIn('send_control_key plus', script)
        self.assertIn('send_control_key minus', script)
        self.assertIn('send_control_key 0', script)
        self.assertIn('key pressed: fast forward', script)
        self.assertIn('key pressed: rewind', script)
        self.assertIn('key pressed: stop', script)
        self.assertIn('*"key pressed:"*)', script)
        self.assertIn('last_action_ms', script)
        self.assertIn('date +%s%3N', script)
        self.assertIn('key pressed: enter', script)
        self.assertIn('echo previous_page', script)
        self.assertIn('echo next_page', script)
        self.assertIn('--kill-whom=main --signal=SIGUSR1 tv-kiosk-browser.service', script)
        self.assertIn('--kill-whom=main --signal=SIGUSR2 tv-kiosk-browser.service', script)
        self.assertIn("cec-client -t p -d 31", script)
        self.assertIn("find_cec_device", script)
        self.assertIn("timeout 5 cec-ctl", script)
        self.assertIn("Physical Address", script)
        self.assertIn('[ "$device_count" -eq 1 ]', script)
        self.assertIn('grep -q "device #0: TV"', script)
        self.assertIn('"$cec_device" </dev/null', script)
        self.assertIn("</dev/null", script)
        self.assertNotIn("printf 'as\\n'", script)

    def test_remote_restart_never_wakes_or_selects_the_tv(self):
        script = (ROOT / "scripts" / "rahamin-kiosk-remote").read_text(encoding="utf-8")
        self.assertNotIn("printf 'as\\n'", script)
        self.assertNotIn("echo 'as'", script)
        self.assertNotIn("echo as", script)
        self.assertNotIn("on 0", script)
        self.assertNotIn("tx 10:04", script)

    def test_remote_service_waits_for_wayland(self):
        unit = (ROOT / "systemd" / "tv-kiosk-remote.service").read_text(encoding="utf-8")
        self.assertIn("wayland-0", unit)
        self.assertIn("Restart=always", unit)

    def test_baiamonte_remote_controls_dashboard_without_page_signals(self):
        script = (ROOT / "scripts" / "rahamin-kiosk-remote").read_text(encoding="utf-8")
        unit = (ROOT / "systemd" / "tv-kiosk-remote.service").read_text(encoding="utf-8")
        self.assertIn('KIOSK_VARIANT=${KIOSK_VARIANT:-auto}', script)
        self.assertIn('[ "$KIOSK_VARIANT" = baiamonte ]', script)
        self.assertIn("send_key left", script)
        self.assertIn("send_key right", script)
        self.assertIn("send_key Return", script)
        self.assertIn('play_pause) send_key space', script)
        self.assertIn("EnvironmentFile=-/etc/tv-kiosk/kiosk.env", unit)

    def test_labwc_hides_and_warps_cursor(self):
        config = (ROOT / "session" / "labwc-rc.xml").read_text(encoding="utf-8")
        autostart = (ROOT / "session" / "labwc-autostart").read_text(encoding="utf-8")
        self.assertIn('action name="HideCursor"', config)
        self.assertIn('action name="WarpCursor"', config)
        self.assertEqual(config.count('action name="ToggleFullscreen"'), 2)
        self.assertIn('identifier="*RahaminPrimary*" serverDecoration="no"', config)
        self.assertIn('identifier="*BaiamonteSecondary*" serverDecoration="no"', config)
        self.assertIn("wtype -M alt -M logo", autostart)

    def test_successful_updates_restart_remote_listener(self):
        updater = (ROOT / "scripts" / "update-kiosk.sh").read_text(encoding="utf-8")
        self.assertIn("try-restart tv-kiosk-remote.service", updater)
        self.assertIn("systemctl --no-block --user try-restart tv-kiosk-remote.service", updater)


if __name__ == "__main__":
    unittest.main()
