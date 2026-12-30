"""EN: The container part against a fake Podman API and a fake Bot API. Needs the zstd program.
RU: Часть в контейнере с поддельным Podman API и поддельным Bot API. Нужна программа zstd.
"""

import glob
import http.server
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.parse
import urllib.request

from image_keeper import __version__
from image_keeper.config import load
from image_keeper.keeper import Keeper, copy_name, image_of, lookup_name
from image_keeper.notify import Notifier
from image_keeper.podman import Api
from image_keeper.web import serve

# EN: The warnings the service logs on purpose here would look like real errors in the output of the image build.
# RU: Предупреждения, которые сервис здесь пишет нарочно, выглядели бы в выводе сборки образа как настоящие ошибки.
logging.getLogger("image-keeper").addHandler(logging.NullHandler())


class FakePodman:
    """EN: GET /images/json and GET /images/{name}/get, like the Docker-compatible API of Podman.
    RU: GET /images/json и GET /images/{name}/get, как в Docker-совместимом API Podman.
    """

    def __init__(self):
        self.images = {}          # tag -> id · тег -> id
        self.exports = []         # names asked for · запрошенные имена
        # EN: HTTP code to answer exports with, 0 = normal
        # RU: код HTTP в ответ на выгрузку, 0 = как обычно
        self.fail_export = 0
        self.down = False
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if fake.down:
                    self.send_response(503)
                    self.end_headers()
                    return
                path = urllib.parse.unquote(self.path)
                if path == "/images/json":
                    by_id = {}
                    for tag, image_id in fake.images.items():
                        by_id.setdefault(image_id, []).append(tag)
                    body = json.dumps([{"Id": "sha256:" + i, "RepoTags": t} for i, t in by_id.items()]).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                # EN: Plain string checks instead of a regex: no backtracking on long paths (CodeQL py/polynomial-redos).
                # RU: Простые проверки строк вместо регулярного выражения: нет перебора на длинных путях (CodeQL py/polynomial-redos).
                prefix, suffix = "/images/", "/get"
                if path.startswith(prefix) and path.endswith(suffix) and len(path) > len(prefix) + len(suffix):
                    name = path[len(prefix):-len(suffix)]
                    fake.exports.append(name)
                    if fake.fail_export or name not in fake.images:
                        self.send_response(fake.fail_export or 404)
                        self.end_headers()
                        return
                    body = f"ARCHIVE {name} {fake.images[name]}\n".encode() * 1000
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeTelegram:
    def __init__(self):
        self.messages = []        # (loud, text) · (громко, текст)
        self.down = False
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                if fake.down:
                    self.send_response(502)
                    self.end_headers()
                    return
                form = urllib.parse.parse_qs(body)
                fake.messages.append((form.get("disable_notification", ["true"])[0] == "false",
                                      form.get("text", [""])[0]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def texts(self):
        return "\n".join(t for _, t in self.messages)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.keep = os.path.join(self.tmp, "keep")
        self.units = os.path.join(self.tmp, "units")
        os.makedirs(self.units)
        self.podman = FakePodman()
        self.tg = FakeTelegram()
        self.env = {
            "KEEP_DIR": self.keep, "QUADLET_DIR": self.units, "PODMAN_API": self.podman.url,
            "TG_BOT_TOKEN": "1:test", "TG_CHAT_ID": "1", "TG_API_URL": self.tg.url,
            "HOST_LABEL": "test-host", "MIN_FREE_MB": "0", "API_ALERT_MINUTES": "0",
        }
        self.now = time.time()
        self.make()

    def tearDown(self):
        self.podman.close()
        self.tg.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self, **extra):
        env = dict(self.env)
        env.update({k: str(v) for k, v in extra.items()})
        self.cfg = load(env)
        self.notifier = Notifier(self.cfg, clock=lambda: self.now)
        self.keeper = Keeper(self.cfg, Api(self.cfg.api_url, timeout=5), self.notifier, clock=lambda: self.now)

    def unit(self, name, image):
        path = os.path.join(self.units, name + ".container")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"[Unit]\nDescription=test\n\n[Container]\nImage={image}\n")

    def copy(self, image):
        return os.path.join(self.keep, copy_name(image))

    def copy_id(self, image):
        with open(self.copy(image) + ".id", encoding="utf-8") as f:
            return f.read().strip()


