"""EN: Settings from environment variables (the container gets them from an env file).
RU: Настройки из переменных окружения (контейнер получает их из env-файла).
"""

import logging
import os
import re
from dataclasses import dataclass

log = logging.getLogger("image-keeper")

DEFAULT_REGEX = r"^localhost/"


def _clean(value):
    """EN: Env files are often written for bash: drop one pair of surrounding quotes.
    RU: Env-файлы часто пишут для bash: убираем одну пару кавычек вокруг значения.
    """
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def _int(env, name, default, low, high):
    raw = _clean(env.get(name, ""))
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        log.warning("%s must be a whole number, using %s", name, default)
        return default
    if not low <= value <= high:
        log.warning("%s must be from %s to %s, using %s", name, low, high, default)
        return default
    return value


@dataclass
class Config:
    keep_dir: str
    quadlet_dir: str
    keep_regex: "re.Pattern[str]"
    api_url: str
    port: int
    poll_seconds: int
    zstd_level: int
    min_free_mb: int
    alert_repeat_hours: int
    api_alert_minutes: int
    save_timeout: int
    proxy_socket: str
    podman_socket: str
    tg_token: str
    tg_chat: str
    tg_thread: str
    tg_api: str
    host_label: str
    lang: str
    log_file_kb: int
    log_files: int
    tv_url: str = ""
    tv_token: str = ""
    tv_fallback: int = 600


def load(env=None):
    env = os.environ if env is None else env
    raw_regex = _clean(env.get("KEEP_REGEX", "")) or DEFAULT_REGEX
    try:
        regex = re.compile(raw_regex)
    except re.error:
        log.warning("KEEP_REGEX is not a valid regular expression, using %s", DEFAULT_REGEX)
        regex = re.compile(DEFAULT_REGEX)
    lang = _clean(env.get("UI_LANG", "")).lower() or "en"
    bot = _clean(env.get("TG_BOT_TOKEN", ""))
    key = _clean(env.get("TV_TOKEN", ""))
    return Config(
        keep_dir=_clean(env.get("KEEP_DIR", "")) or "/data",
        quadlet_dir=_clean(env.get("QUADLET_DIR", "")) or "/quadlet",
        keep_regex=regex,
        api_url=(_clean(env.get("PODMAN_API", "")) or "unix:///proxy/podman.sock").rstrip("/"),
        port=_int(env, "STATUS_PORT", 9890, 1, 65535),
        poll_seconds=_int(env, "POLL_SECONDS", 60, 5, 86400),
        zstd_level=_int(env, "ZSTD_LEVEL", 3, 1, 19),
        min_free_mb=_int(env, "MIN_FREE_MB", 1024, 0, 10**9),
        alert_repeat_hours=_int(env, "ALERT_REPEAT_HOURS", 24, 0, 24 * 365),
        api_alert_minutes=_int(env, "API_ALERT_MINUTES", 10, 0, 24 * 60),
        save_timeout=_int(env, "SAVE_TIMEOUT", 1800, 30, 86400),
        proxy_socket=_clean(env.get("PROXY_SOCKET", "")) or "/proxy/podman.sock",
        podman_socket=_clean(env.get("PODMAN_SOCKET", "")) or "/podman.sock",
        tg_token=bot,
        tg_chat=_clean(env.get("TG_CHAT_ID", "")),
        tg_thread=_clean(env.get("TG_THREAD_ID", "")),
        tg_api=(_clean(env.get("TG_API_URL", "")) or "https://api.telegram.org").rstrip("/"),
        host_label=_clean(env.get("HOST_LABEL", "")) or os.uname().nodename,
        lang="ru" if lang == "ru" else "en",
        log_file_kb=_int(env, "LOG_FILE_KB", 1024, 0, 10**6),
        log_files=_int(env, "LOG_FILES", 3, 1, 20),
        # EN: 1.1.0: optional alert gateway (telegram-visord). The names are the ones of /etc/telegram-visord.env.
        # RU: 1.1.0: необязательный шлюз алертов (telegram-visord). Имена те же, что в /etc/telegram-visord.env.
        tv_url=_clean(env.get("TV_URL", "")).rstrip("/"),
        tv_token=key,
        tv_fallback=_int(env, "TV_FALLBACK_AFTER", 600, 0, 7 * 86400),
    )
