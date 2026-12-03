"""A stand-in for `tailscale serve` in front of Steward, for phone.spec.ts (project 5, V21).

Listens on 127.0.0.1:TLS_PORT with TLS, using a certificate made at start for the e2e tailnet's name
(steward.tail0e2e.ts.net, valid for a day), and forwards each request to 127.0.0.1:UPSTREAM_PORT. As `tailscale
serve` does, it passes the browser's Host through and adds X-Forwarded-For and Tailscale-User-Login; any such header
the browser sent is dropped first. It writes the certificate's SPKI SHA-256 (base64) to test-results/tailnet-spki.txt,
for the phone browser's --ignore-certificate-errors-spki-list, and prints "tailnet proxy ready" once it listens.

Usage: tailnet_proxy.py TLS_PORT UPSTREAM_PORT. Stops on SIGTERM, and when the Playwright run that started it is gone
(STEWARD_E2E_OWNER)."""
import base64
import datetime
import hashlib
import http.client
import http.server
import os
import signal
import ssl
import sys
import tempfile
import threading
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOST = "steward.tail0e2e.ts.net"
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade"}
OURS = {"x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip", "tailscale-user-login"}


def make_certificate(directory: Path) -> tuple[Path, Path, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = directory / "cert.pem", directory / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    spki = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return cert_file, key_file, base64.b64encode(hashlib.sha256(spki).digest()).decode()


def handler(upstream: int):
    class Forward(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def handle_any(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or None
            headers = [(k, v) for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP | OURS]
            headers += [("X-Forwarded-For", "127.0.0.1"), ("Tailscale-User-Login", "kit@example.com")]
            up = http.client.HTTPConnection("127.0.0.1", upstream, timeout=60)
            try:
                up.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
                for k, v in headers:
                    up.putheader(k, v)
                up.endheaders(body)
                r = up.getresponse()
                data = r.read()
                self.send_response(r.status, r.reason)
                for k, v in r.getheaders():
                    if k.lower() not in HOP_BY_HOP | {"content-length"}:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
            except OSError:
                self.send_error(502)
            finally:
                up.close()
                self.close_connection = True

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = handle_any

    return Forward


def main() -> None:
    tls_port, upstream = int(sys.argv[1]), int(sys.argv[2])
    directory = Path(tempfile.mkdtemp())
    cert_file, key_file, spki = make_certificate(directory)
    out = Path("test-results/tailnet-spki.txt")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(spki)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    for f in (cert_file, key_file):
        f.unlink()
    directory.rmdir()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", tls_port), handler(upstream))
    server.daemon_threads = True
    server.socket = context.wrap_socket(server.socket, server_side=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    owner = int(os.environ.get("STEWARD_E2E_OWNER") or 0)

    def watch():
        while not stop.is_set():
            if owner:
                try:
                    os.kill(owner, 0)
                except OSError:
                    stop.set()
            time.sleep(2)

    threading.Thread(target=watch, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("tailnet proxy ready", flush=True)
    stop.wait()
    server.shutdown()


if __name__ == "__main__":
    main()
