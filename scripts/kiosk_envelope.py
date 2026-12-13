"""Small encrypted envelopes inside signed kiosk messages."""
import base64
import os
import subprocess
import tempfile
from pathlib import Path


def openssl(*args, data=b""):
    return subprocess.check_output(["openssl", *args], input=data, stderr=subprocess.DEVNULL, timeout=10)


def certificate(folder):
    key = folder/"transfer.key"
    cert = folder/"transfer.crt"
    if not cert.exists() or not key.exists():
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            tmp = Path(temp)
            openssl("req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256",
                    "-nodes","-days","3650","-subj","/CN=Pi TV transfer",
                    "-keyout",tmp/"key","-out",tmp/"cert")
            os.chmod(tmp/"key",0o600)
            os.replace(tmp/"key",key)
            os.replace(tmp/"cert",cert)
    return base64.b64encode(cert.read_bytes()).decode()


def seal(cert, data):
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)/"cert"
        dest.write_bytes(base64.b64decode(cert,validate=True))
        return base64.b64encode(openssl("cms","-encrypt","-binary","-outform","DER",
                                        "-aes-256-gcm",dest,data=data)).decode()


def unseal(folder, payload):
    return openssl("cms","-decrypt","-binary","-inform","DER","-inkey",folder/"transfer.key",
                   "-recip",folder/"transfer.crt",data=base64.b64decode(payload,validate=True))
