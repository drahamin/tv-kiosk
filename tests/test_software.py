import base64
import hashlib
import io
import json
import runpy
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
release = runpy.run_path(str(ROOT/"scripts/miami-release.py"))


class SoftwareTests(unittest.TestCase):
    def test_history(self):
        rows = "\n".join(letter*40+" HEAD@{1234}" for letter in "aabcdef09")
        result = release["fleet"].software.history(rows)
        self.assertEqual([item["version"] for item in result],[c*7 for c in "abcdef"])
        self.assertEqual(result[0]["at"],1234)

    def test_signed_offline_upload_and_install_recheck(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = folder/"test-key"
            subprocess.run(["openssl","genpkey","-algorithm","ed25519","-out",key],check=True)
            public = subprocess.check_output(["openssl","pkey","-in",key,"-pubout","-outform","DER"])
            bundle = b"test bundle"
            msg = json.dumps(dict(type="pi-tv-release-v1",commit="a"*40,sha256=hashlib.sha256(bundle).hexdigest()))
            (folder/"msg").write_text(msg)
            signature = subprocess.check_output(["openssl","pkeyutl","-sign","-inkey",key,"-rawin","-in",folder/"msg"])
            def package(content, sig=signature):
                buf = io.BytesIO()
                with zipfile.ZipFile(buf,"w") as archive:
                    archive.writestr("release",json.dumps(dict(message=msg,signature=base64.b64encode(sig).decode())))
                    archive.writestr("main.bundle",content)
                return buf.getvalue()
            with patch.object(release["fleet"],"MANAGER",base64.b64encode(public).decode()):
                verify = release["unpack_offline"]
                with self.assertRaises(ValueError):
                    verify(package(bundle+b"!"),folder)
                with self.assertRaises(subprocess.CalledProcessError):
                    verify(package(bundle,b"x"*64),folder)
                commit, blob = verify(package(bundle),folder)
                pending = folder/"pending"
                for contents, current in [(blob+b"!", "b"*40), (blob,commit)]:
                    pending.write_bytes(contents)
                    with self.assertRaises(ValueError):
                        release["offline_target"](pending,folder,current)
                pending.write_bytes(blob)
                self.assertEqual(release["offline_target"](pending,folder,"b"*40),commit)
                self.assertEqual((folder/"main.bundle").read_bytes(),bundle)