class TestParsing(unittest.TestCase):
    def test_names(self):
        self.assertEqual(copy_name("localhost/web-app:1.2.0"), "localhost_web-app_1.2.0")
        self.assertEqual(lookup_name("localhost/web"), "localhost/web:latest")
        self.assertEqual(lookup_name("localhost/web:2"), "localhost/web:2")
        self.assertEqual(lookup_name("registry:5000/web"), "registry:5000/web:latest")
        self.assertEqual(lookup_name("localhost/web@sha256:abc"), "localhost/web@sha256:abc")

    def test_image_line_forms(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "a.container")
            with open(path, "w", encoding="utf-8") as f:
                f.write('[Container]\n  Image = "localhost/a:1"  \n')
            self.assertEqual(image_of(path), "localhost/a:1")
            with open(path, "w", encoding="utf-8") as f:
                f.write("[Container]\nImage=localhost/a:1\nImage=localhost/a:2\n")
            self.assertEqual(image_of(path), "localhost/a:2")
            with open(path, "w", encoding="utf-8") as f:
                f.write("[Container]\nImage='localhost/a:3'\n")
            self.assertEqual(image_of(path), "localhost/a:3")
        finally:
            shutil.rmtree(tmp)

    def test_config_quotes_and_bad_values(self):
        cfg = load({"HOST_LABEL": "'my host'", "POLL_SECONDS": "x", "KEEP_REGEX": "(", "UI_LANG": "RU"})
        self.assertEqual(cfg.host_label, "my host")
        self.assertEqual(cfg.poll_seconds, 60)
        self.assertEqual(cfg.keep_regex.pattern, "^localhost/")
        self.assertEqual(cfg.lang, "ru")


