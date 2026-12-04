"""A stand-in for Anthropic's API inside the runner (stage 2): HTTPS on 443 with the certificate it is given,
answering the two requests the gateway's key check makes. It prints one line a request: the method, the path and the
SHA-256 of the x-api-key header, never the key. Standard library only: it runs with the Python in Steward's own image.

    python fake_anthropic.py /certs/leaf.pem /certs/leaf.key
"""
import hashlib
import json
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def answer(path: str, body: dict) -> tuple[int, dict]:
    if path.startswith("/v1/messages/count_tokens"):
        return 200, {"input_tokens": max(1, len(json.dumps(body)) // 4)}
    if path.startswith("/v1/messages"):
        return 200, {"id": "msg_fake_1", "type": "message", "role": "assistant", "model": body.get("model", "claude"),
                     "content": [], "stop_reason": "max_tokens", "stop_sequence": None,
                     "usage": {"input_tokens": 10, "output_tokens": 0, "cache_creation_input_tokens": 0,
                               "cache_read_input_tokens": 0}}
    return 404, {"type": "error", "error": {"type": "not_found_error", "message": "not here"}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:     # noqa: N802 - http.server's name
        raw = self.rfile.read(int(self.headers.get("content-length", "0") or 0))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        key = self.headers.get("x-api-key", "") or self.headers.get("authorization", "").removeprefix("Bearer ")
        print(f"REQUEST POST {self.path.split('?')[0]} key-sha256={hashlib.sha256(key.encode()).hexdigest()}", flush=True)
        print("HEADERS " + " ".join(sorted(k.lower() for k in self.headers.keys())), flush=True)     # names only
        status, out = answer(self.path, body if isinstance(body, dict) else {})
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.send_header("request-id", "req_fake_1")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


def main() -> None:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(sys.argv[1], sys.argv[2])
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    print("LISTENING", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
