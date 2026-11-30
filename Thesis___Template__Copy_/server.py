from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

PDF_PATH = Path("thesis.pdf").resolve()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/", "/thesis.pdf"):
            self.send_error(404)
            return

        data = PDF_PATH.read_bytes()

        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", "inline")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

HTTPServer(("127.0.0.1", 8080), Handler).serve_forever()