class TestSave(Base):
    def test_copies_only_local_images_of_rootful_units(self):
        self.podman.images = {"localhost/web:1": "w1", "docker.io/library/nginx:1": "n1",
                              "localhost/deep:1": "d1", "localhost/rootless:1": "r1", "localhost/plain:latest": "p1"}
        self.unit("web", "localhost/web:1")
        self.unit("proxy", "docker.io/library/nginx:1")
        self.unit("sub/deep", "localhost/deep:1")
        self.unit("users/1000/rootless", "localhost/rootless:1")
        self.unit("plain", "localhost/plain")
        self.unit("built", "web.build")
        self.assertTrue(self.keeper.run_once())
        for image in ("localhost/web:1", "localhost/deep:1", "localhost/plain"):
            self.assertTrue(os.path.isfile(self.copy(image) + ".tar.zst"), image)
        self.assertFalse(os.path.exists(self.copy("docker.io/library/nginx:1") + ".tar.zst"))
        self.assertFalse(os.path.exists(self.copy("localhost/rootless:1") + ".tar.zst"))
        self.assertEqual(self.copy_id("localhost/web:1"), "w1")
        self.assertEqual(self.tg.messages, [])
        # EN: the copy is the exported archive, compressed with zstd
        # RU: копия - это выгруженный архив, сжатый zstd
        raw = subprocess.run(["zstd", "-dc", self.copy("localhost/web:1") + ".tar.zst"], capture_output=True, check=True).stdout
        self.assertEqual(raw, b"ARCHIVE localhost/web:1 w1\n" * 1000)

    def test_images_pinned_by_digest_are_left_alone(self):
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.unit("pinned", "localhost/web@sha256:" + "a" * 64)
        self.assertTrue(self.keeper.run_once())
        self.assertEqual(sorted(self.keeper.images), ["localhost/web:1"])
        self.assertEqual(self.tg.messages, [])

    def test_two_images_with_one_copy_name(self):
        self.podman.images = {"localhost/a/b:1": "ab", "localhost/a_b:1": "a_b"}
        self.unit("one", "localhost/a/b:1")
        self.unit("two", "localhost/a_b:1")
        self.keeper.run_once()
        self.keeper.run_once()
        # EN: the first one keeps the file
        # RU: файл остаётся за первым
        self.assertEqual(self.copy_id("localhost/a/b:1"), "ab")
        # EN: and the other does not overwrite it
        # RU: а второй его не перезаписывает
        self.assertEqual(self.podman.exports, ["localhost/a/b:1"])
        self.assertFalse(self.keeper.images["localhost/a_b:1"]["up_to_date"])
        self.assertEqual(len(self.tg.messages), 1)
        self.assertIn("would share one copy file", self.tg.texts())
        os.remove(os.path.join(self.units, "two.container"))
        self.keeper.run_once()
        self.assertIn("belongs to one image again", self.tg.messages[-1][1])

    def test_only_changed_images_are_saved_again(self):
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.keeper.run_once()
        self.keeper.run_once()
        self.assertEqual(self.podman.exports, ["localhost/web:1"])
        self.podman.images = {"localhost/web:1": "w2"}
        self.keeper.run_once()
        self.assertEqual(len(self.podman.exports), 2)
        self.assertEqual(self.copy_id("localhost/web:1"), "w2")

    def test_copies_of_the_old_host_script_are_taken_as_they_are(self):
        os.makedirs(self.keep)
        with open(self.copy("localhost/web:1") + ".tar.zst", "wb") as f:
            f.write(b"old")
        with open(self.copy("localhost/web:1") + ".id", "w", encoding="utf-8") as f:
            f.write("w1\n")
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.keeper.run_once()
        self.assertEqual(self.podman.exports, [])

    def test_failed_save_alerts_once_then_all_clear(self):
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.podman.fail_export = 500
        self.keeper.run_once()
        self.keeper.run_once()
        self.assertEqual(len(self.tg.messages), 1)
        loud, text = self.tg.messages[0]
        self.assertTrue(loud)
        self.assertIn("⚠️ Could not save a copy of localhost/web:1", text)
        self.assertIn("test-host · image-keeper", text)
        self.assertFalse(os.path.exists(self.copy("localhost/web:1") + ".tar.zst"))
        self.assertEqual([p for p in os.listdir(self.keep) if ".tmp" in p], [])
        self.podman.fail_export = 0
        self.keeper.run_once()
        self.assertIn("✅ The copy of localhost/web:1 is saved again", self.tg.texts())
        self.assertFalse(self.tg.messages[-1][0])

    def test_alert_is_repeated_after_alert_repeat_hours(self):
        self.make(ALERT_REPEAT_HOURS=1)
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.podman.fail_export = 500
        self.keeper.run_once()
        self.now += 1800
        self.keeper.run_once()
        self.now += 1801
        self.keeper.run_once()
        self.assertEqual(self.tg.texts().count("Could not save"), 2)

    def test_lost_image_without_copy(self):
        self.unit("lost", "localhost/lost:1")
        self.keeper.run_once()
        self.keeper.run_once()
        self.assertEqual(self.tg.texts().count("localhost/lost:1 is used by a unit"), 1)
        self.podman.images = {"localhost/lost:1": "l1"}
        self.keeper.run_once()
        self.assertIn("✅ localhost/lost:1 is back", self.tg.texts())

    def test_missing_image_with_a_copy_is_fine(self):
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.keeper.run_once()
        self.podman.images = {}
        self.keeper.run_once()
        self.assertEqual(self.tg.messages, [])
        self.assertIn('image_keeper_image_protected{image="localhost/web:1"} 1', self.keeper.metrics(__version__))
        self.assertIn('image_keeper_image_present{image="localhost/web:1"} 0', self.keeper.metrics(__version__))

    def test_low_disk_space(self):
        self.make(MIN_FREE_MB=10**9)
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.keeper.run_once()
        self.keeper.run_once()
        self.assertEqual(self.podman.exports, [])
        self.assertEqual(self.tg.texts().count("⚠️ Low disk space"), 1)
        self.make(MIN_FREE_MB=1)
        self.keeper.run_once()
        self.assertIn("✅ There is disk space again", self.tg.texts())
        self.assertEqual(self.copy_id("localhost/web:1"), "w1")

    def test_old_copies_go_but_not_when_no_units_are_found(self):
        self.podman.images = {"localhost/web:1": "w1", "localhost/api:1": "a1"}
        self.unit("web", "localhost/web:1")
        self.unit("api", "localhost/api:1")
        self.keeper.run_once()
        os.remove(os.path.join(self.units, "api.container"))
        self.keeper.run_once()
        self.assertFalse(os.path.exists(self.copy("localhost/api:1") + ".tar.zst"))
        self.assertFalse(os.path.exists(self.copy("localhost/api:1") + ".id"))
        os.remove(os.path.join(self.units, "web.container"))
        self.keeper.run_once()
        self.assertTrue(os.path.exists(self.copy("localhost/web:1") + ".tar.zst"))

    def test_copies_stay_while_a_file_that_named_them_cannot_be_read(self):
        self.podman.images = {"localhost/web:1": "w1", "localhost/api:1": "a1", "localhost/old:1": "o1"}
        for name in ("web", "api", "old"):
            self.unit(name, f"localhost/{name}:1")
        self.keeper.run_once()
        path = os.path.join(self.units, "api.container")
        os.remove(path)
        # EN: unreadable for root too, unlike chmod
        # RU: не читается и для root, в отличие от chmod
        os.symlink("/nonexistent/file", path)
        os.remove(os.path.join(self.units, "old.container"))
        for restarted in (False, True):
            if restarted:
                self.make()
            self.keeper.run_once()
            self.assertTrue(os.path.exists(self.copy("localhost/api:1") + ".tar.zst"))
            self.assertTrue(os.path.exists(self.copy("localhost/api:1") + ".id"))
            # EN: its own file is known and gone, the unreadable one has nothing to do with it
            # RU: его собственный файл известен и удалён, нечитаемый к нему не относится
            self.assertFalse(os.path.exists(self.copy("localhost/old:1") + ".tar.zst"))
        os.remove(path)
        self.keeper.run_once()
        self.assertFalse(os.path.exists(self.copy("localhost/api:1") + ".tar.zst"))
        self.assertTrue(os.path.exists(self.copy("localhost/web:1") + ".tar.zst"))

    def test_copies_stay_while_a_folder_cannot_be_listed(self):
        self.podman.images = {"localhost/web:1": "w1", "localhost/api:1": "a1"}
        self.unit("web", "localhost/web:1")
        self.unit("sub/api", "localhost/api:1")
        self.keeper.run_once()
        folder = os.path.join(self.units, "sub")
        real = os.scandir

        def scandir(path="."):
            if str(path) == folder:
                raise PermissionError(13, "Permission denied", folder)
            return real(path)

        with unittest.mock.patch("os.scandir", scandir):
            self.keeper.run_once()
            self.assertTrue(os.path.exists(self.copy("localhost/api:1") + ".tar.zst"))
        self.keeper.run_once()
        self.assertTrue(os.path.exists(self.copy("localhost/api:1") + ".tar.zst"))

    def test_copies_of_an_older_version_stay_while_something_cannot_be_read(self):
        self.podman.images = {"localhost/web:1": "w1", "localhost/api:1": "a1"}
        self.unit("web", "localhost/web:1")
        self.unit("api", "localhost/api:1")
        self.keeper.run_once()
        for content in (None, "{broken", "[]"):    # no record yet, or a damaged one · записи ещё нет или она повреждена
            record = os.path.join(self.keep, "sources.json")
            if os.path.exists(record):
                os.remove(record)
            if content is not None:
                with open(record, "w", encoding="utf-8") as f:
                    f.write(content)
            path = os.path.join(self.units, "api.container")
            os.remove(path)
            os.symlink("/nonexistent/file", path)
            self.make()
            self.keeper.run_once()
            self.assertTrue(os.path.exists(self.copy("localhost/api:1") + ".tar.zst"), content)

    def test_leftovers_of_a_killed_run_are_removed(self):
        os.makedirs(self.keep)
        leftover = self.copy("localhost/web:1") + ".tmp.tar.zst"
        with open(leftover, "w", encoding="utf-8") as f:
            f.write("half")
        self.keeper.run_once()
        self.assertFalse(os.path.exists(leftover))


