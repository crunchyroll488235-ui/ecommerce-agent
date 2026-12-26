"""The practice shop on a local web server. It knows what was really saved, and can fail.

The server decides what is saved, and the page only shows it after the answer. So the
tests can compare what the app believes with what is true.
"""

import http.server
import threading
import time
from urllib.parse import urlsplit

from app.marketplace.practice_adapter import FOLDER, PracticeShop

ASK_THE_SERVER = b"""<script>{
  const button = document.getElementById("save"), show = button.onclick;
  const say = text => document.getElementById("result").textContent = text;
  button.onclick = async () => {
    try {
      const answer = await fetch("/saved", { method: "POST", body: formValues.title });
      if (answer.ok) show(); else say("Something went wrong");
    } catch { say("No connection"); }
  };
}</script>"""


class WebShop:
    """`mode`: "ok", "down" (no connection), "error" (503), or "lost" (saved, no answer)."""

    def __init__(self):
        self.mode = "ok"
        self.saved = []  # the titles, in order
        self.visits = 0
        shop = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                shop.visits += self.path.startswith("/shop.html")
                if shop.mode == "down":
                    self.connection.close()
                elif shop.mode == "error":
                    self.send_error(503)
                else:
                    name = urlsplit(self.path).path.strip("/")
                    body = (FOLDER / name).read_bytes() if (FOLDER / name).is_file() else b""
                    if name == "shop.html":
                        body += ASK_THE_SERVER
                    kind = "text/css" if name.endswith("css") else "text/html"
                    self.answer(200, body, kind)

            def do_POST(self):
                title = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if shop.mode in ("ok", "lost"):
                    shop.saved.append(title)
                if shop.mode in ("down", "lost"):
                    self.connection.close()
                else:
                    self.answer(204 if shop.mode == "ok" else 503)

            def answer(self, status, body=b"", kind="text/plain"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_port
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


def use_web_shop(port):
    """Every practice session of this process goes to the web server from now on."""
    original = PracticeShop.new_listing_address

    def address(self, profile, values):
        local = original(self, profile, values)
        return f"http://127.0.0.1:{port}/shop.html?{local.split('?', 1)[1]}"

    PracticeShop.new_listing_address = address
    return lambda: setattr(PracticeShop, "new_listing_address", original)


def until(condition, seconds=30):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return condition()
