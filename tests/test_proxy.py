"""EN: The read-only proxy against a fake Podman API on a unix socket.
RU: Прокси только для чтения с поддельным Podman API на unix-сокете.
"""

import http.server
import logging
import os
import shutil
import socket
import socketserver
import stat
import tempfile
import threading
import unittest

from image_keeper.podman import Api
from image_keeper.proxy import allowed, serve

logging.getLogger("image-keeper").addHandler(logging.NullHandler())

# EN: 3 MB, more than one read of the proxy
# RU: 3 МБ, больше одного чтения прокси
BIG = b"0123456789abcdef" * (3 * 1024 * 1024 // 16)


class FakeUpstream:
    """EN: The Podman API on a unix socket: remembers every request that got through.
    RU: Podman API на unix-сокете: запоминает каждый запрос, который прошёл.
    """

    def __init__(self, path):
        self.seen = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                fake.seen.append((self.command, self.path, dict(self.headers)))
                if self.path.endswith("/_ping"):
                    body = b"OK"
                elif self.path.endswith("/images/json"):
                    body = b'[{"Id":"sha256:aa","RepoTags":["localhost/web:1"]}]'
                elif self.path.endswith("/get"):
                    body = BIG
                else:
                    body = b"everything"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_DELETE = do_HEAD = do_GET

            def log_message(self, *args):
                pass

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self.server = Server(path, Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def raw(sock_path, request):
    """EN: Send bytes as they are, return the status code of the answer.
    RU: Отправить байты как есть, вернуть код ответа.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(sock_path)
        s.sendall(request)
        data = b""
        try:
            while b"\r\n" not in data:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        except ConnectionResetError:
            pass
    return int(data.split(b" ")[1]) if data else 0


class TestAllowed(unittest.TestCase):
    def test_paths(self):
        for path in ("/_ping", "/version", "/images/json", "/v1.41/images/json", "/v4.0.0/_ping",
                     "/images/localhost/web:1.2/get", "/images/localhost/web-app:latest/get",
                     "/v1.41/images/localhost/a/b_c.d:2/get"):
            self.assertTrue(allowed(path), path)
        for path in ("/containers/json", "/events", "/events?until=1", "/info", "/images/json?all=1",
                     "/images/search?term=x", "/images/localhost/web:1/json", "/images/web/history",
                     "/images/../containers/json/get", "/images/./x/get", "/images//get", "/images/a//b/get",
                     "/v4.0.0/libpod/images/json", "/libpod/_ping", "/images/create", "/build",
                     "/exec/1/start", "/images/web/get/../../containers/json", "images/json", ""):
            self.assertFalse(allowed(path), path)


class TestProxy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.upstream_path = os.path.join(self.tmp, "podman.sock")
        self.listen = os.path.join(self.tmp, "proxy", "podman.sock")
        os.makedirs(os.path.dirname(self.listen))
        self.upstream = FakeUpstream(self.upstream_path)
        self.proxy = serve(self.listen, self.upstream_path, upstream_timeout=10)
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.api = Api("unix://" + self.listen, timeout=10)

    def tearDown(self):
        self.proxy.shutdown()
        self.proxy.server_close()
        self.upstream.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_socket_is_for_root_only(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.listen).st_mode), 0o600)

    def test_what_image_keeper_needs_goes_through(self):
        self.assertTrue(self.api.ping())
        self.assertEqual(self.api.images(), {"localhost/web:1": "aa"})

        class Out:
            data = b""

            def write(self, chunk):
                Out.data += chunk

        self.assertEqual(self.api.export("localhost/web:1", Out()), len(BIG))
        self.assertEqual(Out.data, BIG)
        # EN: the request to Podman is built anew: the client's headers are not passed on
        # RU: запрос к Podman строится заново: заголовки клиента не передаются
        method, path, headers = self.upstream.seen[-1]
        self.assertEqual((method, path), ("GET", "/images/localhost/web:1/get"))
        self.assertNotIn("Accept", headers)

    def test_everything_else_is_refused_and_never_reaches_podman(self):
        requests = [
            b"GET /containers/json HTTP/1.1\r\nHost: x\r\n\r\n",
            b"GET /events HTTP/1.1\r\nHost: x\r\n\r\n",
            b"GET /images/search?term=example.org/x HTTP/1.1\r\nHost: x\r\n\r\n",
            b"POST /images/json HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n",
            b"DELETE /images/localhost/web:1 HTTP/1.1\r\nHost: x\r\n\r\n",
            b"HEAD /images/json HTTP/1.1\r\nHost: x\r\n\r\n",
            b"GET /images/json HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\n\r\nhello",
            b"GET /images/json HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
            b"GET /images/../containers/json/get HTTP/1.1\r\nHost: x\r\n\r\n",
            b"GET /images/json HTTP/2\r\n\r\n",
            b"GET  /images/json HTTP/1.1\r\n\r\n",
        ]
        for request in requests:
            self.assertEqual(raw(self.listen, request), 403, request)
        self.assertEqual(self.upstream.seen, [])

    def test_a_long_request_head_is_dropped(self):
        self.assertEqual(raw(self.listen, b"GET /images/json HTTP/1.1\r\nX: " + b"a" * 20000 + b"\r\n\r\n"), 0)
        self.assertEqual(self.upstream.seen, [])

    def test_podman_down(self):
        self.upstream.close()
        os.unlink(self.upstream_path)
        self.assertEqual(raw(self.listen, b"GET /_ping HTTP/1.1\r\nHost: x\r\n\r\n"), 502)
        self.assertFalse(self.api.ping())


if __name__ == "__main__":
    unittest.main()
