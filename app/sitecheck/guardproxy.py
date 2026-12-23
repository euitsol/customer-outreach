"""A tiny local HTTP proxy for the headless browser that refuses private addresses.

Checking the first URL is not enough in a browser (redirects, scripts and images go anywhere), so every
connection the browser makes goes through here and is made to a vetted public address."""
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit

from app.sitecheck import Unknown, net

IDLE_SECONDS = 30


def _pipe(a, b):
    while True:
        ready, _, _ = select.select([a, b], [], [], IDLE_SECONDS)
        if not ready:
            return
        for src in ready:
            data = src.recv(65536)
            if not data:
                return
            (b if src is a else a).sendall(data)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(IDLE_SECONDS)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 65536:
                chunk = self.request.recv(8192)
                if not chunk:
                    return
                head += chunk
            head, _, rest = head.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, target, version = lines[0].split(" ", 2)
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                host = host.strip("[]")
            else:
                parts = urlsplit(target)
                host, port = parts.hostname, parts.port or 80
            port = int(port)
            if port not in (80, 443, 8080, 8443):
                raise Unknown("port not allowed")
            with socket.create_connection((net.public_ip(host, port), port), timeout=IDLE_SECONDS) as upstream:
                if method == "CONNECT":
                    self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    upstream.sendall(rest)
                else:
                    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                    headers = [h for h in lines[1:] if not h.lower().startswith(("proxy-", "connection:"))]
                    request = "\r\n".join([f"{method} {path} {version}", *headers, "Connection: close"])
                    upstream.sendall(request.encode("latin-1") + b"\r\n\r\n" + rest)
                _pipe(self.request, upstream)
        except (Unknown, OSError, ValueError):
            try:
                self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def start():
    """(server, "http://127.0.0.1:port"). Call server.shutdown() and server_close() when done."""
    server = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
