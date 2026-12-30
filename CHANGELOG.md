# Changelog

## 1.1.2 — 2026-12-30

- Fix: a unit file or a folder that could not be read (a broken link, no permission, a missing mount) was treated as
  one that names no images, and the copies of its images were deleted. The service now remembers which file each copy
  comes from (`sources.json` next to the copies) and keeps the copy while that file can't be read.
- An unreadable file or folder is logged once, not in every pass.
- README: a short overview, new pictures (chats, terminals, a diagram) and one row of badges.
- README: the English and Russian parts match, explanations moved out of the code blocks, long paragraphs split.

## 1.1.1 — 2026-12-28

- Published images carry a signed build provenance attestation; the README shows how to check it.
- Test fix (no change in how the service works).

## 1.1.0 — 2026-12-28

- Optional alert gateway (telegram-visord): with `TV_URL` and `TV_TOKEN` set, the service posts its messages to
  `${TV_URL}/v1/send` (level `crit` for warnings, `info` quiet for the rest) without its own footer — the gateway
  signs them «image-keeper · host» and picks the bot. A refused key (401/403) → straight to Telegram; a gateway
  that can't be reached → the outbox, and once a message has waited `TV_FALLBACK_AFTER` s (600) → straight to
  Telegram, marked «⚠️ past the gateway». A message the gateway refuses (400/413) is dropped.
- The host hook sends through `tv-send` when `/usr/local/sbin/tv-send` and `/etc/telegram-visord.env` are there
  (tv-send keeps its own queue); `image-keeper test` and `status` say so. Without them nothing changes.
- Tests: 6 for the service (a fake gateway), one block in `tests/hook.sh` (a fake tv-send).

## 1.0.1 — 2026-12-24

- The host hook: in bash 5.2 and later `${x//</&lt;}` puts the matched text in place of `&`, so `<` became
  `<lt;` and Telegram refused the whole message (an image tag like `<none>` in a text was enough). The hook
  now turns that off (`shopt -u patsub_replacement`), as container-notify does; a test checks the escaping.
  Only `host/image-keeper` changed: to update, copy it to `/usr/local/sbin/image-keeper` or run `install.sh`
  again.

## 1.0.0 — 2026-12-19

First public version. It grew from a host script that did the same with a systemd timer, without alerts.

- A small service in a container (`localhost/image-keeper`, Python 3.13 on Alpine): every minute it reads
  `Image=` of the Quadlet units and the list of images, and saves a copy (`podman save` through the API,
  `zstd`) of every local image whose ID changed. Copies of images no unit uses are removed; nothing is
  removed when no units are found at all. Units in subfolders and `Image = "..."` with spaces and quotes
  are read; `users/` (rootless) is skipped.
- Its own read-only proxy to the Podman socket, a second container from the same image: no network at
  all, a unix socket in a volume only the service mounts, and only four requests pass (the list of
  images, `save` of one image, `_ping`, `version`); everything else gets 403 and never reaches Podman.
  Both containers run without capabilities, with a read-only root file system and memory and process
  limits.
- A host hook, `image-keeper ensure <unit>`, from one drop-in for every `.container`: a missing image is
  loaded from its copy before the unit starts. It works without the service and brings back the
  service's own image. Template units (`worker@3` -> `worker@.container`) work too. The copies folder
  can be written by the service, so the hook unpacks a copy into a folder only root can open and loads
  it only if it holds exactly the image the unit names, under that name. It reads its settings as plain
  `KEY=value` lines (nothing is run) and keeps its own state in `/run/image-keeper`.
- Telegram, optional: image loaded from a copy, a start that can't be helped, a failed save, a lost image
  without a copy, low disk space, the Podman API not answering. One message per problem and a quiet one
  when it is over, repeated every `ALERT_REPEAT_HOURS` while still true; messages wait on disk if Telegram
  can't be reached. English and Russian. Settings: `/etc/image-keeper.env` on top of
  `/etc/container-notify.env`, the same for the service and the hook.
- `/health` for the container healthcheck (`Notify=healthy`) and `/metrics` for Prometheus on port 9890,
  not published on the host.
- Logs: the journal plus a rotated file (1 MB x 3 by default); the same line at most once an hour.
- `install.sh`: builds the image, installs the hook, the drop-in and four Quadlet files, checks that
  Quadlet applies the drop-in, restarts only what changed; `--uninstall` keeps copies, settings and image.
- Tests against a fake Podman API, a fake podman and a fake Bot API (also inside the image build);
  an end-to-end test for a disposable host; ShellCheck, a secrets audit and the whole chain against a
  real Podman in CI.
