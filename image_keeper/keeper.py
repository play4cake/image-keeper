"""EN: One pass: which images the units need, which copies are old, save the changed ones, tidy up, alert.
RU: Один проход: какие образы нужны юнитам, какие копии устарели, сохранить изменившиеся, убрать лишнее, предупредить.
"""

import glob
import json
import logging
import os
import subprocess
import threading
import time

from .podman import ApiError

log = logging.getLogger("image-keeper")

# EN: in KEEP_DIR: which file each copy comes from
# RU: в KEEP_DIR: из какого файла взята каждая копия
SOURCES_FILE = "sources.json"


def copy_name(image):
    """EN: localhost/web:1.2 -> localhost_web_1.2 (the same rule as the host hook, so both find one file).
    RU: localhost/web:1.2 -> localhost_web_1.2 (то же правило, что в хуке на хосте, чтобы оба находили один файл).
    """
    return image.replace("/", "_").replace(":", "_")


def lookup_name(image):
    """EN: The tag Podman lists for an Image= value: no tag means :latest.
    RU: Тег, под которым Podman показывает значение Image=: без тега значит :latest.
    """
    if "@" in image:
        return image
    last = image.rsplit("/", 1)[-1]
    return image if ":" in last else image + ":latest"


def unit_files(quadlet_dir, errors=None):
    """EN: Every .container under the Quadlet folder, except users/ (units of rootless users). Folders that
      can't be listed go to errors: path -> exception.
    RU: Все .container в папке Quadlet, кроме users/ (юниты rootless-пользователей). Папки, которые
      не удалось прочитать, попадают в errors: путь -> исключение.
    """
    found = []
    skip = os.path.join(quadlet_dir, "users")

    def failed(exc):
        if errors is not None:
            errors[exc.filename] = exc

    for root, dirs, files in os.walk(quadlet_dir, onerror=failed, followlinks=False):
        dirs[:] = [d for d in dirs if os.path.join(root, d) != skip]
        found += [os.path.join(root, f) for f in files if f.endswith(".container")]
    return sorted(found)


def image_of(path):
    """EN: The value of the last Image= line, without quotes.
    RU: Значение последней строки Image=, без кавычек.
    """
    image = ""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            if sep and key.strip() == "Image":
                parts = value.strip().split()
                image = parts[0] if parts else ""
    if len(image) >= 2 and image[0] == image[-1] and image[0] in "'\"":
        image = image[1:-1]
    return image


