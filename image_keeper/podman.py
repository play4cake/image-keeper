"""EN: The Docker-compatible API of Podman, read only: the list of images and "docker save" of one image.

  Two GET requests are all we need, so the image-keeper proxy (proxy.py) passes on nothing else:
    GET /images/json         every image with its ID and tags
    GET /images/{name}/get   a docker-archive tar of the image, with its tag inside
RU: Docker-совместимый API Podman, только чтение: список образов и "docker save" одного образа.

  Нужны всего два запроса GET, поэтому прокси image-keeper (proxy.py) не пропускает ничего другого:
    GET /images/json         все образы с их ID и тегами
    GET /images/{name}/get   tar образа в формате docker-archive, с тегом внутри
"""

import http.client
import json
import socket
import urllib.parse

CHUNK = 1024 * 1024


class ApiError(Exception):
    pass


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


class Api:
    """EN: url: unix:///proxy/podman.sock (the image-keeper proxy) or http://host:port.

      timeout: for the list of images; save_timeout: for "save", which says nothing until the whole
      archive of the image is ready (minutes for a big one).
    RU: url: unix:///proxy/podman.sock (прокси image-keeper) или http://host:port.

      timeout: для списка образов; save_timeout: для "save", который молчит, пока не готов весь
      архив образа (для большого - минуты).
    """

    def __init__(self, url, timeout=60, save_timeout=None):
        self.url = url
        self.timeout = timeout
        self.save_timeout = save_timeout or timeout
        parsed = urllib.parse.urlsplit(url)
        self._scheme = parsed.scheme
        if parsed.scheme == "unix":
            self._path = parsed.path
        elif parsed.scheme == "http":
            self._host = parsed.hostname or "localhost"
            self._port = parsed.port or 80
        else:
            raise ValueError("PODMAN_API must start with http:// or unix://")

    def _connection(self, timeout):
        if self._scheme == "unix":
            return _UnixConnection(self._path, timeout)
        return http.client.HTTPConnection(self._host, self._port, timeout=timeout)

    def _get(self, path, timeout=None):
        conn = self._connection(timeout or self.timeout)
        try:
            conn.request("GET", path, headers={"Accept": "*/*"})
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise ApiError(f"Podman API {self.url} can't be reached: {exc.__class__.__name__}: {exc}") from None
        if resp.status != 200:
            body = resp.read(300).decode("utf-8", "replace").strip()
            conn.close()
            raise ApiError(f"Podman API: GET {path.split('?')[0]} -> HTTP {resp.status} {body}")
        return conn, resp

    def ping(self):
        """EN: True if the API answers /_ping (through the proxy: the proxy and Podman both work).
        RU: True, если API отвечает на /_ping (через прокси: работают и прокси, и Podman).
        """
        try:
            conn, resp = self._get("/_ping")
        except ApiError:
            return False
        try:
            return resp.read(64).strip() == b"OK"
        except (OSError, http.client.HTTPException):
            return False
        finally:
            conn.close()

    def images(self):
        """EN: {tag: image ID without "sha256:"} for every tagged image.
        RU: {тег: ID образа без "sha256:"} для каждого образа с тегом.
        """
        conn, resp = self._get("/images/json")
        try:
            data = json.loads(resp.read().decode("utf-8"))
        except (ValueError, OSError, http.client.HTTPException) as exc:
            raise ApiError(f"Podman API: a broken list of images ({exc.__class__.__name__})") from None
        finally:
            conn.close()
        tags = {}
        for image in data if isinstance(data, list) else []:
            image_id = str(image.get("Id") or image.get("ID") or "")
            if image_id.startswith("sha256:"):
                image_id = image_id[len("sha256:"):]
            for tag in image.get("RepoTags") or []:
                if tag and tag != "<none>:<none>":
                    tags[tag] = image_id
        return tags

    def export(self, name, out, beat=None):
        """EN: Write "docker save" of one image to the file object out; returns the number of bytes.
        RU: Записать "docker save" одного образа в файловый объект out; возвращает число байт.
        """
        quoted = urllib.parse.quote(name, safe="/:@")
        conn, resp = self._get(f"/images/{quoted}/get", timeout=self.save_timeout)
        total = 0
        try:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                total += len(chunk)
                if beat:
                    beat()
        except (OSError, http.client.HTTPException) as exc:
            raise ApiError(f"Podman API: the download of {name} broke off ({exc.__class__.__name__})") from None
        finally:
            conn.close()
        if total == 0:
            raise ApiError(f"Podman API: an empty archive for {name}")
        return total
