<p align="center"><img src="docs/banner.png" alt="image-keeper" width="100%"></p>

<p align="center"><a href="#english">🇬🇧 English</a> · <a href="#russian">🇷🇺 Русский</a></p>

<p align="center">
  <a href="https://github.com/play4cake/image-keeper/releases"><img src="https://img.shields.io/github/v/release/play4cake/image-keeper?style=flat-square&amp;color=7cc4ff&amp;labelColor=231b4a" alt="Release"></a>
  <a href="https://github.com/play4cake/image-keeper/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/play4cake/image-keeper/ci.yml?branch=main&amp;label=CI&amp;style=flat-square&amp;labelColor=231b4a" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/play4cake/image-keeper?style=flat-square&amp;color=a99be0&amp;labelColor=231b4a" alt="License: MIT"></a>
  <img src="docs/badges/podman-quadlet.svg" alt="Rootful Podman with Quadlet">
  <img src="docs/badges/telegram.svg" alt="Telegram alerts">
  <img src="docs/badges/prometheus.svg" alt="Prometheus metrics">
  <img src="docs/badges/python-bash.svg" alt="Python 3.13 service, bash 5 host hook">
</p>

<a id="contents"></a>

## 📖 Contents · Содержание

| 🇬🇧 English | 🇷🇺 Русский |
| --- | --- |
| [🧊 image-keeper](#english) | [🧊 image-keeper](#russian) |
| [🤔 Why](#en-why) | [🤔 Зачем](#ru-why) |
| [⚙️ How it works](#en-how) | [⚙️ Как работает](#ru-how) |
| [🔔 Messages](#en-messages) | [🔔 Сообщения](#ru-messages) |
| [📈 Health and metrics](#en-metrics) | [📈 Проверка и метрики](#ru-metrics) |
| [📦 What you need](#en-need) | [📦 Что нужно](#ru-need) |
| [🚀 Install](#en-install) | [🚀 Установка](#ru-install) |
| [🛠️ Settings](#en-settings) | [🛠️ Настройки](#ru-settings) |
| [⌨️ Commands](#en-commands) | [⌨️ Команды](#ru-commands) |
| [🔒 Safety](#en-safety) | [🔒 Безопасность](#ru-safety) |
| [🧪 Tests](#en-tests) | [🧪 Тесты](#ru-tests) |
| [🧹 Update and remove](#en-remove) | [🧹 Обновить и удалить](#ru-remove) |
| [❓ Problems](#en-problems) | [❓ Если что-то не так](#ru-problems) |
| [📄 License](#en-license) | [📄 Лицензия](#ru-license) |

<a id="english"></a>

# 🧊 image-keeper

Your Quadlet unit uses an image you built on the host, `localhost/something:1.2`. One day the image is gone: `podman system prune -a`, a cleanup script, a rebuild under the same tag. After the next restart Podman tries to pull `localhost/...` from a registry, fails, and the service stays down.

image-keeper keeps a copy of every such image on disk and loads it back right before the unit starts. No registry and no network are needed. It tells you in Telegram when something goes wrong, and Prometheus can read its metrics.

| | |
|---|---|
| 💾 **Saves** | every local image your Quadlet units use, again each time its ID changes; checked every minute |
| ♻️ **Restores** | before the unit starts, from a hook that works even when the service is down |
| 🔒 **Access** | the service only reads Podman, through its own proxy with no network: images, nothing else |
| 🔔 **Tells** | Telegram in English or Russian, only about problems and their end; `/health` and `/metrics` |
| 📦 **Needs** | rootful Podman 5 with Quadlet; bash 5, `zstd`, `curl` and `flock` on the host |

<a id="en-why"></a>
## 🤔 Why

A real case: an image was rebuilt under the same tag, but the container was not restarted. The new image had no container, so `podman system prune -a -f` before a reboot removed it. After the reboot the unit restarted hundreds of times, and the service was down until someone rebuilt the image by hand. The sources were not even on that host.

<a id="en-how"></a>
## ⚙️ How it works

A small service in a container saves the copies (it reads Podman through its own proxy), and a hook on the host loads them back.

<p align="center"><img src="docs/how-it-works.png" alt="How it works: Quadlet units name the images, the service saves copies through its read-only proxy, the hook on the host loads a lost image back before the unit starts" width="100%"></p>

<details><summary>The same as text</summary>

```
 /etc/containers/systemd/*.container       Image=localhost/web:2.1
              │ (read only)
              ▼
 ┌──────────────────────────┐  GET /images/*   ┌───────────────┐
 │ image-keeper (container) │ ───────────────▶ │ its proxy     │ ──▶ podman.sock
 │ every minute: save the   │  (unix socket,   └───────────────┘
 │ copies that changed      │   nothing else)    no network
 │                          │ ──▶ Telegram, /metrics
 └────────────┬─────────────┘
              ▼
 /var/lib/image-keeper/localhost_web_2.1.tar.zst + .id
              ▲
              │ unpack, check the name, podman load      (only if the image is gone)
 ExecStartPre=-image-keeper ensure %N       one drop-in for every .container
```

</details>

- **The service** reads `Image=` of every `.container` in `/etc/containers/systemd` (subfolders too, `users/` is skipped).
  - Every minute it asks Podman for the list of images. Each image that matches `KEEP_REGEX` (by default `^localhost/`) and has a new ID is saved again: `podman save` through the API, `zstd`, then an atomic rename.
  - Copies of images that no unit uses any more are removed. If no units are found at all, nothing is removed: that more likely means the units are being rewritten right now. If a unit file or a folder can't be read, the copies of the images it named stay.
- **The proxy** is a second container from the same image (`python -m image_keeper proxy`).
  - It has no network at all and listens on a unix socket in a volume that only the service mounts, so nothing on the host network can reach it.
  - It passes on four requests: the list of images, `save` of one image, `_ping` and `version`. Everything else gets 403 and never reaches Podman: the service can't start, stop or delete anything, and it can't see containers or events.
- **The hook** `image-keeper ensure <unit>` runs before every Quadlet container through one drop-in, `container.d/50-image-keeper.conf`.
  - If the unit's image is there, it does nothing. If it is gone, it unpacks the copy into a folder only root can open and loads it only if the archive holds exactly that one image under that name.
  - A failed load never blocks the start (`ExecStartPre=-`), but the load counts towards the unit's `TimeoutStartSec` (90 s by default): for big images give the unit `TimeoutStartSec=300` in `[Service]`.
  - The hook does not need the service: it works when the service is down, and it brings back the image of the service itself.

<a id="en-messages"></a>
## 🔔 Messages

Only when something is wrong or was fixed. Without Telegram settings it only writes to the log.

<p align="center"><img src="docs/example-en.png" alt="Messages in Telegram" width="600"></p>

<p align="center"><img src="docs/messages-en.png" alt="Telegram chat: a unit without an image and without a copy (sent late), an image that is gone, low disk space and its quiet end" width="600"><br><sub>🔊 with sound, 🔕 silent. The first message waited for the network, so it has the ⏳ line. Example data.</sub></p>

| Message | From | Sound |
|---|---|---|
| ♻️ the image of a unit was missing and was loaded from the copy | hook | 🔊 |
| ❌ the image is missing and there is no copy (or it did not load): the container will not start | hook | 🔊 |
| ⚠️ a copy could not be saved | service | 🔊 |
| ⚠️ a unit needs an image that is gone, and there is no copy | service | 🔊 |
| ⚠️ low disk space: no new copies until there is `MIN_FREE_MB` free | service | 🔊 |
| ⚠️ the Podman API has not answered for `API_ALERT_MINUTES` | service | 🔊 |
| ✅ the same problem is over | both | silent |

A warning comes once and again every `ALERT_REPEAT_HOURS` (24) while it is still true. A unit that restarts in a loop without its image gives one message, not hundreds. If Telegram can't be reached (at boot, for example), the message waits on disk and the service sends it a minute later, marked ⏳.

<a id="en-metrics"></a>
## 📈 Health and metrics

The service answers on port `9890` inside its network. The port is not published, but the host itself and the containers on the `image-keeper` network can open it: it gives counts and image names, no secrets.

- `/health`: `200` while the Podman API answers and the loop is alive, else `503`. The container healthcheck uses it, so with `Notify=healthy` the unit is ready only when it really works.
- `/metrics`: Prometheus text format.

| Metric | Meaning |
|---|---|
| `image_keeper_up` | 1 if the last list of images came from the API |
| `image_keeper_images` | images the units use (that match `KEEP_REGEX`) |
| `image_keeper_image_protected{image}` | 1 if the copy matches the image now, or the image is gone but its copy exists |
| `image_keeper_image_present{image}` | 1 if the image is in storage |
| `image_keeper_copy_bytes{image}`, `image_keeper_copy_timestamp_seconds{image}` | size and time of the copy |
| `image_keeper_saves_total`, `image_keeper_save_errors_total` | saved copies and failures since the start |
| `image_keeper_last_pass_timestamp_seconds`, `image_keeper_last_pass_duration_seconds` | the last pass |
| `image_keeper_disk_free_bytes` | free space for the copies |
| `image_keeper_alerts_active`, `image_keeper_outbox_messages` | open warnings, messages that wait |
| `image_keeper_telegram_sent_total`, `image_keeper_telegram_failed_total` | Telegram |

To scrape it, put Prometheus into the `image-keeper` network. To look at the metrics from inside the container:

```sh
podman exec image-keeper wget -qO- 127.0.0.1:9890/metrics
```

<a id="en-need"></a>
## 📦 What you need

- Linux with systemd and **rootful** Podman with Quadlet that applies `container.d/` drop-ins to all units (Podman 5 does). The installer checks it.
- bash 5, `zstd`, `curl`, `flock` (util-linux) on the host, for the hook. The installer adds what is missing with `dnf` or `apt`.
- Network for the first build: the image is built on your host from `python:3.13-alpine`. The proxy runs from the same image.
- `podman.socket`: the proxy talks to Podman through it; the installer turns it on if it is off.
- Disk space for the copies: about the size of your local images, compressed.

<a id="en-install"></a>
## 🚀 Install

```sh
git clone https://github.com/play4cake/image-keeper.git
cd image-keeper
sudo ./install.sh
```

The installer builds the image (the tests run inside the build), installs the hook and the drop-in, writes four Quadlet files (the service, its proxy, a network and a volume) and starts the two containers. Your other containers are not restarted: Quadlet regenerates their units with the new drop-in at `daemon-reload`, and it takes effect at their next start. The first copies are saved within a minute: `journalctl -u image-keeper -f`.

<p align="center"><img src="docs/terminal-service.png" alt="Terminal: the installer, the log of the service with three saved copies, the report of the once command and the first lines of /metrics" width="90%"><br><sub>The installer, the first copies, <code>once</code> and the beginning of <code>/metrics</code>. image-keeper keeps its own image too. Example data.</sub></p>

**Ready image.** Each release is also published to the GitHub Container Registry as `ghcr.io/play4cake/image-keeper:<version>` (and `:latest`). No login is needed:

```sh
podman pull ghcr.io/play4cake/image-keeper:1.1.2
```

The installer still builds its own copy from the source; the ready image is for your own Quadlet files.

**Signed image.** Since 1.1.1 every published image carries a signed build provenance attestation (SLSA): it proves that the image was built by this repository's release workflow from the tagged commit. Check it with GitHub CLI:

```sh
gh attestation verify oci://ghcr.io/play4cake/image-keeper:1.1.2 \
  --repo play4cake/image-keeper
```

The image digest is checked against the attestation.

**Telegram** is optional. If you already use [container-notify](https://github.com/play4cake/container-notify), image-keeper takes the bot from `/etc/container-notify.env`. Otherwise put `TG_BOT_TOKEN` and `TG_CHAT_ID` into the settings file, restart the service and send a test message:

```sh
sudo nano /etc/image-keeper.env
sudo systemctl restart image-keeper
sudo image-keeper test
```

All lines of the settings file with explanations are in [`image-keeper.env.example`](image-keeper.env.example).

<a id="en-settings"></a>
## 🛠️ Settings

`/etc/image-keeper.env` (`600`, root), read on top of `/etc/container-notify.env` if that exists. The container and the hook read the same files. All settings are optional:

| Setting | Default | Meaning |
|---|---|---|
| `TG_BOT_TOKEN`, `TG_CHAT_ID` | — | Telegram bot and chat; without them no messages |
| `TG_THREAD_ID`, `TG_API_URL` | — | a topic in a group; your own Bot API server |
| `TV_URL`, `TV_TOKEN`, `TV_FALLBACK_AFTER` | —, —, `600` | optional alert gateway (telegram-visord): the service posts to `${TV_URL}/v1/send`, the hook uses `tv-send` with `/etc/telegram-visord.env`; messages go straight to Telegram only when the gateway refuses the key or is down longer than `TV_FALLBACK_AFTER` s |
| `HOST_LABEL` | host name | the signature under every message |
| `UI_LANG` | `en` | `en` or `ru` |
| `KEEP_REGEX` | `^localhost/` | which `Image=` values to keep; a simple ERE: the hook (bash) and the service (Python) both read it |
| `POLL_SECONDS` | `60` | how often the service looks at the list of images |
| `ZSTD_LEVEL` | `3` | 1 fast and bigger … 19 slow and smaller |
| `MIN_FREE_MB` | `1024` | less free space: no new copies, one warning; `0` = no check |
| `ALERT_REPEAT_HOURS` | `24` | repeat a warning that is still true; `0` = never |
| `API_ALERT_MINUTES` | `10` | warn if the Podman API does not answer this long |
| `SAVE_TIMEOUT` | `1800` | seconds for one copy (Podman prepares the whole archive before it sends it) |
| `LOCK_WAIT` | `80` | the hook: seconds a start waits while another unit loads the same image; keep it below `TimeoutStartSec` |
| `LOG_FILE_KB`, `LOG_FILES` | `1024`, `3` | the log file in `/var/lib/image-keeper/logs`: size and old files; `LOG_FILE_KB=0` = no file |

After a change: `sudo systemctl restart image-keeper`. The hook reads the file at every start.

Write plain `KEY=value` lines: no commands, no `$variables` and no comment after a value (podman would take it as a part of the value). The hook takes only the keys above, never runs the file and ignores the environment of the unit that starts.

Not covered: images pinned by digest (`name@sha256:…`, there is no tag to load them back under) and `Image=` set in a `.container.d/` drop-in of a unit (write it in the unit itself).

The service also logs to the journal (`LogDriver=journald`), so the system journal limits apply there. The same line again within an hour is written only once.

<a id="en-commands"></a>
## ⌨️ Commands

On the host:

```sh
sudo image-keeper status
sudo image-keeper ensure web
sudo image-keeper test
```

- `status`: every image, whether it is in storage, its copy; exit code 1 if something is not protected.
- `ensure web`: what runs before the unit `web.service` starts.
- `test`: a test message to Telegram from the host.

In the container:

```sh
sudo podman exec image-keeper python -m image_keeper once
sudo podman exec image-keeper python -m image_keeper send-test
```

- `once`: one pass now, with a short report.
- `send-test`: a test message from the container.

Logs:

```sh
journalctl -u image-keeper
journalctl -t image-keeper
```

- `-u image-keeper`: what the service did.
- `-t image-keeper`: what the hook did.

<p align="center"><img src="docs/terminal-restore.svg" alt="Animated terminal: podman system prune removes an image, status shows it is gone, the unit starts and the hook loads the image from the copy, status is fine again" width="90%"><br><sub>An image is pruned and comes back when its unit starts. Example data. A still frame: <a href="docs/terminal-restore.png">terminal-restore.png</a>.</sub></p>

<a id="en-safety"></a>
## 🔒 Safety

- The service sees Podman only through its proxy: the list of images, `save` of one image, `_ping` and `version`. No containers, no events, no search, no `POST`, no `DELETE`, no libpod API. The proxy has no network; its socket is in a volume that only the service mounts, read only.
- Both containers are root inside, but with all capabilities dropped, `no-new-privileges`, a read-only root file system and memory and process limits. SELinux separation is off for both (`SecurityLabelDisable`): the proxy needs the Podman socket, and the service reads the Quadlet folder without relabeling it. The service writes only to `/var/lib/image-keeper`; the Quadlet folder is mounted read only.
- The service can read every Quadlet file (with whatever settings other units keep there) and every image, and it can reach the internet for Telegram. If it were taken over, that is what could leak: keep the host and the image up to date.
- The copies folder can be written by the service too, so the hook does not trust a copy as it is: it unpacks it into a folder only root can open and loads it only if it holds exactly the image the unit names (and that matches `KEEP_REGEX`), under exactly that name. The hook keeps its own state in `/run/image-keeper`.
- The settings files are read as plain `KEY=value` lines, nothing in them is run; a file not owned by root or writable by others is ignored. The bot token goes to `curl` through stdin and never into a log. Names in messages are HTML-escaped.
- A copy is the whole image. Keep `/var/lib/image-keeper` (`700`, root) out of backups that other people can read.

More in [SECURITY.md](SECURITY.md).

<a id="en-tests"></a>
## 🧪 Tests

The service against a fake Podman API and a fake Bot API:

```sh
python3 -m unittest discover -s tests -v
```

The hook against a fake `podman`, no root needed:

```sh
bash tests/hook.sh
```

The whole thing with real Podman, only on a disposable VM:

```sh
sudo bash tests/real-podman.sh
```

The same unit tests run inside `podman build`: if they fail, there is no image. CI also runs ShellCheck, a secrets audit (`tools/audit.sh`) and the whole chain against a real Podman: the proxy refuses everything but images, a copy is saved through it, and the hook loads the image back from it.

<a id="en-remove"></a>
## 🧹 Update and remove

Update: a new image is built, the containers restart only if something changed.

```sh
git pull && sudo ./install.sh
```

Remove the containers, units, hook and drop-in:

```sh
sudo ./install.sh --uninstall
```

`--uninstall` keeps the copies (`/var/lib/image-keeper`), the settings and the image. Delete them by hand if you don't need them.

<a id="en-problems"></a>
## ❓ Problems

- **`warning: Quadlet did not take .../50-image-keeper.conf`**: this Podman is too old for `container.d/` drop-ins. The copies are saved, but nothing loads them. Update Podman.
- **The container is unhealthy**: `journalctl -u image-keeper -u image-keeper-proxy`. Most often the proxy can't read `/run/podman/podman.sock`: `systemctl enable --now podman.socket`.
- **No copy of a big image**: look for `could not save` in the log; raise `SAVE_TIMEOUT` or free some disk space.
- **A unit with a big image fails to start after a prune**: the load counts towards its `TimeoutStartSec`: give that unit `TimeoutStartSec=300` in `[Service]`.
- **image-keeper does not start after container-notify was removed**: the unit still names `/etc/container-notify.env`, and Podman stops at a missing env file: run `sudo ./install.sh` again.
- **No messages**: `sudo image-keeper test`. If that works but the container can't send, the container has no way out to the internet.

<a id="en-license"></a>
## 📄 License

[MIT](LICENSE).

<a id="russian"></a>

# 🧊 image-keeper

Ваш Quadlet-юнит работает на образе, собранном прямо на хосте, `localhost/something:1.2`. Однажды образ пропадает: `podman system prune -a`, скрипт очистки, пересборка под тем же тегом. После следующего перезапуска Podman пытается скачать `localhost/...` из реестра, не может, и сервис лежит.

image-keeper держит на диске копию каждого такого образа и загружает её обратно прямо перед стартом юнита. Ни реестр, ни сеть не нужны. Когда что-то идёт не так, он пишет в Telegram, а Prometheus может читать его метрики.

| | |
|---|---|
| 💾 **Сохраняет** | каждый локальный образ ваших Quadlet-юнитов, заново при каждой смене ID; проверка раз в минуту |
| ♻️ **Возвращает** | перед стартом юнита, хуком, который работает, даже когда сервис лежит |
| 🔒 **Доступ** | сервис только читает Podman через свой прокси без сети: образы, и больше ничего |
| 🔔 **Сообщает** | в Telegram, по-русски или по-английски, только о проблемах и об их конце; есть `/health` и `/metrics` |
| 📦 **Нужно** | Podman 5 от root с Quadlet; bash 5, `zstd`, `curl` и `flock` на хосте |

<a id="ru-why"></a>
## 🤔 Зачем

Реальный случай: образ пересобрали под тем же тегом, а контейнер не перезапустили. У нового образа не было контейнера, и `podman system prune -a -f` перед перезагрузкой его удалил. После перезагрузки юнит перезапускался сотни раз, и сервис лежал, пока образ не пересобрали руками. Исходников на том хосте даже не было.

<a id="ru-how"></a>
## ⚙️ Как работает

Маленький сервис в контейнере сохраняет копии (Podman он читает через свой прокси), а хук на хосте загружает их обратно.

<p align="center"><img src="docs/how-it-works.png" alt="Как работает: Quadlet-юниты называют образы, сервис сохраняет копии через свой прокси только для чтения, хук на хосте возвращает пропавший образ перед стартом юнита" width="100%"><br><sub>Схема (подписи на английском)</sub></p>

<details><summary>То же текстом</summary>

```
 /etc/containers/systemd/*.container       Image=localhost/web:2.1
              │ (только чтение)
              ▼
 ┌──────────────────────────┐  GET /images/*   ┌───────────────┐
 │ image-keeper (контейнер) │ ───────────────▶ │ его прокси    │ ──▶ podman.sock
 │ раз в минуту сохраняет   │  (unix-сокет,    └───────────────┘
 │ изменившиеся копии       │   больше ничего)   без сети
 │                          │ ──▶ Telegram, /metrics
 └────────────┬─────────────┘
              ▼
 /var/lib/image-keeper/localhost_web_2.1.tar.zst + .id
              ▲
              │ распаковать, сверить имя, podman load      (только если образа нет)
 ExecStartPre=-image-keeper ensure %N       один drop-in на все .container
```

</details>

- **Сервис** читает `Image=` из всех `.container` в `/etc/containers/systemd` (с подпапками, `users/` пропускается).
  - Раз в минуту он спрашивает у Podman список образов. Каждый образ, подходящий под `KEEP_REGEX` (по умолчанию `^localhost/`), у которого сменился ID, сохраняется заново: `podman save` через API, `zstd`, затем атомарное переименование.
  - Копии образов, которые больше не нужны ни одному юниту, удаляются. Если юнитов не нашлось вообще, ничего не удаляется: скорее всего, их как раз переписывают. Если файл юнита или папка не читаются, копии названных там образов остаются.
- **Прокси** работает вторым контейнером из того же образа (`python -m image_keeper proxy`).
  - Сети у него нет совсем: он слушает unix-сокет в томе, который подключён только к сервису, поэтому из сети хоста до него не достать.
  - Он пропускает четыре запроса: список образов, `save` одного образа, `_ping` и `version`. Всё остальное получает 403 и до Podman не доходит: сервис не может ничего запустить, остановить или удалить и не видит ни контейнеров, ни событий.
- **Хук** `image-keeper ensure <юнит>` запускается перед каждым Quadlet-контейнером через один drop-in, `container.d/50-image-keeper.conf`.
  - Если образ юнита на месте, хук ничего не делает. Если образа нет, он распаковывает копию в папку, куда может зайти только root, и загружает её, только если в архиве ровно этот образ под этим именем.
  - Неудачная загрузка не блокирует старт (`ExecStartPre=-`), но время загрузки входит в `TimeoutStartSec` юнита (по умолчанию 90 с): юнитам с большими образами задайте `TimeoutStartSec=300` в `[Service]`.
  - Сервис хуку не нужен: хук работает, даже когда сервис лежит, и возвращает образ самого сервиса.

<a id="ru-messages"></a>
## 🔔 Сообщения

Только когда что-то сломалось или починилось. Без настроек Telegram сервис пишет только в журнал.

<p align="center"><img src="docs/example-ru.png" alt="Сообщения в Telegram" width="600"></p>

<p align="center"><img src="docs/messages-ru.png" alt="Чат Telegram: у юнита нет ни образа, ни копии (отправлено позже), нужного образа нет, мало места и тихое сообщение, что место снова есть" width="600"><br><sub>🔊 со звуком, 🔕 без звука. Первое сообщение ждало сеть, поэтому в нём строка с ⏳. Данные вымышленные.</sub></p>

| Сообщение | Кто пишет | Звук |
|---|---|---|
| ♻️ образ юнита пропал и загружен из копии | хук | 🔊 |
| ❌ образа нет, и копии нет (или она не загрузилась): контейнер не запустится | хук | 🔊 |
| ⚠️ копию не удалось сохранить | сервис | 🔊 |
| ⚠️ юниту нужен образ, которого нет, и копии нет | сервис | 🔊 |
| ⚠️ мало места: новых копий нет, пока не освободится `MIN_FREE_MB` | сервис | 🔊 |
| ⚠️ API Podman не отвечает `API_ALERT_MINUTES` минут | сервис | 🔊 |
| ✅ та же проблема прошла | оба | без звука |

Предупреждение приходит один раз и повторяется каждые `ALERT_REPEAT_HOURS` (24) часа, пока проблема есть. Юнит, который крутится в перезапусках без образа, даёт одно сообщение, а не сотни. Если Telegram недоступен (например, при загрузке), сообщение ждёт на диске, и сервис отправит его через минуту с пометкой ⏳.

<a id="ru-metrics"></a>
## 📈 Проверка и метрики

Сервис отвечает на порту `9890` внутри своей сети. Порт не публикуется, но открыть его могут сам хост и контейнеры в сети `image-keeper`: там только числа и имена образов, секретов нет.

- `/health`: `200`, пока API Podman отвечает и цикл жив, иначе `503`. Его использует healthcheck контейнера, поэтому с `Notify=healthy` юнит готов, только когда сервис правда работает.
- `/metrics`: текстовый формат Prometheus.

| Метрика | Что значит |
|---|---|
| `image_keeper_up` | 1, если последний список образов пришёл из API |
| `image_keeper_images` | образы, нужные юнитам (подходящие под `KEEP_REGEX`) |
| `image_keeper_image_protected{image}` | 1, если копия совпадает с образом сейчас или образа уже нет, а копия есть |
| `image_keeper_image_present{image}` | 1, если образ есть в хранилище |
| `image_keeper_copy_bytes{image}`, `image_keeper_copy_timestamp_seconds{image}` | размер и время копии |
| `image_keeper_saves_total`, `image_keeper_save_errors_total` | сохранённые копии и ошибки с момента старта |
| `image_keeper_last_pass_timestamp_seconds`, `image_keeper_last_pass_duration_seconds` | последний проход |
| `image_keeper_disk_free_bytes` | свободное место под копии |
| `image_keeper_alerts_active`, `image_keeper_outbox_messages` | открытые предупреждения, сообщения в очереди |
| `image_keeper_telegram_sent_total`, `image_keeper_telegram_failed_total` | Telegram |

Чтобы собирать метрики, подключите Prometheus к сети `image-keeper`. Посмотреть их изнутри контейнера:

```sh
podman exec image-keeper wget -qO- 127.0.0.1:9890/metrics
```

<a id="ru-need"></a>
## 📦 Что нужно

- Linux с systemd и **rootful** Podman с Quadlet, который применяет drop-in-ы `container.d/` ко всем юнитам (Podman 5 применяет). Установщик это проверяет.
- bash 5, `zstd`, `curl`, `flock` (util-linux) на хосте, для хука. Чего нет, установщик поставит через `dnf` или `apt`.
- Сеть для первой сборки: образ собирается на вашем хосте из `python:3.13-alpine`. Прокси работает из того же образа.
- `podman.socket`: через него прокси говорит с Podman; если он выключен, установщик его включит.
- Место под копии: примерно размер ваших локальных образов, сжатый.

<a id="ru-install"></a>
## 🚀 Установка

```sh
git clone https://github.com/play4cake/image-keeper.git
cd image-keeper
sudo ./install.sh
```

Установщик собирает образ (тесты идут внутри сборки), ставит хук и drop-in, пишет четыре файла Quadlet (сервис, его прокси, сеть и том) и запускает два контейнера. Остальные контейнеры не перезапускаются: Quadlet пересоздаёт их юниты с новым drop-in при `daemon-reload`, и он заработает при их следующем старте. Первые копии сохраняются в течение минуты: `journalctl -u image-keeper -f`.

<p align="center"><img src="docs/terminal-service.png" alt="Терминал: установщик, журнал сервиса с тремя сохранёнными копиями, отчёт команды once и первые строки /metrics" width="90%"><br><sub>Установщик, первые копии, <code>once</code> и начало <code>/metrics</code>. Свой образ image-keeper тоже хранит. Данные вымышленные.</sub></p>

**Готовый образ.** Каждый релиз публикуется и в GitHub Container Registry: `ghcr.io/play4cake/image-keeper:<версия>` (и `:latest`). Входить в реестр не нужно:

```sh
podman pull ghcr.io/play4cake/image-keeper:1.1.2
```

Установщик по-прежнему собирает образ сам из исходников; готовый образ нужен для своих файлов Quadlet.

**Подпись образа.** Начиная с 1.1.1 у каждого опубликованного образа есть подписанная аттестация происхождения сборки (SLSA): она подтверждает, что образ собран процессом релиза этого репозитория из коммита с тегом. Проверка через GitHub CLI:

```sh
gh attestation verify oci://ghcr.io/play4cake/image-keeper:1.1.2 \
  --repo play4cake/image-keeper
```

Дайджест образа сверяется с аттестацией.

**Telegram** не обязателен. Если у вас уже стоит [container-notify](https://github.com/play4cake/container-notify), image-keeper возьмёт бота из `/etc/container-notify.env`. Иначе впишите `TG_BOT_TOKEN` и `TG_CHAT_ID` в файл настроек, перезапустите сервис и отправьте тестовое сообщение:

```sh
sudo nano /etc/image-keeper.env
sudo systemctl restart image-keeper
sudo image-keeper test
```

Все строки файла настроек с пояснениями есть в [`image-keeper.env.example`](image-keeper.env.example).

<a id="ru-settings"></a>
## 🛠️ Настройки

`/etc/image-keeper.env` (`600`, root), читается поверх `/etc/container-notify.env`, если тот есть. Контейнер и хук читают одни и те же файлы. Все настройки необязательные:

| Настройка | По умолчанию | Что значит |
|---|---|---|
| `TG_BOT_TOKEN`, `TG_CHAT_ID` | — | бот и чат Telegram; без них сообщений нет |
| `TG_THREAD_ID`, `TG_API_URL` | — | тема в группе; свой сервер Bot API |
| `TV_URL`, `TV_TOKEN`, `TV_FALLBACK_AFTER` | —, —, `600` | необязательный шлюз алертов (telegram-visord): сервис шлёт в `${TV_URL}/v1/send`, хук использует `tv-send` с `/etc/telegram-visord.env`; напрямую в Telegram сообщения идут, только если шлюз не принял ключ или недоступен дольше `TV_FALLBACK_AFTER` с |
| `HOST_LABEL` | имя хоста | подпись под каждым сообщением |
| `UI_LANG` | `en` | `en` или `ru` |
| `KEEP_REGEX` | `^localhost/` | какие `Image=` хранить; простое ERE: его читают и хук (bash), и сервис (Python) |
| `POLL_SECONDS` | `60` | как часто сервис смотрит список образов |
| `ZSTD_LEVEL` | `3` | 1 быстро и крупнее … 19 медленно и меньше |
| `MIN_FREE_MB` | `1024` | если места меньше, новых копий нет, одно предупреждение; `0` = не проверять |
| `ALERT_REPEAT_HOURS` | `24` | повтор предупреждения, пока проблема есть; `0` = никогда |
| `API_ALERT_MINUTES` | `10` | предупредить, если API Podman не отвечает столько минут |
| `SAVE_TIMEOUT` | `1800` | секунд на одну копию (Podman готовит весь архив, прежде чем отдать) |
| `LOCK_WAIT` | `80` | хук: сколько секунд старт ждёт, пока другой юнит загружает тот же образ; меньше `TimeoutStartSec` |
| `LOG_FILE_KB`, `LOG_FILES` | `1024`, `3` | файл журнала в `/var/lib/image-keeper/logs`: размер и число старых; `LOG_FILE_KB=0` = без файла |

После правки: `sudo systemctl restart image-keeper`. Хук читает файл при каждом старте.

Пишите простые строки `KEY=value`: без команд, без `$переменных` и без комментария после значения (podman посчитает его частью значения). Хук берёт только ключи из таблицы, файл не исполняет, а окружение запускаемого юнита не учитывает.

Не поддерживаются: образы, закреплённые по digest (`имя@sha256:…`, нет тега, под которым их вернуть), и `Image=`, заданный в drop-in `.container.d/` юнита (пишите его в самом юните).

Сервис пишет и в системный журнал (`LogDriver=journald`), там действуют лимиты journald. Одна и та же строка чаще раза в час не пишется.

<a id="ru-commands"></a>
## ⌨️ Команды

На хосте:

```sh
sudo image-keeper status
sudo image-keeper ensure web
sudo image-keeper test
```

- `status`: все образы, есть ли они в хранилище, их копии; код выхода 1, если что-то не защищено.
- `ensure web`: то, что выполняется перед стартом юнита `web.service`.
- `test`: тестовое сообщение в Telegram с хоста.

В контейнере:

```sh
sudo podman exec image-keeper python -m image_keeper once
sudo podman exec image-keeper python -m image_keeper send-test
```

- `once`: один проход сейчас, с короткой сводкой.
- `send-test`: тестовое сообщение из контейнера.

Журналы:

```sh
journalctl -u image-keeper
journalctl -t image-keeper
```

- `-u image-keeper`: что делал сервис.
- `-t image-keeper`: что делал хук.

<p align="center"><img src="docs/terminal-restore.svg" alt="Анимированный терминал: podman system prune удаляет образ, status показывает, что его нет, юнит стартует, и хук загружает образ из копии, status снова в порядке" width="90%"><br><sub>Образ удалён и возвращается при старте юнита. Данные вымышленные. Статичный кадр: <a href="docs/terminal-restore.png">terminal-restore.png</a>.</sub></p>

<a id="ru-safety"></a>
## 🔒 Безопасность

- Сервис видит Podman только через свой прокси: список образов, `save` одного образа, `_ping` и `version`. Ни контейнеров, ни событий, ни поиска, ни `POST`, ни `DELETE`, ни API libpod. У прокси нет сети; его сокет лежит в томе, который подключён только к сервису, и только на чтение.
- Оба контейнера внутри работают от root, но без capabilities, с `no-new-privileges`, корнем только на чтение и лимитами памяти и процессов. Разделение SELinux у обоих выключено (`SecurityLabelDisable`): прокси нужен сокет Podman, а сервис читает папку Quadlet, не перемаркируя её. Сервис пишет только в `/var/lib/image-keeper`; папка Quadlet подключена только на чтение.
- Сервис может прочитать все файлы Quadlet (со всеми настройками, которые там держат другие юниты) и все образы, а ещё у него есть выход в интернет для Telegram. Если его взломают, утечь может именно это: обновляйте хост и образ.
- В папку копий может писать и сервис, поэтому хук не верит копии как есть: распаковывает её в папку, куда может зайти только root, и загружает, только если в ней ровно образ, названный в юните (и подходящий под `KEEP_REGEX`), ровно под этим именем. Своё состояние хук держит в `/run/image-keeper`.
- Файлы настроек читаются как простые строки `KEY=value`, ничего из них не исполняется; файл, который принадлежит не root или доступен на запись другим, не читается. Токен бота уходит в `curl` через stdin и в журнал не попадает. Имена в сообщениях экранируются для HTML.
- Копия содержит весь образ целиком. Не кладите `/var/lib/image-keeper` (`700`, root) в бэкапы, которые читают другие люди.

Подробнее в [SECURITY.md](SECURITY.md).

<a id="ru-tests"></a>
## 🧪 Тесты

Сервис против поддельного API Podman и поддельного Bot API:

```sh
python3 -m unittest discover -s tests -v
```

Хук против поддельного `podman`, root не нужен:

```sh
bash tests/hook.sh
```

Всё целиком с настоящим Podman, только на одноразовой ВМ:

```sh
sudo bash tests/real-podman.sh
```

Те же юнит-тесты идут внутри `podman build`: если они не прошли, образа не будет. В CI ещё ShellCheck, проверка на секреты (`tools/audit.sh`) и вся цепочка с настоящим Podman: прокси отказывает во всём, кроме образов, копия сохраняется через него, хук загружает из неё образ обратно.

<a id="ru-remove"></a>
## 🧹 Обновить и удалить

Обновить: собирается новый образ, контейнеры перезапускаются, только если что-то изменилось.

```sh
git pull && sudo ./install.sh
```

Убрать контейнеры, юниты, хук и drop-in:

```sh
sudo ./install.sh --uninstall
```

`--uninstall` оставляет копии (`/var/lib/image-keeper`), настройки и образ. Если не нужны, удалите руками.

<a id="ru-problems"></a>
## ❓ Если что-то не так

- **`warning: Quadlet did not take .../50-image-keeper.conf`**: этот Podman слишком старый для drop-in-ов `container.d/`. Копии сохраняются, но загружать их некому. Обновите Podman.
- **Контейнер unhealthy**: `journalctl -u image-keeper -u image-keeper-proxy`. Чаще всего прокси не может прочитать `/run/podman/podman.sock`: `systemctl enable --now podman.socket`.
- **Нет копии большого образа**: ищите `could not save` в журнале; увеличьте `SAVE_TIMEOUT` или освободите место.
- **Юнит с большим образом не стартует после prune**: загрузка входит в его `TimeoutStartSec`: задайте этому юниту `TimeoutStartSec=300` в `[Service]`.
- **image-keeper не стартует после удаления container-notify**: в юните остался `/etc/container-notify.env`, а без env-файла Podman не запускает контейнер: запустите `sudo ./install.sh` ещё раз.
- **Нет сообщений**: `sudo image-keeper test`. Если с хоста уходит, а из контейнера нет, у контейнера нет выхода в интернет.

<a id="ru-license"></a>
## 📄 Лицензия

[MIT](LICENSE).
