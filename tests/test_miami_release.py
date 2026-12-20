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
    def test_non_file_pending_does_not_block_signed_channel(self):
        with tempfile.TemporaryDirectory() as tmp:
            pending = Path(tmp) / "pending"
            link = Path(tmp) / "link"
            pending.mkdir()
            link.symlink_to(pending)
            for path in (pending, link):
                with patch.object(client, "fetch", return_value="a"*40) as fetch:
                    client.main("a"*40, path)
                    fetch.assert_called_once()
                    self.assertTrue(path.exists())

    def test_recovery_after_all_regular_routes_only(self):
        with patch.object(client,"fetch",side_effect=OSError) as fetch, \
             patch.object(client,"recover",return_value="d"*40) as recover:
            client.main("a"*40)
            self.assertEqual([call.args[0] for call in fetch.call_args_list],
                             [client.fleet.LOCAL,client.CLOUD,client.fleet.EDGE])
            recover.assert_called_once()

    def test_recovery_requires_exact_forward_revision(self):
        current, target = "a"*40, "b"*40
        with patch.object(client,"verified_release",return_value=(target,"unused")), \
             patch.object(client.subprocess,"check_output",return_value=current.encode()) as head, \
             patch.object(client.subprocess,"run") as run:
            with self.assertRaises(ValueError):
                client.recover(None,target)
            run.assert_not_called()
            with self.assertRaises(ValueError):
                client.recover(None,current)
            self.assertEqual(run.call_args.args[0][-2:],[client.REPO,target])
            head.return_value = target.encode()
            run.side_effect = [None,subprocess.CalledProcessError(1,"merge-base")]
            with self.assertRaises(subprocess.CalledProcessError):
                client.recover(None,current)
            self.assertEqual(run.call_args.args[0],["git","merge-base","--is-ancestor",current,target])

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
                get.side_effect = [signed(msg+" ")]
                with self.assertRaises(subprocess.CalledProcessError):
                    client.recover(folder,"a"*40)
                get.side_effect = [signed(msg),b"changed"]
                with self.assertRaises(ValueError):
                    client.fetch("test",folder,"bootstrap")
                self.assertFalse((folder/"main.bundle").exists())
                get.side_effect = [signed(msg)]
                self.assertEqual(client.fetch("test",folder,commit),commit)
                get.side_effect = [signed(msg),b"expected"]
                self.assertEqual(client.fetch("test",folder,"bootstrap"),commit)
                self.assertEqual((folder/"main.bundle").read_bytes(),b"expected")
