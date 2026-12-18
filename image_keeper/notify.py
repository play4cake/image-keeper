"""Telegram messages, the outbox and alert state.

The outbox is shared with the host hook (host/image-keeper): when Telegram can't be reached at a
start, the hook leaves the message there and this service sends it later.
  KEEP_DIR/.outbox/<unix ns>-<pid>.msg   first line 0|1 (loud), then the ready HTML text
  KEEP_DIR/.alerts/<key>                 unix time when the alert was last sent (this service only)
"""

import glob
import html
import http.client
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("image-keeper")

OUTBOX_MAX = 50
OUTBOX_MAX_AGE = 2 * 24 * 3600


class Notifier:
    def __init__(self, cfg, clock=time.time):
        self.cfg = cfg
        self.clock = clock
        self.outbox = os.path.join(cfg.keep_dir, ".outbox")
        self.alerts = os.path.join(cfg.keep_dir, ".alerts")
        self.sent = 0
        self.failed = 0

    def t(self, en, ru):
        return ru if self.cfg.lang == "ru" else en

    def ready(self):
        return bool(self.cfg.tg_token and self.cfg.tg_chat)

    def footer(self):
        return "<i>" + html.escape(f"🖥 {self.cfg.host_label} · image-keeper", quote=False) + "</i>"

    def post(self, loud, text):
        """One try, at most 10 s. The token is only in the URL of this request, never in the logs."""
        fields = {
            "chat_id": self.cfg.tg_chat,
            "text": text,
            "parse_mode": "HTML",
            "disable_notification": "false" if loud else "true",
            "disable_web_page_preview": "true",
        }
        if self.cfg.tg_thread:
            fields["message_thread_id"] = self.cfg.tg_thread
        req = urllib.request.Request(
            f"{self.cfg.tg_api}/bot{self.cfg.tg_token}/sendMessage",
            data=urllib.parse.urlencode(fields).encode(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                ok = resp.status == 200
        except urllib.error.HTTPError as exc:
            exc.close()
            log.warning("Telegram did not take the message: HTTP %s (401 = wrong token, 400 = wrong chat)", exc.code)
            ok = False
        except (OSError, ValueError, http.client.HTTPException) as exc:
            log.warning("Telegram can't be reached: %s", exc.__class__.__name__)
            ok = False
        if ok:
            self.sent += 1
        else:
            self.failed += 1
        return ok

    def notify(self, loud, text):
        if not self.ready():
            return
        body = html.escape(text, quote=False) + "\n" + self.footer()
        if self.post(loud, body):
            return
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.clock()))
        self.queue(loud, body + "\n<i>⏳ " + self.t("sent late, it happened at", "отправлено позже, событие в") + f" {when}</i>")

    def queue(self, loud, body):
        try:
            os.makedirs(self.outbox, mode=0o700, exist_ok=True)
            if len(glob.glob(os.path.join(self.outbox, "*.msg"))) >= OUTBOX_MAX:
                log.warning("Telegram can't be reached and the outbox is full: message dropped")
                return
            path = os.path.join(self.outbox, f"{time.time_ns()}-{os.getpid()}.msg")
            with open(path, "w", encoding="utf-8") as f:
                f.write(("1" if loud else "0") + "\n" + body)
            log.info("Telegram can't be reached: the message waits in the outbox")
        except OSError as exc:
            log.warning("could not keep the message in the outbox: %s", exc)

    def waiting(self):
        return len(glob.glob(os.path.join(self.outbox, "*.msg")))

    def flush(self):
        if not self.ready():
            return
        for path in sorted(glob.glob(os.path.join(self.outbox, "*.msg"))):
            try:
                if self.clock() - os.path.getmtime(path) > OUTBOX_MAX_AGE:
                    os.remove(path)
                    continue
                with open(path, encoding="utf-8") as f:
                    loud, _, body = f.read().partition("\n")
            except OSError:
                continue
            if not self.post(loud.strip() == "1", body):
                return  # still offline: next time
            try:
                os.remove(path)
            except OSError:
                pass

    # --- alerts: loud once, again every ALERT_REPEAT_HOURS while still true, quiet when over ---------
    def _alert_file(self, key):
        return os.path.join(self.alerts, key)

    def active(self):
        return len(glob.glob(os.path.join(self.alerts, "*")))

    def raise_alert(self, key, text):
        path = self._alert_file(key)
        now = int(self.clock())
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    last = int(f.read().strip() or 0)
            except (OSError, ValueError):
                last = 0
            repeat = self.cfg.alert_repeat_hours * 3600
            if not repeat or now - last < repeat:
                return
        try:
            os.makedirs(self.alerts, mode=0o700, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(str(now))
        except OSError as exc:
            log.warning("could not write the alert state: %s", exc)
        self.notify(True, text)

    def resolve(self, key, text):
        path = self._alert_file(key)
        if not os.path.exists(path):
            return
        try:
            os.remove(path)
        except OSError:
            return
        self.notify(False, text)

    def forget(self, keep_keys):
        """Drop the state of save-/lost-/clash- alerts whose image no unit uses any more (silently).
        start-* files are from an early build of the host hook, which now keeps its state on the host."""
        paths = []
        for prefix in ("save-", "lost-", "clash-", "start-"):
            paths += glob.glob(os.path.join(self.alerts, prefix + "*"))
        for path in paths:
            prefix, _, key = os.path.basename(path).partition("-")
            if prefix == "start" or key not in keep_keys:
                try:
                    os.remove(path)
                except OSError:
                    pass