class TestApiAndTelegram(Base):
    def test_api_down_alert_and_health(self):
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        self.assertFalse(self.keeper.healthy())
        self.keeper.run_once()
        self.assertTrue(self.keeper.healthy())
        self.podman.down = True
        self.assertFalse(self.keeper.run_once())
        self.assertFalse(self.keeper.healthy())
        self.assertIn("⚠️ image-keeper can't read the list of images", self.tg.texts())
        self.keeper.run_once()
        self.assertEqual(self.tg.texts().count("can't read the list of images"), 1)
        self.podman.down = False
        self.keeper.run_once()
        self.assertTrue(self.keeper.healthy())
        self.assertIn("✅ image-keeper reads the list of images again", self.tg.texts())

    def test_api_alert_waits_for_api_alert_minutes(self):
        self.make(API_ALERT_MINUTES=10)
        self.podman.down = True
        self.keeper.run_once()
        self.now += 300
        self.keeper.run_once()
        self.assertEqual(self.tg.messages, [])
        self.now += 301
        self.keeper.run_once()
        self.assertIn("can't read the list of images", self.tg.texts())

    def test_health_turns_bad_when_the_loop_is_stuck(self):
        self.keeper.run_once()
        self.assertTrue(self.keeper.healthy())
        self.now += self.cfg.poll_seconds * 3 + 61
        self.assertFalse(self.keeper.healthy())

    def test_outbox_waits_for_telegram_and_takes_messages_of_the_host_hook(self):
        self.tg.down = True
        self.unit("lost", "localhost/lost:1")
        self.keeper.run_once()
        self.assertEqual(self.notifier.waiting(), 1)
        os.makedirs(os.path.join(self.keep, ".outbox"), exist_ok=True)
        with open(os.path.join(self.keep, ".outbox", "1000000000000000000-1.msg"), "w", encoding="utf-8") as f:
            f.write("1\n♻️ web: from the hook")
        self.tg.down = False
        self.keeper.run_once()
        self.assertEqual(self.notifier.waiting(), 0)
        texts = [t for _, t in self.tg.messages]
        # EN: the older file goes first
        # RU: сначала уходит более старый файл
        self.assertEqual(texts[0], "♻️ web: from the hook")
        self.assertIn("⏳", texts[1])
        self.assertIn("localhost/lost:1 is used by a unit", texts[1])

    def test_old_outbox_messages_are_dropped(self):
        os.makedirs(os.path.join(self.keep, ".outbox"))
        path = os.path.join(self.keep, ".outbox", "1-1.msg")
        with open(path, "w", encoding="utf-8") as f:
            f.write("0\nold")
        os.utime(path, (self.now - 3 * 86400, self.now - 3 * 86400))
        self.keeper.run_once()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.tg.messages, [])

    def test_no_telegram_settings(self):
        self.make(TG_BOT_TOKEN="")
        self.unit("lost", "localhost/lost:1")
        self.keeper.run_once()
        self.assertEqual(self.tg.messages, [])
        self.assertEqual(self.notifier.waiting(), 0)

    def test_russian_and_html_escaping(self):
        self.make(UI_LANG="ru", HOST_LABEL="a <b> & c")
        self.unit("lost", "localhost/lost:1")
        self.keeper.run_once()
        text = self.tg.texts()
        self.assertIn("localhost/lost:1 нужен юниту", text)
        self.assertIn("a &lt;b&gt; &amp; c · image-keeper", text)


