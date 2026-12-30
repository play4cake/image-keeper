"""EN: A read-only proxy to the Podman API, for the image-keeper container only.

  It runs in its own container with no network at all and listens on a unix socket in a volume that
  only image-keeper mounts, so nothing on the host network can reach it. It passes on only the requests
  image-keeper makes, with or without a /v1.41/ style version prefix:

    GET /_ping, GET /version     the healthcheck of the proxy
    GET /images/json             every image with its ID and tags
    GET /images/<name>/get       "docker save" of one image

  Everything else gets 403 and never reaches Podman. The request that goes to Podman is built anew from
  the checked path; the client's own headers are dropped, so nothing else can be smuggled through.
RU: Прокси к Podman API только для чтения, только для контейнера image-keeper.

  Работает в своём контейнере совсем без сети и слушает unix-сокет в томе, который
  подключает только image-keeper, поэтому из сети хоста до него не достучаться. Пропускает только запросы,
  которые делает image-keeper, с префиксом версии вида /v1.41/ или без него:

    GET /_ping, GET /version     проверка здоровья прокси
    GET /images/json             все образы с их ID и тегами
    GET /images/<name>/get       "docker save" одного образа

  Всё остальное получает 403 и не доходит до Podman. Запрос к Podman строится заново из
  проверенного пути; заголовки клиента отбрасываются, поэтому ничего лишнего протащить нельзя.
"""

import logging
import os
import re
import socket
import socketserver
import threading

log = logging.getLogger("image-keeper")

MAX_HEAD = 8192          # request line and headers · строка запроса и заголовки
# EN: requests at the same time; more are closed at once
# RU: запросов одновременно; лишние сразу закрываются
MAX_CLIENTS = 8
CLIENT_TIMEOUT = 10      # to send the request · на отправку запроса

_PREFIX = r"(?:/v[0-9]{1,2}(?:\.[0-9]{1,3}){0,2})?"
_NAME = r"[A-Za-z0-9][A-Za-z0-9._:@/-]*"
_ALLOWED = re.compile(rf"^{_PREFIX}/(?:_ping|version|images/json|images/{_NAME}/get)$")


def allowed(path):
    """EN: Only the four requests above, no query string, no "." or ".." parts, no empty parts.
    RU: Только четыре запроса выше, без строки параметров, без частей "." и "..", без пустых частей.
    """
    return bool(_ALLOWED.match(path)) and "/." not in path and "//" not in path


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        conn = self.request
        conn.settimeout(CLIENT_TIMEOUT)
        try:
            head = self._read_head(conn)
        except (OSError, ValueError):
            return
        line, _, rest = head.partition(b"\r\n")
        parts = line.split(b" ")
        ok = len(parts) == 3 and parts[0] == b"GET" and parts[2] in (b"HTTP/1.0", b"HTTP/1.1")
        path = parts[1].decode("ascii", "replace") if len(parts) == 3 else ""
        for header in rest.split(b"\r\n") if ok else []:
            name, _, value = header.partition(b":")
            name = name.strip().lower()
            if name == b"transfer-encoding" or (name == b"content-length" and value.strip() not in (b"", b"0")):
                ok = False          # a GET with a body: not from image-keeper · GET с телом: это не image-keeper
        if not ok or not allowed(path):
            log.warning("refused: %s", line[:120].decode("ascii", "replace"))
            self._reply(conn, 403, "Forbidden", "refused by the image-keeper proxy: images only\n")
            return
        self._forward(conn, path)

    @staticmethod
    def _read_head(conn):
        data = b""
        while b"\r\n\r\n" not in data:
            if len(data) > MAX_HEAD:
                raise ValueError("request head too long")
            chunk = conn.recv(4096)
            if not chunk:
                raise ValueError("closed before the end of the request")
            data += chunk
        return data.split(b"\r\n\r\n", 1)[0]

    @staticmethod
    def _reply(conn, code, reason, text):
        body = text.encode()
        try:
            conn.sendall(b"HTTP/1.1 %d %s\r\nContent-Type: text/plain\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                         % (code, reason.encode(), len(body)) + body)
        except OSError:
            pass

    def _forward(self, conn, path):
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # EN: "save" of a big image says nothing until the whole archive is ready: wait long
        # RU: "save" большого образа молчит, пока не готов весь архив: ждём долго
        up.settimeout(self.server.upstream_timeout)
        sent = False
        try:
            up.connect(self.server.upstream)
            up.sendall(f"GET {path} HTTP/1.1\r\nHost: podman\r\nConnection: close\r\n\r\n".encode("ascii"))
            conn.settimeout(self.server.upstream_timeout)
            while True:
                data = up.recv(1 << 20)
                if not data:
                    break
                conn.sendall(data)
                sent = True
        except OSError as exc:
            if not sent:
                log.warning("Podman API %s: %s", self.server.upstream, exc.__class__.__name__)
                self._reply(conn, 502, "Bad Gateway", "the Podman API did not answer\n")
        finally:
            up.close()


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, listen, upstream, upstream_timeout):
        self.upstream = upstream
        self.upstream_timeout = upstream_timeout
        self.slots = threading.BoundedSemaphore(MAX_CLIENTS)
        super().__init__(listen, _Handler)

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


def serve(listen, upstream, upstream_timeout=1800):
    """EN: Bind the socket (only root can open it) and return the server; serve_forever() runs it.
    RU: Открыть сокет (доступен только root) и вернуть сервер; запускает его serve_forever().
    """
    try:
        os.unlink(listen)               # left from the last run · остался от прошлого запуска
    except FileNotFoundError:
        pass
    old = os.umask(0o177)
    try:
        server = _Server(listen, upstream, upstream_timeout)
    finally:
        os.umask(old)
    os.chmod(listen, 0o600)
    return server
