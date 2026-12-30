"""EN: A tiny HTTP server inside the container: /health for the healthcheck, /metrics for Prometheus.
RU: Маленький HTTP-сервер внутри контейнера: /health для проверки здоровья, /metrics для Prometheus.
"""

import http.server
import threading

# EN: requests at the same time; more are closed at once (the pids limit is small)
# RU: запросов одновременно; лишние сразу закрываются (лимит pids маленький)
MAX_CLIENTS = 8


def serve(port, keeper, version, host="0.0.0.0"):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "image-keeper"
        sys_version = ""
        # EN: a client that sends nothing does not keep a thread for long
        # RU: клиент, который ничего не шлёт, не занимает поток надолго
        timeout = 10

        def _send(self, code, body, ctype="text/plain; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/health":
                if keeper.healthy():
                    self._send(200, "ok\n")
                else:
                    self._send(503, "not ready: the Podman API did not answer or the loop is stuck\n")
            elif path == "/metrics":
                self._send(200, keeper.metrics(version), "text/plain; version=0.0.4; charset=utf-8")
            elif path == "/":
                self._send(200, f"image-keeper {version}: /health /metrics\n")
            else:
                self._send(404, "not found\n")

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    server = _Server((host, port), Handler)
    thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    thread.start()
    return server


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(MAX_CLIENTS)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()
