import importlib.util
from http.client import IncompleteRead
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("miami_release",ROOT/"scripts/miami-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class OffsiteRecovery(unittest.TestCase):
    def test_heartbeat_survives_damaged_state_and_missing_git(self):
        agent = release.fleet
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)), patch.object(
                agent,"cmd",side_effect=FileNotFoundError()), patch.object(agent,"status",return_value="active"):
            for name in ("kiosk.json","hdmi-status.json","fleet-result.json"):
                (Path(tmp)/name).write_text("{")
            result = agent.report()
            self.assertEqual(result["hdmi1"],"Check config")
            self.assertEqual(result["version"],"Unknown")
            self.assertEqual(agent.state_object("fleet-result.json"),{})

    def test_outage_repairs_installed_version_without_merge(self):
        script = (ROOT/"scripts/update-kiosk.sh").read_text()
        # Mock system operations and never touch the host's service manager.
        script = script.replace('if id kiosk', 'if false').replace(
            '[ -x "$APP_DIR/scripts/apply-system-config.sh" ]', 'true').replace(
            '"$APP_DIR/scripts/apply-system-config.sh"', 'echo repaired')
        harness = """
        git() {
          case "$1" in
            remote|diff) return 0 ;;
            rev-parse) echo installed ;;
            *) echo unexpected; exit 90 ;;
          esac
        }
        timeout() { return 124; }
        systemctl() { exit 91; }
        """
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(["sh","-c",harness+script],env={"KIOSK_APP_DIR":tmp},
                                    text=True,capture_output=True)
        self.assertEqual(result.returncode,1)
        self.assertIn("retaining installed",result.stdout)
        self.assertIn("repaired",result.stdout)
        self.assertNotIn("unexpected",result.stdout)

    def test_interrupted_lan_response_then_cloud(self):
        with patch.object(release,"fetch",side_effect=[IncompleteRead(b""),"a"*40]) as fetch:
            release.main("a"*40)
            self.assertEqual([c.args[0] for c in fetch.call_args_list],
                             [release.fleet.LOCAL,release.CLOUD])

    def test_mom_rejects_login_and_truncated_pages(self):
        agent = release.fleet
        opener = MagicMock()
        login, valid = MagicMock(), MagicMock()
        for page in (login,valid):
            page.__enter__.return_value = page
            page.status = 200
        login.read.return_value = b"Miami Home TV sign in"
        valid.read.return_value = b"<title>Miami Shores Live</title>"
        opener.open.side_effect = [login,IncompleteRead(b""),valid]
        with patch.object(agent,"build_opener",return_value=opener):
            self.assertEqual(agent.mom_route("miami"),agent.sites.MTLS["miami"])

    def test_proxy_layout_and_idempotence(self):
        script = (ROOT/"scripts/rahamin-kiosk-mom-edge").read_text()
        render = script.split("<<'PY'\n",1)[1].split("\nPY\n",1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp)/"env",Path(tmp)/"config"
            dns = Path(tmp)/"dns"
            dns.write_text("nameserver 192.168.1.1\nnameserver ::1\n")
            render = render.replace("/etc/resolv.conf",str(dns))
            def run():
                return subprocess.check_output([sys.executable,"-c",render,source,output])
            base = "CLOUDFLARE_ACCESS_CLIENT_ID=fixture.id\nCLOUDFLARE_ACCESS_CLIENT_SECRET=fixture.secret\nMOM_BAIAMONTE_ORIGIN=https://vine.example.org\n"
            for unified in (False,True):
                source.write_text(base + ("MIAMI_TV_ORIGIN=https://home.example.org\n" if unified else
                    "".join("MOM_MIAMI_"+name+"_ORIGIN=https://legacy.example.org\n" for name in ("ADSB","AIRPORT","AIS"))))
                self.assertEqual(run(),b"yes\n")
                self.assertEqual(run(),b"")
                conf = output.read_text()
                self.assertIn("listen 127.0.0.1:18117;",conf)
                self.assertIn("listen 127.0.0.1:18101;",conf)
                self.assertIn("resolver 192.168.1.1 [::1]",conf)
                self.assertIn("proxy_ssl_verify on",conf)
                self.assertIn("listen 127.0.0.1:"+("18106" if unified else "18998")+";",conf)
            source.write_text(base.replace("vine.example.org","mom-baiamonte-tv.rhmproxy.com")+
                              "MOM_MIAMI_ADSB_ORIGIN=https://legacy.example.org\n")
            run()
            conf = output.read_text()
            for port in (18106,18101,18117,18998):
                self.assertIn(f"listen 127.0.0.1:{port};",conf)
            self.assertIn("proxy_ssl_name kiosk-miami-tv.rhmproxy.com;",conf)
