import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("release_client", Path(__file__).resolve().parents[1]/"scripts/miami-release.py")
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class ReleaseTests(unittest.TestCase):
    def test_signed_manifest_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = folder/"key"
            subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",key],check=True)
            pub = subprocess.check_output(["openssl","pkey","-in",key,"-pubout","-outform","DER"])
            digest = hashlib.sha256(b"expected").hexdigest()
            commit = "c"*40
            msg = json.dumps(dict(type="pi-tv-release-v1",commit=commit,sha256=digest))
            (folder/"input").write_text(msg)
            sig = subprocess.check_output(["openssl","pkeyutl","-sign","-inkey",key,"-rawin","-in",folder/"input"])
            def signed(body):
                return json.dumps(dict(message=body,signature=base64.b64encode(sig).decode()))
            with patch.object(client.fleet,"MANAGER",base64.b64encode(pub)), patch.object(client,"get") as get:
                get.side_effect = [signed(msg+" ")]
                with self.assertRaises(subprocess.CalledProcessError):
                    client.fetch("test",folder,commit)
                get.side_effect = [signed(msg),b"changed"]
                with self.assertRaises(ValueError):
                    client.fetch("test",folder,"bootstrap")
                self.assertFalse((folder/"main.bundle").exists())
                get.side_effect = [signed(msg)]
                self.assertEqual(client.fetch("test",folder,commit),commit)
                get.side_effect = [signed(msg),b"expected"]
                self.assertEqual(client.fetch("test",folder,"bootstrap"),commit)
                self.assertEqual((folder/"main.bundle").read_bytes(),b"expected")
