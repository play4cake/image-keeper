"""EN: Telegram messages, the outbox and alert state.

  The outbox is shared with the host hook (host/image-keeper): when Telegram can't be reached at a
  start, the hook leaves the message there and this service sends it later.
    KEEP_DIR/.outbox/<unix ns>-<pid>.msg   first line 0|1 (loud), then the ready HTML text
    KEEP_DIR/.alerts/<key>                 unix time when the alert was last sent (this service only)

  1.1.0: with TV_URL and TV_TOKEN set, messages go to the alert gateway (telegram-visord, POST /v1/send);
  the gateway signs them «image-keeper · host» and picks the bot. A gateway that refuses the key -> straight
  to Telegram; a gateway that can't be reached -> the outbox, and after TV_FALLBACK_AFTER s straight to Telegram.
RU: Сообщения Telegram, папка outbox и состояние алертов.

  Папка outbox общая с хуком на хосте (host/image-keeper): когда при запуске Telegram недоступен,
  хук оставляет сообщение там, а этот сервис отправляет его позже.
    KEEP_DIR/.outbox/<unix нс>-<pid>.msg   первая строка 0|1 (громко), затем готовый текст HTML
    KEEP_DIR/.alerts/<ключ>                unix-время последней отправки алерта (только этот сервис)

  1.1.0: если заданы TV_URL и TV_TOKEN, сообщения идут в шлюз алертов (telegram-visord, POST /v1/send);
  шлюз подписывает их «image-keeper · хост» и сам выбирает бота. Шлюз не принял ключ -> напрямую
  в Telegram; шлюз недоступен -> в outbox, а через TV_FALLBACK_AFTER с напрямую в Telegram.
"""

import glob
import html
import http.client
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("image-keeper")

OUTBOX_MAX = 50
OUTBOX_MAX_AGE = 2 * 24 * 3600
# EN: our own signature (also the one of the host hook): the gateway puts its own
# RU: наша подпись (и подпись хука на хосте): шлюз ставит свою
FOOTER_RE = re.compile(r"\n?<i>🖥 [^<\n]* · image-keeper</i>")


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
        return self.direct_ready() or self.visor_ready()

    def direct_ready(self):
        return bool(self.cfg.tg_token and self.cfg.tg_chat)

    def visor_ready(self):
        return bool(self.cfg.tv_url and self.cfg.tv_token)

    def footer(self):
        return "<i>" + html.escape(f"🖥 {self.cfg.host_label} · image-keeper", quote=False) + "</i>"

    def visor_post(self, loud, text):
        """EN: One try at the gateway, at most 10 s: the HTTP code, 0 = no answer.
        RU: Одна попытка через шлюз, не дольше 10 с: код HTTP, 0 = нет ответа.
        """
        body = {"service": "image-keeper", "text": FOOTER_RE.sub("", text).strip() or "-",
                "level": "crit" if loud else "info", "silent": not loud}
        req = urllib.request.Request(
            self.cfg.tv_url + "/v1/send",
            data=json.dumps(body, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.cfg.tv_token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code
        except (OSError, ValueError, http.client.HTTPException):
            return 0

    def post(self, loud, text, age=0.0):
        """EN: Gateway first when it is set up (see the module doc), then Telegram. age: seconds the message waited.
        RU: Сначала шлюз, если он настроен (см. описание модуля), затем Telegram. age: сколько секунд сообщение ждало.
        """
        if self.visor_ready():
            code = self.visor_post(loud, text)
            if 200 <= code < 300:
                self.sent += 1
                return True
            if code in (400, 413):
                log.warning("the alert gateway refused the message: HTTP %s, message dropped", code)
                self.failed += 1
                return True   # sending it again won't help · повторная отправка не поможет
            if code in (401, 403):
                log.warning("the alert gateway did not take the key TV_TOKEN (HTTP %s): straight to Telegram", code)
            elif age < self.cfg.tv_fallback or not self.direct_ready():
                log.warning("the alert gateway can't be reached (HTTP %s)", code or "no answer")
                self.failed += 1
                return False
            else:
                text += "\n<i>⚠️ " + self.t("past the gateway: down for", "мимо шлюза: недоступен") + \
                    f" {int(age // 60)} " + self.t("min", "мин") + "</i>"
            if not self.direct_ready():
                self.failed += 1
                # EN: no bot to send it straight: nothing to wait for
                # RU: нет бота для отправки напрямую: ждать нечего
                return True
        return self.direct_post(loud, text)

    def direct_post(self, loud, text):
        """EN: One try, at most 10 s. The token is only in the URL of this request, never in the logs.
        RU: Одна попытка, не дольше 10 с. Токен есть только в URL этого запроса и никогда не попадает в журнал.
        """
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
            if not self.post(loud.strip() == "1", body, age=self.clock() - os.path.getmtime(path)):
                return  # still offline: next time · сети всё ещё нет: в следующий раз
            try:
                os.remove(path)
            except OSError:
                pass

    # EN: --- alerts: loud once, again every ALERT_REPEAT_HOURS while still true, quiet when over
    # RU: --- алерты: громко один раз, снова каждые ALERT_REPEAT_HOURS, пока проблема есть, тихо в конце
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
        """EN: Drop the state of save-/lost-/clash- alerts whose image no unit uses any more (silently).
          start-* files are from an early build of the host hook, which now keeps its state on the host.
        RU: Удалить состояние алертов save-/lost-/clash-, образ которых больше не нужен ни одному юниту (без сообщений).
          Файлы start-* остались от ранней сборки хука на хосте, теперь он хранит состояние на хосте.
        """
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
