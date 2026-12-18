import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


class RepairWindow(unittest.TestCase):
    def test_only_healthy_current_units_skip_repair(self):
        script = (Path(__file__).resolve().parents[1]/"scripts/update-kiosk.sh").read_text()
        body = script[script.index("recently_repaired()"):script.index('if [ "$current" = "$target" ]')]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stamp, report = root/"stamp", root/"last.json"
            body = body.replace("/run/tv-kiosk-reporting/last.json",str(report))
            body = body.replace("/etc/tv-kiosk",temp+"/etc").replace("/home/kiosk/.config/tv-kiosk",temp)
            def healthy(last="active"):
                args = ['sh','-c', 'BRANCH=main; current=abc; repair_stamp="$1"\n'
                        'systemctl() { printf "%s\\n" active active active '+last+'; }\n'
                        +body+'recently_repaired', 'test',str(stamp)]
                return subprocess.run(args).returncode==0
            self.assertFalse(healthy())
            stamp.write_text("abc")
            self.assertFalse(healthy())
            report.touch()
            self.assertTrue(healthy())
            self.assertFalse(healthy("failed"))
            os.utime(report,(0,0))
            self.assertFalse(healthy())
            report.touch()
            stamp.write_text("old")
            self.assertFalse(healthy())
            stamp.write_text("abc")
            os.utime(stamp,(0,0))
            self.assertFalse(healthy())
            stamp.touch()
            (root/"kiosk.json").touch()
            os.utime(root/"kiosk.json",(time.time()+2,)*2)
            self.assertFalse(healthy())
