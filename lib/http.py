import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from lib.nfsa import json_error


class JSONHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            query = {k: v[0].strip() for k, v in parse_qs(urlparse(self.path).query).items()}
            status, data = self.run(query)
        except Exception as exc:
            status, data = 502, json_error(exc)
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
