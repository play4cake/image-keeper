"""EN: Usage: python -m image_keeper run | once | healthcheck | send-test | proxy | proxy-check | version
RU: Запуск: python -m image_keeper run | once | healthcheck | send-test | proxy | proxy-check | version
"""

import logging
import logging.handlers
import os
import signal
import sys
import threading
import time
import urllib.request

from . import __version__
from .config import load
from .keeper import Keeper
from .notify import Notifier
from .podman import Api
from .proxy import serve as proxy_serve
from .web import serve

log = logging.getLogger("image-keeper")

USAGE = """usage: python -m image_keeper <command>
  run           the service: a pass every POLL_SECONDS, /health and /metrics on STATUS_PORT
  once          one pass, then a short report
  healthcheck   exit 0 if the running service is healthy (for HEALTHCHECK)
  send-test     a test message to Telegram
  proxy         the read-only proxy to the Podman socket (its own container): PODMAN_SOCKET -> PROXY_SOCKET
  proxy-check   exit 0 if the proxy and Podman behind it answer (for HEALTHCHECK of the proxy)
  version"""


class Quiet(logging.Filter):
    """EN: The same line again within an hour is dropped, so a problem that lasts does not flood the log.
    RU: Такая же строка в течение часа отбрасывается, чтобы затянувшаяся проблема не заливала журнал.
    """

    def __init__(self, window=3600):
        super().__init__()
        self.window = window
        self.seen = {}

    def filter(self, record):
        text = record.getMessage()
        now = time.monotonic()
        last = self.seen.get(text)
        if last is not None and now - last < self.window:
            return False
        if len(self.seen) > 1000:
            self.seen.clear()
        self.seen[text] = now
        return True


def setup_logging(cfg, to_file=True):
    log.setLevel(logging.INFO)
    log.handlers.clear()
    log.propagate = False
    quiet = Quiet()
    out = logging.StreamHandler(sys.stdout)
    out.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    out.addFilter(quiet)
    log.addHandler(out)
    if to_file and cfg.log_file_kb:
        try:
            os.makedirs(os.path.join(cfg.keep_dir, "logs"), mode=0o700, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                os.path.join(cfg.keep_dir, "logs", "image-keeper.log"),
                maxBytes=cfg.log_file_kb * 1024, backupCount=cfg.log_files, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            fh.addFilter(quiet)
            log.addHandler(fh)
        except OSError as exc:
            log.warning("no log file: %s", exc)


def run(cfg):
    notifier = Notifier(cfg)
    keeper = Keeper(cfg, Api(cfg.api_url, save_timeout=cfg.save_timeout), notifier)
    stop = threading.Event()

    def on_signal(signum, _frame):
        log.info("stopping (signal %s)", signum)
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    serve(cfg.port, keeper, __version__)
    log.info("image-keeper %s: copies in %s, units in %s, API %s, a pass every %s s, Telegram %s",
             __version__, cfg.keep_dir, cfg.quadlet_dir, cfg.api_url, cfg.poll_seconds,
             ("via the gateway " + cfg.tv_url if notifier.visor_ready() else "on") if notifier.ready() else "off")
    while not stop.is_set():
        try:
            keeper.run_once()
        # EN: a bug must not stop the service; it is logged and the next pass comes
        # RU: ошибка в коде не должна останавливать сервис: она пишется в журнал, и будет следующий проход
        except Exception:
            log.exception("the pass failed")
        stop.wait(cfg.poll_seconds)
    return 0


def once(cfg):
    keeper = Keeper(cfg, Api(cfg.api_url, save_timeout=cfg.save_timeout), Notifier(cfg))
    ok = keeper.run_once()
    for image, s in sorted(keeper.images.items()):
        state = "up to date" if s["up_to_date"] else ("copy only" if s["has_copy"] else "NOT PROTECTED")
        print(f"{image:48} {'present' if s['present'] else 'MISSING':8} {state}")
    return 0 if ok else 1


def healthcheck(cfg):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cfg.port}/health", timeout=5) as resp:
            return 0 if resp.status == 200 else 1
    except Exception:
        return 1


def proxy(cfg):
    server = proxy_serve(cfg.proxy_socket, cfg.podman_socket, cfg.save_timeout)

    def on_signal(signum, _frame):
        log.info("stopping (signal %s)", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log.info("image-keeper proxy %s: %s -> %s, images only", __version__, cfg.proxy_socket, cfg.podman_socket)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        try:
            os.unlink(cfg.proxy_socket)
        except OSError:
            pass
    return 0


def proxy_check(cfg):
    return 0 if Api("unix://" + cfg.proxy_socket, timeout=5).ping() else 1


def send_test(cfg):
    n = Notifier(cfg)
    if not n.ready():
        print("Telegram is not set up: TG_BOT_TOKEN and TG_CHAT_ID (or TV_URL and TV_TOKEN) are empty", file=sys.stderr)
        return 1
    text = n.t("✅ image-keeper works, its messages will come here.",
               "✅ image-keeper работает, его сообщения будут приходить сюда.")
    if n.post(True, text + "\n" + n.footer()):
        print("sent")
        return 0
    print("Telegram did not take the message: check the token, the chat ID and the network", file=sys.stderr)
    return 1


def main(argv):
    command = argv[1] if len(argv) > 1 else "run"
    if command in ("version", "--version"):
        print(f"image-keeper {__version__}")
        return 0
    if command in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    cfg = load()
    if command == "healthcheck":
        return healthcheck(cfg)
    if command == "proxy-check":
        return proxy_check(cfg)
    setup_logging(cfg, to_file=command == "run")
    if command == "run":
        return run(cfg)
    if command == "once":
        return once(cfg)
    if command == "send-test":
        return send_test(cfg)
    if command == "proxy":
        return proxy(cfg)
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
