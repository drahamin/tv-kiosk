import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MomMaintenanceTests(unittest.TestCase):
    def test_scope_permissions_and_start(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            (d / "bin").mkdir()
            for name, body in {
                "id": 'echo 0',
                "stat": 'echo "$TEST_TOKEN_MODE"',
                "systemctl": 'printf "%s\\n" "$*" >> "$TEST_LOG"',
            }.items():
                shim = d / "bin" / name
                shim.write_text("#!/bin/sh\n" + body + "\n")
                shim.chmod(0o755)
            script = ROOT / "scripts/apply-mom-maintenance.sh"
            staged = d / "apply.sh"
            staged.write_text(script.read_text().replace("/etc/tv-kiosk", directory)
                              .replace("/etc/systemd/system", directory)
                              .replace("/usr/local/libexec/pi-tv-mom-maintenance/cloudflared", str(d / "standalone"))
                              .replace("/usr/bin/cloudflared", str(d / "cloudflared")))
            log = d / "systemctl.log"
            env = {**os.environ, "PATH": f"{d / 'bin'}:{os.environ['PATH']}",
                   "TEST_LOG": str(log), "KIOSK_APP_DIR": str(ROOT)}

            def run(role, mode="0:0:600"):
                return subprocess.run(["sh", str(staged), role],
                                      env={**env, "TEST_TOKEN_MODE": mode},
                                      text=True, capture_output=True)

            self.assertEqual(run("mom").returncode, 0)
            (d / "mom-maintenance.token").write_text("fixture-secret")
            self.assertEqual(run("rahamin").returncode, 0)
            self.assertEqual(run("mom", "0:0:644").returncode, 1)
            self.assertEqual(run("mom").returncode, 1)  # No cloudflared.
            self.assertFalse(log.exists())
            connector = d / "cloudflared"
            connector.touch(mode=0o755)
            result = run("mom")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("fixture-secret", result.stdout + result.stderr)
            self.assertEqual(run("mom").returncode, 0)
            lines = log.read_text().splitlines()
            self.assertEqual(lines.count("daemon-reload"), 1)
            self.assertEqual(lines.count("enable --now --no-block tv-kiosk-mom-maintenance.service"), 2)
            self.assertNotIn("fixture-secret", log.read_text())

            # A routine fleet upgrade must not replace the existing offsite unit.
            standalone = d / "standalone"
            standalone.touch(mode=0o755)
            unit = d / "tv-kiosk-mom-maintenance.service"
            original = unit.read_text().replace("/usr/bin/cloudflared", str(standalone))
            unit.write_text(original)
            self.assertEqual(run("mom").returncode, 0)
            self.assertEqual(unit.read_text(), original)
            self.assertEqual(log.read_text().splitlines().count("daemon-reload"), 1)
            self.assertEqual(run("mom", "0:0:644").returncode, 1)

    def test_service_uses_systemd_secret_and_retries(self):
        unit = (ROOT / "systemd/tv-kiosk-mom-maintenance.service").read_text()
        self.assertIn("DynamicUser=yes", unit)
        self.assertIn("LoadCredential=tunnel-token:", unit)
        self.assertIn("--token-file %d/tunnel-token", unit)
        self.assertIn("Restart=always", unit)
        self.assertIn("RestartSec=30", unit)


if __name__ == "__main__":
    unittest.main()
