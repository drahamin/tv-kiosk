import json
import os
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class InstallProfileTests(unittest.TestCase):
    def detect(self, model, profile="auto"):
        env = {**os.environ, "KIOSK_HARDWARE_MODEL": model, "KIOSK_PROFILE": profile}
        return subprocess.run(["sh", str(ROOT / "scripts" / "detect-hardware-profile")], env=env, check=True, capture_output=True, text=True).stdout.strip()

    def test_zero_models_select_single_page_profile(self):
        self.assertEqual(self.detect("Raspberry Pi Zero W Rev 1.1"), "zero")
        self.assertEqual(self.detect("Raspberry Pi Zero 2 W Rev 1.0"), "zero")

    def test_pi_three_and_later_select_multi_page_profile(self):
        self.assertEqual(self.detect("Raspberry Pi 3 Model B Plus Rev 1.3"), "multi")
        self.assertEqual(self.detect("Raspberry Pi 5 Model B Rev 1.0"), "multi")

    def test_profile_can_be_overridden_for_image_testing(self):
        self.assertEqual(self.detect("Raspberry Pi 3 Model B", "zero"), "zero")

    def test_zero_default_is_one_baiamonte_tv_page(self):
        config = json.loads((ROOT / "config" / "kiosk-zero.json").read_text(encoding="utf-8"))
        self.assertTrue(config["setup_complete"])
        self.assertEqual(len(config["pages"]), 1)
        self.assertEqual(config["pages"][0]["url"], "http://192.168.0.10:8123")

    def test_baiamonte_pi_three_default_uses_full_dashboard(self):
        config = json.loads((ROOT / "config" / "kiosk-baiamonte.json").read_text(encoding="utf-8"))
        self.assertTrue(config["setup_complete"])
        self.assertEqual(len(config["pages"]), 1)
        self.assertIn("All Pages", config["pages"][0]["name"])
        self.assertEqual(config["pages"][0]["url"], "http://192.168.0.10:8123")

    def test_rahamin_default_is_ready_with_five_pages(self):
        config = json.loads((ROOT / "config" / "kiosk.json").read_text(encoding="utf-8"))
        self.assertTrue(config["setup_complete"])
        self.assertEqual(config["rotation_seconds"], 45)
        self.assertEqual(len(config["pages"]), 5)
        self.assertTrue(all(page["enabled"] for page in config["pages"]))

    def test_universal_image_contains_dual_wifi_and_profile_settings(self):
        builder = (ROOT / "image" / "build-image.sh").read_text(encoding="utf-8")
        self.assertIn("WIFI_PRIMARY_SSID", builder)
        self.assertIn("WIFI_SECONDARY_SSID", builder)
        self.assertIn("WIFI_PRIMARY_PSK", builder)
        self.assertIn("WIFI_SECONDARY_PSK", builder)

    def test_image_builder_excludes_generated_python_caches(self):
        builder = (ROOT / "image" / "build-image.sh").read_text()
        self.assertIn("--exclude='__pycache__'", builder)
        self.assertIn("--exclude='*.py[co]'", builder)
        self.assertIn("Rahamin-Home", builder)
        self.assertIn("Rahamin-Baiamonte", builder)
        self.assertIn("KIOSK_PROFILE", builder)
        self.assertIn("KIOSK_VARIANT", builder)
        self.assertIn("rahamin-kiosk-universal.img", builder)
        self.assertIn("baiamonte-kiosk-universal.img", builder)
        self.assertIn("rahamin-kiosk-five-page.img", builder)
        self.assertIn("raspios_lite_armhf_latest", builder)
        self.assertIn("band=bg", builder)
        self.assertIn("hidden=true", builder)
        self.assertIn("powersave=2", builder)
        self.assertIn("logo.nologo", builder)
        self.assertIn("disable_splash=1", builder)
        self.assertIn("userconfig.service", builder)

    def test_updates_detect_and_persist_missing_hardware_profile(self):
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        updater = (ROOT / "scripts" / "update-kiosk.sh").read_text(encoding="utf-8")
        self.assertIn('KIOSK_PROFILE=auto KIOSK_HARDWARE_MODEL="$HARDWARE_MODEL"', setup)
        self.assertIn("KIOSK_HARDWARE_PROFILE=%s", setup)
        self.assertNotIn("authorized_keys", setup)
        self.assertEqual(updater.count('git merge --ff-only "$target"'), 1)
        self.assertLess(updater.index('git fetch --quiet origin "$BRANCH"'), updater.index('git merge --ff-only "$target"'))
        self.assertIn('WIFI_BAND=a', setup)
        self.assertIn('WIFI_BAND=bg', setup)

    def test_system_repair_unlocks_only_invalid_kiosk_accounts(self):
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        self.assertIn('KIOSK_PASSWORD_STATE=$(passwd -S "$KIOSK_USER"', setup)
        self.assertIn("L|LK|NP)", setup)
        self.assertIn("/dev/urandom", setup)
        self.assertIn("| chpasswd", setup)

    def test_profile_branding_and_hdmi_fallbacks_are_installed(self):
        boot = (ROOT / "session" / "boot.html").read_text(encoding="utf-8")
        browser = (ROOT / "scripts" / "browser-controller.py").read_text(encoding="utf-8")
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        for asset in ("pi-tv-kiosk.svg", "baiamonte-tv.png", "miami-tv.svg"):
            self.assertIn(asset, boot)
            self.assertTrue((ROOT / "session" / asset).is_file())
        self.assertIn("variant={quote(KIOSK_VARIANT)}", browser)
        self.assertIn("updateBoot", boot)
        self.assertNotIn("animation: stages", boot)
        self.assertIn("display_auto_detect=1", setup)
        self.assertIn("hdmi_force_hotplug=1", setup)
        self.assertIn("hdmi_force_edid_audio=1", setup)
        self.assertIn("hdmi_group=1", setup)
        self.assertIn("hdmi_mode=16", setup)
        packages = (ROOT / "scripts/install-required-packages.sh").read_text()
        self.assertIn("wlr-randr", packages)
        self.assertIn("xdotool", packages)
        self.assertIn("max_framebuffers=2", setup)
        self.assertIn("video=HDMI-A-1:3840x2160@30D", setup)
        self.assertIn('not token.startswith(("video=HDMI-A-1:", "video=HDMI-A-2:"))', setup)
        self.assertNotIn('tokens.extend(("video=HDMI-A-1:3840x2160@30D", "video=HDMI-A-2:3840x2160@30D"))', setup)

    def test_pi_four_and_five_enable_second_display_once(self):
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        self.assertIn("dual-hdmi-default-v1", setup)
        self.assertIn("kiosk-config-edit.py\" dual-hdmi", setup)
        helper = (ROOT / "scripts" / "kiosk-config-edit.py").read_text(encoding="utf-8")
        self.assertIn('config["secondary_display_enabled"] = True', helper)
        self.assertIn('rahamin:*"Raspberry Pi 4"*', setup)
        self.assertIn('rahamin:*"Raspberry Pi 5"*', setup)
        self.assertIn('mom:*"Raspberry Pi 4"*', setup)

    def test_mom_profile_is_vpn_free_dual_display_with_cloudflare_edges(self):
        config = json.loads((ROOT / "config" / "kiosk-mom.json").read_text(encoding="utf-8"))
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        builder = (ROOT / "image" / "build-image.sh").read_text(encoding="utf-8")
        edge = (ROOT / "scripts" / "rahamin-kiosk-mom-edge").read_text(encoding="utf-8")
        self.assertEqual(len(config["pages"]), 5)
        self.assertTrue(config["secondary_display_enabled"])
        self.assertEqual(config["secondary_display_url"], "http://127.0.0.1:18101")
        self.assertTrue(all(page["url"].startswith("http://127.0.0.1:") for page in config["pages"]))
        self.assertIn("mom-dual-display-pi4.img", builder)
        self.assertIn("The Mom image is VPN-free", builder)
        self.assertIn("config/kiosk-mom.json", installer)
        self.assertIn("CF-Access-Client-Id", edge)
        self.assertIn("CF-Access-Client-Secret", edge)
        for port in (18101, 18998, 18999, 18199):
            self.assertIn(str(port), edge)

    def test_baiamonte_can_install_authenticated_cloud_edge_fallback(self):
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        edge = (ROOT / "scripts" / "rahamin-kiosk-baiamonte-edge").read_text(encoding="utf-8")
        self.assertIn("baiamonte-cloudflare.env", setup)
        self.assertIn("http://127.0.0.1:18101", setup)
        self.assertIn("CF-Access-Client-Id", edge)
        self.assertIn("CF-Access-Client-Secret", edge)
        self.assertIn("proxy_next_upstream", edge)
        self.assertIn("proxy_cache_path", edge)
        self.assertIn("proxy_cache_use_stale", edge)
        weather, static = edge.split("weather-tile|nexrad-tile", 1)[1].split("api/map-tile/", 1)
        self.assertIn("proxy_cache off;", weather)
        self.assertNotIn("cache_common", weather)
        self.assertIn("proxy_cache_revalidate on;", static)
        self.assertIn("adsb/display|ais/tv", edge)
        self.assertIn("location = /", edge)
        self.assertIn("proxy_cache_valid 200 5m", edge)
        self.assertIn("proxy_cache_valid 200 1d", edge)
        self.assertIn("proxy_cache_valid 200 30d", edge)
        self.assertIn('if unchanged:', edge)
        self.assertIn('systemctl reload nginx.service', edge)
        self.assertNotIn('systemctl restart nginx.service', edge)

    def test_firstboot_explicitly_tries_both_wifi_profiles_without_wizard(self):
        firstboot = (ROOT / "image" / "tv-kiosk-firstboot").read_text(encoding="utf-8")
        unit = (ROOT / "image" / "tv-kiosk-firstboot.service").read_text(encoding="utf-8")
        builder = (ROOT / "image" / "build-image.sh").read_text(encoding="utf-8")
        self.assertIn('"$WIFI_PRIMARY_SSID" "$WIFI_SECONDARY_SSID"', firstboot)
        self.assertIn('connection up "Rahamin WiFi $wifi_ssid"', firstboot)
        self.assertIn("802-11-wireless.hidden yes", (ROOT / "install.sh").read_text(encoding="utf-8"))
        self.assertNotIn("userconfig.service", unit)
        self.assertNotIn("cloud-final.service", unit)
        self.assertNotIn("Before=", unit)
        self.assertNotIn("Conflicts=", unit)
        self.assertIn('getty@tty1.service"', builder)

    def test_firstboot_enables_key_only_recovery_before_network_setup(self):
        firstboot = (ROOT / "image" / "tv-kiosk-firstboot").read_text(encoding="utf-8")
        account = firstboot.index("if ! id kiosk")
        network = firstboot.index("progress 2 'Connecting to Wi-Fi and the internet'")
        self.assertLess(account, network)
        self.assertIn("config/kiosk-admin.pub", firstboot)
        self.assertIn("/home/kiosk/.ssh/authorized_keys", firstboot)
        self.assertIn("passwd -S kiosk", firstboot)
        self.assertNotIn("NOPASSWD: ALL", firstboot)

    def test_two_image_builder_selects_adaptive_baiamonte_and_rahamin_pi_three(self):
        builder = (ROOT / "image" / "build-images.sh").read_text(encoding="utf-8")
        self.assertIn("KIOSK_VARIANT=baiamonte KIOSK_PROFILE=auto", builder)
        self.assertIn("KIOSK_VARIANT=rahamin KIOSK_PROFILE=multi", builder)

    def test_installer_separates_brand_variant_from_hardware_profile(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("KIOSK_VARIANT=${KIOSK_VARIANT:-auto}", installer)
        self.assertIn("KIOSK_VARIANT=$INSTALL_VARIANT", installer)
        self.assertIn("config/kiosk-baiamonte.json", installer)
        self.assertIn("config/kiosk-zero.json", installer)

    def test_installer_uses_matching_lightweight_wayland_session(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        updater = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        self.assertIn("avahi-daemon cec-utils git labwc lightdm", installer)
        self.assertIn("autologin-session=labwc", installer)
        self.assertIn("autologin-session=labwc", updater)
        self.assertNotIn("autologin-session=openbox", installer)
        self.assertIn("cog zram-tools", installer)
        self.assertIn("BROWSER_PACKAGE=cog", (ROOT / "scripts/install-required-packages.sh").read_text())

    def test_cloudconnexa_profile_is_private_and_optional(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        builder = (ROOT / "image" / "build-image.sh").read_text(encoding="utf-8")
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("CLOUDCONNEXA_PROFILE_FILE", installer)
        self.assertIn("CLOUDCONNEXA_PROFILE_FILE", builder)
        self.assertIn("cloudconnexa-baiamonte-dashboard.ovpn", builder)
        self.assertIn("network-manager-openvpn", (ROOT / "scripts/install-required-packages.sh").read_text())
        self.assertIn("tv-kiosk-cloudconnexa.service", setup)
        self.assertIn("image/*.ovpn", ignore)

    def test_zero_swap_and_cloud_boot_are_idempotent(self):
        setup = (ROOT / "scripts" / "apply-system-config.sh").read_text(encoding="utf-8")
        zram = (ROOT / "scripts" / "rahamin-zramswap").read_text(encoding="utf-8")
        self.assertIn("/proc/swaps", zram)
        self.assertIn("ExecStart=/usr/local/sbin/rahamin-zramswap", setup)
        self.assertIn("/etc/cloud/cloud-init.disabled", setup)


if __name__ == "__main__":
    unittest.main()
