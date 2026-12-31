"""Same-origin loopback panel for the simulated broker."""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json
from ducker.simulator.paper import execute


def serve(broker, port):
    host = f"127.0.0.1:{port}"
    page = Path(__file__).with_name("paper.html").read_bytes()

    class Panel(BaseHTTPRequestHandler):
        def reply(self, payload, status=200, kind="application/json"):
            body = payload if isinstance(payload,bytes) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind+"; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options","DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") != host or self.path != "/":
                return self.reply({},404)
            self.reply(page,kind="text/html")

        def do_POST(self):
            if (self.headers.get("Host") != host or self.path != "/api"
                    or self.headers.get("Origin") != "http://"+host
                    or self.headers.get("Content-Type") != "application/json"):
                return self.reply({},403)
            try:
                size = int(self.headers.get("Content-Length","0"))
                if not 0 < size <= 8192:
                    raise ValueError("Invalid request length")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data,dict) or not all(isinstance(v,str) for v in data.values()):
                    raise ValueError("Expected string parameters")
                result = execute(broker, data)
            except (RuntimeError,ValueError,KeyError,OverflowError) as exc:
                return self.reply({"error":str(exc)},400)
            self.reply(result)

    with HTTPServer(("127.0.0.1",port),Panel) as server:
        print(f"http://{host}  (Ctrl+C to stop)",flush=True)
        server.serve_forever()