class FakeVisor:
    """EN: The alert gateway telegram-visord: POST /v1/send, answers with self.code.
    RU: Шлюз алертов telegram-visord: POST /v1/send, отвечает кодом self.code.
    """
    def __init__(self):
        self.got = []        # (authorization, json) · (авторизация, json)
        self.code = 200
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                fake.got.append((self.headers.get("Authorization"), json.loads(body)))
                self.send_response(fake.code)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TestVisor(Base):
    """EN: 1.1.0: messages through the alert gateway, Telegram straight only when it fails.
    RU: 1.1.0: сообщения через шлюз алертов, в Telegram напрямую только при его сбое.
    """
    def setUp(self):
        super().setUp()
        self.visor = FakeVisor()
        self.env.update({"TV_URL": self.visor.url + "/", "TV_TOKEN": "k1", "TV_FALLBACK_AFTER": "600"})
        self.make()
        self.unit("lost", "localhost/lost:1")

    def tearDown(self):
        self.visor.close()
        super().tearDown()

    def test_through_the_gateway_without_our_footer(self):
        self.keeper.run_once()
        self.assertEqual(self.tg.messages, [])
        auth, body = self.visor.got[0]
        self.assertEqual(auth, "Bearer k1")
        self.assertEqual((body["service"], body["level"], body["silent"]), ("image-keeper", "crit", False))
        self.assertIn("localhost/lost:1 is used by a unit", body["text"])
        self.assertNotIn("· image-keeper</i>", body["text"])

    def test_wrong_key_goes_straight(self):
        self.visor.code = 401
        self.keeper.run_once()
        self.assertIn("localhost/lost:1 is used by a unit", self.tg.texts())
        self.assertIn("test-host · image-keeper", self.tg.texts())
        self.assertNotIn("past the gateway", self.tg.texts())

    def test_refused_message_is_dropped(self):
        self.visor.code = 400
        self.keeper.run_once()
        self.assertEqual((self.tg.messages, self.notifier.waiting()), ([], 0))

    def test_gateway_down_outbox_then_straight_after_the_fallback(self):
        self.visor.code = 503
        self.keeper.run_once()
        self.assertEqual((self.tg.messages, self.notifier.waiting()), ([], 1))
        path = glob.glob(os.path.join(self.keep, ".outbox", "*.msg"))[0]
        os.utime(path, (self.now - 100, self.now - 100))
        self.notifier.flush()
        # EN: waits for the gateway a while
        # RU: какое-то время ждёт шлюз
        self.assertEqual(self.notifier.waiting(), 1)
        os.utime(path, (self.now - 700, self.now - 700))
        self.notifier.flush()
        self.assertEqual(self.notifier.waiting(), 0)
        self.assertIn("⚠️ past the gateway: down for 11 min", self.tg.texts())

    def test_gateway_only_without_a_bot(self):
        self.make(TG_BOT_TOKEN="")
        self.assertTrue(self.notifier.ready())
        self.keeper.run_once()
        self.assertEqual(len(self.visor.got), 1)
        # EN: no bot to fall back to: dropped, not kept
        # RU: запасного бота нет: удаляется, а не хранится
        self.visor.code = 401
        self.notifier.notify(True, "x")
        self.assertEqual((self.tg.messages, self.notifier.waiting()), ([], 0))

    def test_outbox_of_the_hook_goes_through_the_gateway(self):
        os.makedirs(os.path.join(self.keep, ".outbox"), exist_ok=True)
        with open(os.path.join(self.keep, ".outbox", "1-1.msg"), "w", encoding="utf-8") as f:
            f.write("0\n♻️ web: from the hook\n<i>🖥 test-host · image-keeper</i>")
        self.notifier.flush()
        body = self.visor.got[0][1]
        self.assertEqual((body["text"], body["level"], body["silent"]), ("♻️ web: from the hook", "info", True))


class TestHttp(Base):
    def test_health_and_metrics_endpoints(self):
        self.podman.images = {"localhost/web:1": "w1"}
        self.unit("web", "localhost/web:1")
        server = serve(0, self.keeper, __version__, host="127.0.0.1")
        port = server.server_address[1]
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5)
            self.assertEqual(ctx.exception.code, 503)
            ctx.exception.close()
            self.keeper.run_once()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as resp:
                body = resp.read().decode()
            self.assertIn("image_keeper_up 1", body)
            self.assertIn("image_keeper_images 1", body)
            self.assertIn('image_keeper_image_protected{image="localhost/web:1"} 1', body)
            self.assertIn("image_keeper_saves_total 1", body)
            self.assertIn(f'image_keeper_info{{version="{__version__}"}} 1', body)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