class Keeper:
    def __init__(self, cfg, api, notifier, clock=time.time):
        self.cfg = cfg
        self.api = api
        self.n = notifier
        self.clock = clock
        self.lock = threading.Lock()
        self.started = clock()
        # EN: the loop is alive (also moves during a long save)
        # RU: цикл жив (обновляется и во время долгого сохранения)
        self.beat = 0.0
        # EN: the last list of images came from the API
        # RU: последний список образов получен от API
        self.api_ok = False
        self.api_failing_since = None
        self.units_ok = False
        self._told_no_units = False
        self.last_pass = 0.0
        self.last_duration = 0.0
        self.saves = 0
        self.save_errors = 0
        self.passes = 0
        self.free_bytes = -1
        # EN: image -> the files that name it, from the last pass
        # RU: образ -> файлы, где он назван, с последнего прохода
        self.seen = {}
        # EN: files and folders that could not be read in the last pass
        # RU: файлы и папки, которые не удалось прочитать в последнем проходе
        self.unread = set()
        self.held = set()               # copies kept only because of them · копии, оставленные только из-за них
        self.sources = None             # copy name -> files, see _load_sources · имя копии -> файлы, см. _load_sources
        # EN: image -> {"present", "copy_bytes", "copy_time", "up_to_date", "has_copy"}
        # RU: образ -> {"present", "copy_bytes", "copy_time", "up_to_date", "has_copy"}
        self.images = {}

    def touch(self):
        self.beat = self.clock()

    # --- reading · чтение -------------------------------------------------------------------------
    def wanted(self):
        self.seen = {}
        errors = {}
        for path in unit_files(self.cfg.quadlet_dir, errors):
            try:
                image = image_of(path)
            except OSError as exc:
                errors[path] = exc
                continue
            # EN: not foo.image / foo.build of Quadlet, and not name@sha256:... (no tag to load it back under)
            # RU: не foo.image / foo.build из Quadlet и не name@sha256:... (нет тега, под которым загрузить обратно)
            if image and not image.endswith((".image", ".build")) and "@" not in image \
                    and self.cfg.keep_regex.search(image):
                self.seen.setdefault(image, set()).add(path)
        self._note_unread(errors)
        return sorted(self.seen)

    # --- which file each copy comes from · из какого файла каждая копия ---------------------------
    def _load_sources(self):
        """EN: copy name -> the files its image was seen in. Kept on disk, so it survives a restart.
        RU: имя копии -> файлы, в которых встречался её образ. Хранится на диске, поэтому переживает перезапуск.
        """
        try:
            with open(os.path.join(self.cfg.keep_dir, SOURCES_FILE), encoding="utf-8") as f:
                data = json.load(f)
            return {str(k): [str(p) for p in v] for k, v in data.items() if isinstance(v, list)}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, AttributeError) as exc:
            log.warning("can't use %s, starting a new one: %s", SOURCES_FILE, exc)
            return {}

    def _save_sources(self, sources):
        if sources == self.sources:
            return
        path = os.path.join(self.cfg.keep_dir, SOURCES_FILE)
        try:
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(sources, f, indent=1, sort_keys=True)
            os.replace(path + ".tmp", path)
        except OSError as exc:
            log.warning("can't write %s: %s", path, exc)
        self.sources = sources

    def _note_unread(self, errors):
        """EN: Remember what could not be read in this pass; each path is logged once, not every minute.
        RU: Запомнить, что не удалось прочитать в этом проходе; о каждом пути пишем в журнал один раз, а не каждую минуту.
        """
        for path, exc in sorted(errors.items()):
            if path not in self.unread:
                log.warning("can't read %s: %s", path, exc)
        self.unread = set(errors)

    def _is_unread(self, path):
        return any(path == u or path.startswith(u.rstrip(os.sep) + os.sep) for u in self.unread)

    def _may_be_needed(self, name):
        """EN: A copy that no file asks for now, while some files can't be read: it goes only if the files it
          came from are known and none of them is among the unreadable ones.
        RU: Копия, которую сейчас не просит ни один файл, когда часть файлов не читается: она удаляется, только если файлы,
          из которых она взята, известны и ни одного из них нет среди нечитаемых.
        """
        if not self.unread:
            return False
        known = self.sources.get(name)
        return known is None or any(self._is_unread(p) for p in known)

    def base(self, image):
        return os.path.join(self.cfg.keep_dir, copy_name(image))

    @staticmethod
    def read_id(path):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    # --- writing · запись -------------------------------------------------------------------------
    def save(self, image, image_id):
        """EN: podman save (through the API) | zstd -> .tmp, then rename; the .id file last.
        RU: podman save (через API) | zstd -> .tmp, затем переименование; файл .id последним.
        """
        base = self.base(image)
        tmp = base + ".tmp.tar.zst"
        cmd = ["zstd", "-q", "-f", f"-{self.cfg.zstd_level}", "-T2", "-o", tmp]
        started = self.clock()
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as exc:
            log.error("can't run zstd: %s", exc)
            return False
        try:
            size = self.api.export(lookup_name(image), proc.stdin, beat=self.touch)
            proc.stdin.close()
            rc = proc.wait(timeout=self.cfg.save_timeout)
            err = proc.stderr.read(300).decode("utf-8", "replace").strip()
        except (ApiError, OSError, subprocess.TimeoutExpired) as exc:
            proc.kill()
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.wait()
            self._remove(tmp)
            log.error("could not save a copy of %s: %s", image, exc)
            return False
        finally:
            if proc.stderr:
                proc.stderr.close()
        if rc != 0:
            self._remove(tmp)
            log.error("could not save a copy of %s: zstd exit %s %s", image, rc, err)
            return False
        try:
            os.replace(tmp, base + ".tar.zst")
            with open(base + ".id.tmp", "w", encoding="utf-8") as f:
                f.write(image_id + "\n")
            os.replace(base + ".id.tmp", base + ".id")
        except OSError as exc:
            self._remove(tmp)
            log.error("could not save a copy of %s: %s", image, exc)
            return False
        log.info("copy saved: %s (%s, %.1f MB raw, %.1f MB on disk, %.0f s)", image, image_id[:12],
                 size / 1e6, os.path.getsize(base + ".tar.zst") / 1e6, self.clock() - started)
        return True

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except OSError:
            pass

    # --- one pass · один проход -------------------------------------------------------------------
    def run_once(self):
        t = self.n.t
        started = self.clock()
        self.touch()
        os.makedirs(self.cfg.keep_dir, mode=0o700, exist_ok=True)
        for pattern in ("*.tmp.tar.zst", "*.id.tmp", SOURCES_FILE + ".tmp",
                        "*.tmp.tar"):       # *.tmp.tar: the old bash script · *.tmp.tar: старый bash-скрипт
            for leftover in glob.glob(os.path.join(self.cfg.keep_dir, pattern)):
                self._remove(leftover)        # from a run that was killed · от запуска, который был убит
        if self.sources is None:
            self.sources = self._load_sources()
        self.n.flush()

        self.units_ok = os.path.isdir(self.cfg.quadlet_dir)
        if not self.units_ok and not self._told_no_units:
            log.error("no folder %s: mount the Quadlet folder there (read only)", self.cfg.quadlet_dir)
        self._told_no_units = not self.units_ok
        wanted = self.wanted() if self.units_ok else []

        try:
            tags = self.api.images()
        except ApiError as exc:
            self._api_down(str(exc))
            self._finish(started)
            return False
        self._api_up()

        low = False
        try:
            st = os.statvfs(self.cfg.keep_dir)
            free_mb = st.f_bavail * st.f_frsize // (1024 * 1024)
            self.free_bytes = st.f_bavail * st.f_frsize
        except OSError:
            free_mb = None
        if free_mb is not None:
            if self.cfg.min_free_mb and free_mb < self.cfg.min_free_mb:
                low = True
                log.warning("low disk space: %s MB free, copies are not updated (MIN_FREE_MB=%s)", free_mb, self.cfg.min_free_mb)
                self.n.raise_alert("disk", t(
                    f"⚠️ Low disk space: {free_mb} MB free for the copies. Copies of images are not updated until there is at least {self.cfg.min_free_mb} MB.",
                    f"⚠️ Мало места: под копии свободно {free_mb} МБ. Копии образов не обновляются, пока не будет хотя бы {self.cfg.min_free_mb} МБ."))
            else:
                self.n.resolve("disk", t(
                    f"✅ There is disk space again ({free_mb} MB free), copies of images are updated.",
                    f"✅ Место снова есть (свободно {free_mb} МБ), копии образов обновляются."))

        state = {}
        # EN: copy name -> the image that has it
        # RU: имя копии -> образ, которому она принадлежит
        owners = {}
        clashed = set()
        for image in wanted:
            self.touch()
            base = self.base(image)
            key = copy_name(image)
            if owners.setdefault(key, image) != image:
                # EN: localhost/a/b:1 and localhost/a_b:1 would write one file: keep only the first one
                # RU: localhost/a/b:1 и localhost/a_b:1 писали бы в один файл: сохраняем только первый
                log.error("%s and %s would share one copy file (%s): %s is not kept", owners[key], image, key, image)
                clashed.add(key)
                self.n.raise_alert("clash-" + key, t(
                    f"⚠️ {owners[key]} and {image} would share one copy file, so {image} is not kept. Rename one of the images.",
                    f"⚠️ {owners[key]} и {image} попали бы в один файл копии, поэтому {image} не сохраняется. Переименуйте один из образов."))
                state[image] = {"present": bool(tags.get(lookup_name(image))), "copy_bytes": 0, "copy_time": 0.0,
                                "up_to_date": False, "has_copy": False}
                continue
            image_id = tags.get(lookup_name(image), "")
            has_copy = os.path.isfile(base + ".tar.zst")
            up_to_date = has_copy and bool(image_id) and self.read_id(base + ".id") == image_id
            if image_id and not up_to_date and not low:
                if self.save(image, image_id):
                    self.saves += 1
                    has_copy = up_to_date = True
                    self.n.resolve("save-" + key, t(f"✅ The copy of {image} is saved again.",
                                                    f"✅ Копия {image} снова сохранена."))
                else:
                    self.save_errors += 1
                    self.n.raise_alert("save-" + key, t(
                        f"⚠️ Could not save a copy of {image}. If the image is lost now, there is nothing to restore it from. Details: the log of the image-keeper container.",
                        f"⚠️ Не удалось сохранить копию {image}. Если образ сейчас пропадёт, восстановить его будет не из чего. Подробности - в журнале контейнера image-keeper."))
            if image_id and up_to_date:
                self.n.resolve("lost-" + key, t(f"✅ {image} is back, its copy is saved.",
                                                f"✅ {image} снова есть, копия сохранена."))
            if not image_id and not has_copy:
                log.warning("no image %s and no copy of it", image)
                self.n.raise_alert("lost-" + key, t(
                    f"⚠️ {image} is used by a unit, but there is no such image and no copy. The container will not start after a restart: rebuild the image.",
                    f"⚠️ {image} нужен юниту, но такого образа нет, и копии нет. После перезапуска контейнер не поднимется: пересоберите образ."))
            copy_bytes, copy_time = 0, 0.0
            if has_copy:
                try:
                    copy_bytes = os.path.getsize(base + ".tar.zst")
                    copy_time = os.path.getmtime(base + ".tar.zst")
                except OSError:
                    pass
            state[image] = {"present": bool(image_id), "copy_bytes": copy_bytes, "copy_time": copy_time,
                            "up_to_date": up_to_date, "has_copy": has_copy}

        for key, image in owners.items():
            if key not in clashed:
                self.n.resolve("clash-" + key, t(f"✅ The copy file of {image} belongs to one image again.",
                                                 f"✅ Файл копии {image} снова принадлежит одному образу."))

        # EN: An empty list more likely means the units are being rewritten right now than that every unit
        #   is gone, so then nothing is deleted.
        # RU: Пустой список скорее значит, что юниты прямо сейчас переписывают, а не что все юниты
        #   исчезли, поэтому тогда ничего не удаляется.
        if wanted:
            keep = {copy_name(i) for i in wanted}
            held = set()
            for path in glob.glob(os.path.join(self.cfg.keep_dir, "*.tar.zst")):
                name = os.path.basename(path)[: -len(".tar.zst")]
                if name not in keep and self._may_be_needed(name):
                    held.add(name)
                elif name not in keep:
                    self._remove(path)
                    self._remove(path[: -len(".tar.zst")] + ".id")
                    log.info("copy removed, no unit uses this image any more: %s", name)
            if held != self.held:
                for name in sorted(held - self.held):
                    log.warning("copy kept, a file that may name this image can't be read: %s", name)
                self.held = held
            sources = {copy_name(i): sorted(p | {o for o in self.sources.get(copy_name(i), []) if self._is_unread(o)})
                       for i, p in self.seen.items()}
            sources.update({n: self.sources[n] for n in (held | keep) - set(sources) if n in self.sources})
            self._save_sources(sources)
            self.n.forget(keep | held)
        elif self.units_ok:
            log.info("no units with images matching KEEP_REGEX: old copies are left as they are")

        with self.lock:
            self.images = state
        self._finish(started)
        return True

    def _finish(self, started):
        self.passes += 1
        self.last_pass = self.clock()
        self.last_duration = self.last_pass - started
        self.touch()

    def _api_down(self, error):
        t = self.n.t
        now = self.clock()
        if self.api_ok or self.api_failing_since is None:
            log.error("%s", error)
            self.api_failing_since = self.api_failing_since or now
        self.api_ok = False
        if now - self.api_failing_since >= self.cfg.api_alert_minutes * 60:
            self.n.raise_alert("api", t(
                f"⚠️ image-keeper can't read the list of images ({error}). Copies are not updated.",
                f"⚠️ image-keeper не может прочитать список образов ({error}). Копии не обновляются."))

    def _api_up(self):
        if not self.api_ok and self.api_failing_since is not None:
            log.info("Podman API is back")
        self.api_ok = True
        self.api_failing_since = None
        self.n.resolve("api", self.n.t("✅ image-keeper reads the list of images again.",
                                       "✅ image-keeper снова читает список образов."))

    # --- health and metrics · проверка здоровья и метрики -----------------------------------------
    def healthy(self):
        """EN: Alive and the API answered on the last try. It turns healthy as soon as the first list of
          images is read, before the first copies are saved: those may take minutes on a new host.
        RU: Цикл жив, и при последней попытке API ответил. Здоров сразу, как только прочитан первый список
          образов, до сохранения первых копий: на новом хосте это может занять минуты.
        """
        fresh = self.clock() - self.beat < self.cfg.poll_seconds * 3 + 60
        return self.api_ok and fresh

    def metrics(self, version):
        def esc(value):
            return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

        with self.lock:
            images = dict(self.images)
        lines = [
            "# HELP image_keeper_info Version of image-keeper.",
            "# TYPE image_keeper_info gauge",
            f'image_keeper_info{{version="{esc(version)}"}} 1',
            "# HELP image_keeper_up 1 if the last pass could read the Podman API.",
            "# TYPE image_keeper_up gauge",
            f"image_keeper_up {1 if self.api_ok else 0}",
            "# HELP image_keeper_images Images used by the units.",
            "# TYPE image_keeper_images gauge",
            f"image_keeper_images {len(images)}",
            "# HELP image_keeper_image_protected 1 if the unit can start: an up-to-date copy, or no image but a copy.",
            "# TYPE image_keeper_image_protected gauge",
        ]
        for image, s in sorted(images.items()):
            ok = s["up_to_date"] or (not s["present"] and s["has_copy"])
            lines.append(f'image_keeper_image_protected{{image="{esc(image)}"}} {1 if ok else 0}')
        lines += ["# HELP image_keeper_image_present 1 if the image is in the Podman storage.",
                  "# TYPE image_keeper_image_present gauge"]
        for image, s in sorted(images.items()):
            lines.append(f'image_keeper_image_present{{image="{esc(image)}"}} {1 if s["present"] else 0}')
        lines += ["# HELP image_keeper_copy_bytes Size of the copy on disk.",
                  "# TYPE image_keeper_copy_bytes gauge"]
        for image, s in sorted(images.items()):
            lines.append(f'image_keeper_copy_bytes{{image="{esc(image)}"}} {s["copy_bytes"]}')
        lines += ["# HELP image_keeper_copy_timestamp_seconds When the copy was written.",
                  "# TYPE image_keeper_copy_timestamp_seconds gauge"]
        for image, s in sorted(images.items()):
            lines.append(f'image_keeper_copy_timestamp_seconds{{image="{esc(image)}"}} {s["copy_time"]:.0f}')
        lines += [
            "# HELP image_keeper_saves_total Copies saved since the start.",
            "# TYPE image_keeper_saves_total counter",
            f"image_keeper_saves_total {self.saves}",
            "# HELP image_keeper_save_errors_total Copies that could not be saved since the start.",
            "# TYPE image_keeper_save_errors_total counter",
            f"image_keeper_save_errors_total {self.save_errors}",
            "# HELP image_keeper_last_pass_timestamp_seconds End of the last pass.",
            "# TYPE image_keeper_last_pass_timestamp_seconds gauge",
            f"image_keeper_last_pass_timestamp_seconds {self.last_pass:.0f}",
            "# HELP image_keeper_last_pass_duration_seconds How long the last pass took.",
            "# TYPE image_keeper_last_pass_duration_seconds gauge",
            f"image_keeper_last_pass_duration_seconds {self.last_duration:.3f}",
            "# HELP image_keeper_disk_free_bytes Free space where the copies are.",
            "# TYPE image_keeper_disk_free_bytes gauge",
            f"image_keeper_disk_free_bytes {self.free_bytes}",
            "# HELP image_keeper_alerts_active Problems that were reported and are not over.",
            "# TYPE image_keeper_alerts_active gauge",
            f"image_keeper_alerts_active {self.n.active()}",
            "# HELP image_keeper_outbox_messages Telegram messages that wait for the network.",
            "# TYPE image_keeper_outbox_messages gauge",
            f"image_keeper_outbox_messages {self.n.waiting()}",
            "# HELP image_keeper_telegram_sent_total Telegram messages sent since the start.",
            "# TYPE image_keeper_telegram_sent_total counter",
            f"image_keeper_telegram_sent_total {self.n.sent}",
            "# HELP image_keeper_telegram_failed_total Telegram messages that failed since the start.",
            "# TYPE image_keeper_telegram_failed_total counter",
            f"image_keeper_telegram_failed_total {self.n.failed}",
        ]
        return "\n".join(lines) + "\n"
