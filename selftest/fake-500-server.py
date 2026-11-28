#!/usr/bin/env python3
"""Negative control for the /api/fs/list gate in kit/tui-test.sh.

Prints exactly what `opencode serve --port 0` prints (a listening URL and a
generated password), then answers EVERY request with the same 500 JSON the
pre-fix Mavericks binary produced. If tui-test.sh --api-only ever exits 0 against
this shim, the gate cannot detect the bug it exists to detect and must be fixed.

Usage:  ./tui-test.sh --api-only ./selftest/fake-500-server.py
"""
import http.server
import socketserver


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"_tag":"SQLiteError","message":"near \\"returning\\": syntax error"}'
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


with socketserver.TCPServer(("127.0.0.1", 0), Handler) as srv:
    host, port = srv.server_address[:2]
    print(f"server listening on http://{host}:{port}", flush=True)
    print("server password BADCONTROL", flush=True)
    srv.serve_forever()
