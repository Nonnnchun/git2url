"""Test app: reports its version and one setting, and can try to reach another host."""

import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

VERSION = "v1"


def probe(host: str) -> str:
    try:
        address = socket.gethostbyname(host)
    except OSError:
        return "dns-failed"
    try:
        socket.create_connection((address, 80), timeout=3).close()
    except OSError:
        return "blocked"
    return "connected"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/probe":
            body = probe(parse_qs(url.query)["host"][0])
        else:
            body = f"{VERSION} greeting={os.environ.get('GREETING', 'none')}"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())


ThreadingHTTPServer(("0.0.0.0", int(os.environ["PORT"])), Handler).serve_forever()
