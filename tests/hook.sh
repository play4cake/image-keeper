#!/usr/bin/env bash
# EN: The host hook (host/image-keeper) against a fake podman and a fake Bot API: no root, no real
#   images, nothing is sent to the real Telegram. Needs bash 5, python3, curl, zstd, flock, tar.
# RU: Хук на хосте (host/image-keeper) с поддельным podman и поддельным Bot API: без root, без настоящих
#   образов, в настоящий Telegram ничего не уходит. Нужны bash 5, python3, curl, zstd, flock, tar.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d); port="${TEST_PORT:-8099}"
python3 tests/mock_bot_api.py "$port" "$tmp/tg.log" & mock=$!
trap 'kill "$mock" 2>/dev/null || true; rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/store" "$tmp/units" "$tmp/keep"
cp tests/fake-podman.sh "$tmp/bin/podman"
# EN: keep the test runs out of the system log
# RU: чтобы тесты не попадали в системный журнал
printf '#!/bin/sh\nexit 0\n' > "$tmp/bin/logger"
chmod +x "$tmp"/bin/*
export PATH="$tmp/bin:$PATH" FAKE_STORE="$tmp/store" IMAGE_KEEPER_ENV="$tmp/settings" TMPDIR="$tmp"
# EN: never the real alert gateway client of the machine the tests run on
# RU: никогда не настоящий клиент шлюза алертов с машины, где идут тесты
export IMAGE_KEEPER_TV_SEND="$tmp/none" IMAGE_KEEPER_TV_CONF="$tmp/none"
unset JOURNAL_STREAM
IK=host/image-keeper
for _ in $(seq 50); do curl -s -o /dev/null "http://127.0.0.1:$port/" -X POST -d text= && break; sleep 0.1; done

paths() { printf 'KEEP_DIR=%q\nQUADLET_DIR=%q\nLOCK_FILE=%q\nSTATE_DIR=%q\n' "$tmp/keep" "$tmp/units" "$tmp/lock" "$tmp/state"; }
# EN: settings [extra lines]: Telegram on, everything inside $tmp
# RU: settings [ещё строки]: Telegram включён, всё внутри $tmp
settings() {
  { paths
    printf 'TG_BOT_TOKEN=1:test\nTG_CHAT_ID=1\nTG_API_URL=http://127.0.0.1:%s\nHOST_LABEL=test-host\n' "$port"
    (( $# )) && printf '%s\n' "$@"; } > "$tmp/settings"
  chmod 600 "$tmp/settings"
}
fail()  { echo "FAIL: $*"; echo "--- telegram:"; cat "$tmp/tg.log"; exit 1; }
has()   { grep -qF -- "$1" "$tmp/tg.log" || fail "no message with \"$1\""; }
hasnt() { ! grep -qF -- "$1" "$tmp/tg.log" || fail "unexpected \"$1\""; }
count() { [[ "$(grep -cF -- "$1" "$tmp/tg.log")" == "$2" ]] || fail "expected $2 x \"$1\""; }
quiet() { : > "$tmp/tg.log"; }
full()  { if [[ "${1##*/}" == *:* ]]; then printf '%s' "$1"; else printf '%s:latest' "$1"; fi; }
enc()   { local s; s=$(full "$1"); s="${s//\//%}"; printf '%s' "${s//:/^}"; }
image() { printf '%s\n' "$2" > "$tmp/store/$(enc "$1")"; }       # image <name> <id> · image <имя> <id>
rmi()   { rm -f "$tmp/store/$(enc "$1")"; }
there() { [[ -f "$tmp/store/$(enc "$1")" ]]; }
idof()  { cat "$tmp/store/$(enc "$1")"; }
unit()  { mkdir -p "$(dirname "$tmp/units/$1")"; printf '[Container]\nImage=%s\n' "$2" > "$tmp/units/$1.container"; }
hex()   { printf '%064d' "$1"; }
# EN: manifest <name>...: manifest.json as podman save writes it, with these names
# RU: manifest <имя>...: manifest.json, как его пишет podman save, с этими именами
manifest() {
  local tags="" n
  for n in "$@"; do tags+="${tags:+,}\"$n\""; done
  printf '[{"Config":"%s.json","RepoTags":[%s],"Layers":["%s.tar","%s/layer.tar"]}]' "$(hex 1)" "$tags" "$(hex 2)" "$(hex 3)"
}
mkarchive() {  # mkarchive <file.tar.zst> <id> <manifest> · mkarchive <файл.tar.zst> <id> <манифест>
  local d; d=$(mktemp -d)
  printf '%s' "$3" > "$d/manifest.json"; printf '%s\n' "$2" > "$d/fake-id"
  tar -cf - -C "$d" manifest.json fake-id | zstd -q -f -o "$1"
  rm -rf "$d"
}
# EN: mkcopy <image> <id> [manifest]: a copy as the container writes it
# RU: mkcopy <образ> <id> [манифест]: копия, как её пишет контейнер
mkcopy() {
  local b="${1//\//_}"; b="$tmp/keep/${b//:/_}"
  mkarchive "$b.tar.zst" "$2" "${3:-$(manifest "$(full "$1")")}"
  printf '%s\n' "$2" > "$b.id"
}

settings

# EN: --- ensure: a missing image comes back from the copy, with a message; the next start is silent
# RU: --- ensure: пропавший образ возвращается из копии, с сообщением; следующий запуск молчит
image localhost/web:1 sha-web1; unit web localhost/web:1; mkcopy localhost/web:1 sha-web1
rmi localhost/web:1; quiet
$IK ensure web || fail "ensure web failed"
there localhost/web:1 || fail "the image was not loaded"
[[ "$(idof localhost/web:1)" == sha-web1 ]] || fail "a wrong image was loaded"
has "♻️ web: image localhost/web:1 was missing"; has "test-host · image-keeper"
quiet; $IK ensure web; hasnt "♻️"
[[ -z "$(find "$tmp" -maxdepth 1 -name 'image-keeper.*')" ]] || fail "the unpacked archive was left behind"
echo "ok: ensure loads a missing image"

# EN: --- units in subfolders, "Image = ..." with spaces and quotes, no tag = :latest in the name
# RU: --- юниты в подпапках, "Image = ..." с пробелами и кавычками, без тега = :latest в имени
mkdir -p "$tmp/units/sub"; printf '[Container]\nImage = "localhost/spaced"\n' > "$tmp/units/sub/spaced.container"
mkcopy localhost/spaced sha-sp; quiet
$IK ensure spaced; there localhost/spaced || fail "Image = \"...\" in a subfolder"; has "♻️ spaced"
printf "[Container]\nImage='localhost/quoted:1'\n" > "$tmp/units/quoted.container"; mkcopy localhost/quoted:1 sha-q
$IK ensure quoted; there localhost/quoted:1 || fail "Image='...'"
echo "ok: unit file forms"

# EN: --- ensure does nothing for registry images, digests, rootless units, unknown units and strange names
# RU: --- ensure ничего не делает для образов из реестра, digest, rootless-юнитов, неизвестных юнитов и странных имён
image docker.io/library/nginx:1 sha-nginx; unit proxy docker.io/library/nginx:1; rmi docker.io/library/nginx:1
unit pinned "localhost/web@sha256:$(hex 5)"
unit users/1000/rootless localhost/rootless:1; mkcopy localhost/rootless:1 sha-rl; quiet
for u in proxy pinned rootless no-such-unit 'bad;name'; do $IK ensure "$u" || fail "ensure must not fail for $u"; done
! there docker.io/library/nginx:1 || fail "ensure touched a registry image"
! there localhost/rootless:1 || fail "ensure loaded an image for a rootless unit"
[[ ! -s "$tmp/tg.log" ]] || fail "messages about units that are not ours"
rm -f "$tmp/units/pinned.container"
echo "ok: ensure leaves other units alone"

# --- a template unit: worker@3 -> worker@.container · юнит-шаблон: worker@3 -> worker@.container ---
unit 'worker@' localhost/worker:1; mkcopy localhost/worker:1 sha-w; quiet
$IK ensure worker@3; there localhost/worker:1 || fail "template unit"; has "♻️ worker@3"
echo "ok: template units"

# EN: --- no image and no copy: ensure fails, one loud message, a quiet one when the image is back;
#   the alert state is kept in STATE_DIR, not in the copies folder the container can write to
# RU: --- нет ни образа, ни копии: ensure завершается ошибкой, одно громкое сообщение и тихое, когда образ вернулся;
#   состояние алерта хранится в STATE_DIR, а не в папке копий, куда может писать контейнер
unit ghost localhost/ghost:1; quiet
if $IK ensure ghost; then fail "ensure must fail without image and copy"; fi
if $IK ensure ghost; then fail "ensure must fail without image and copy"; fi
count "❌ ghost" 1; has "there is no copy"
[[ -f "$tmp/state/start-ghost" && ! -e "$tmp/keep/.alerts" ]] || fail "the alert state is not in STATE_DIR"
image localhost/ghost:1 sha-g; $IK ensure ghost; has "✅ ghost: image localhost/ghost:1 is there again"
echo "ok: a start that can't be helped"

# --- a broken copy: ensure fails with its own message · битая копия: ensure завершается ошибкой со своим сообщением ---
unit broken localhost/broken:1; echo junk > "$tmp/keep/localhost_broken_1.tar.zst"; quiet
if $IK ensure broken; then fail "ensure must fail with a broken copy"; fi
has "❌ broken"; has "its copy did not load"
rm -f "$tmp/keep/localhost_broken_1.tar.zst" "$tmp/units/broken.container"
echo "ok: a broken copy"

# EN: --- the copies folder can be written by the container: a copy with another name in it, more than
#   one name, another image, another spelling of a key, or a link is never loaded
# RU: --- в папку копий может писать контейнер: копия с другим именем внутри, с несколькими
#   именами, с другим образом, с другой записью ключа или ссылка никогда не загружается
image localhost/victim:1 sha-victim; unit evil localhost/evil:1
c="\"Config\":\"$(hex 1).json\""
for m in "$(manifest localhost/victim:1)" \
         "$(manifest localhost/evil:1 localhost/victim:1)" \
         "[{$c,\"RepoTags\":[\"localhost/evil:1\"],\"Layers\":[],\"repotags\":[\"localhost/victim:1\"]}]" \
         "[{$c,\"RepoTags\":[\"localhost/evil:1\"],\"Layers\":[]},{$c,\"RepoTags\":[\"localhost/victim:1\"],\"Layers\":[]}]" \
         "[{$c,\"RepoTags\":[\"localhost/evil:1\"],\"Layers\":[],\"Repo\\u0054ags\":[\"localhost/victim:1\"]}]" \
         "[{$c,\"RepoTags\":[\"localhost/evil:1\"],\"Layers\":[],\"RepoTagſ\":[\"localhost/victim:1\"]}]"; do
  mkcopy localhost/evil:1 sha-evil "$m"; quiet
  if $IK ensure evil; then fail "a strange copy was loaded: $m"; fi
  [[ "$(idof localhost/victim:1)" == sha-victim ]] || fail "another image was replaced: $m"
  ! there localhost/evil:1 || fail "a strange copy was loaded: $m"
done
rm -f "$tmp/keep/localhost_evil_1.tar.zst"
mkarchive "$tmp/elsewhere.tar.zst" sha-evil "$(manifest localhost/evil:1)"
ln -s "$tmp/elsewhere.tar.zst" "$tmp/keep/localhost_evil_1.tar.zst"
if $IK ensure evil; then fail "a link was followed to a copy"; fi
rm -f "$tmp/keep/localhost_evil_1.tar.zst" "$tmp/elsewhere.tar.zst" "$tmp/units/evil.container"
echo "ok: only an archive of exactly the image of the unit is loaded"

# --- the repeat of a message that is still true · повтор сообщения, которое ещё актуально ---
settings ALERT_REPEAT_HOURS=1; quiet
echo $(( $(date +%s) - 7200 )) > "$tmp/state/start-ghost"; rmi localhost/ghost:1
if $IK ensure ghost; then fail "ensure must fail"; fi
count "❌ ghost" 1
image localhost/ghost:1 sha-g; $IK ensure ghost; settings
echo "ok: a message is repeated"

# EN: --- Telegram can't be reached during a start: the message waits in the outbox for the container
# RU: --- во время запуска Telegram недоступен: сообщение ждёт контейнер в папке outbox
settings "TG_API_URL=http://127.0.0.1:9"
rmi localhost/web:1; quiet; $IK ensure web
compgen -G "$tmp/keep/.outbox/*.msg" >/dev/null || fail "the message was not kept"
f=$(compgen -G "$tmp/keep/.outbox/*.msg" | head -n1)
[[ "$(head -n1 "$f")" == 1 ]] || fail "the outbox file must start with the loud flag"
if ! grep -qF "♻️ web" "$f" || ! grep -qF "⏳" "$f"; then fail "the outbox file has no text"; fi
# EN: ... but never through a link that the container could put in place of the outbox folder
# RU: ... но никогда не через ссылку, которую контейнер мог бы подложить вместо папки outbox
rm -rf "$tmp/keep/.outbox"; mkdir "$tmp/other"; ln -s "$tmp/other" "$tmp/keep/.outbox"
rmi localhost/web:1; $IK ensure web; there localhost/web:1 || fail "no restore with a strange outbox"
[[ -z "$(ls -A "$tmp/other")" ]] || fail "the message was written where the link points"
rm -f "$tmp/keep/.outbox"; settings
echo "ok: messages wait for the network"

# --- no Telegram settings: the same work, no messages · нет настроек Telegram: та же работа, без сообщений ---
paths > "$tmp/settings"
rmi localhost/web:1; quiet; $IK ensure web
there localhost/web:1 || fail "no restore without Telegram"
[[ ! -s "$tmp/tg.log" ]] || fail "a message without Telegram settings"
echo "ok: without Telegram"

# --- Russian · русский ---
settings UI_LANG=ru; rmi localhost/web:1; quiet; $IK ensure web
has "♻️ web: образ localhost/web:1 пропал"
echo "ok: ru"

# EN: --- settings are plain lines: nothing in them is run, and the environment of the unit does not count
# RU: --- настройки - простые строки: ничего из них не выполняется, а окружение юнита не учитывается
settings "HOST_LABEL=my host \$(touch $tmp/ran) \`touch $tmp/ran2\`" 'KEEP_REGEX="^localhost/"'
rmi localhost/web:1; quiet; $IK ensure web
[[ ! -e "$tmp/ran" && ! -e "$tmp/ran2" ]] || fail "a command in the settings was run"
# shellcheck disable=SC2016  # the text itself, not run: that is what is checked · сам текст, не запускается: это и проверяется
has 'my host $(touch'
# EN: --- HTML in the texts is escaped (bash 5.2+ would turn "<" into "<lt;" without shopt -u patsub_replacement)
# RU: --- HTML в текстах экранируется (bash 5.2+ превратил бы "<" в "<lt;" без shopt -u patsub_replacement)
settings "HOST_LABEL=a<b>&c"; rmi localhost/web:1; quiet; $IK ensure web
has 'a&lt;b&gt;&amp;c · image-keeper'; hasnt '<lt;'
echo "ok: html escaping"
settings; quiet
TG_API_URL=http://127.0.0.1:9 KEEP_DIR=/nonexistent $IK test >/dev/null || fail "the environment changed the settings"
has "✅ image-keeper works"
echo "ok: settings are only read"

# --- settings that others can write to are ignored · настройки, которые могут менять другие, не читаются ---
settings; chmod 666 "$tmp/settings"
out=$($IK test 2>&1 || true)
[[ "$out" == *"is ignored"* && "$out" == *"not set up"* ]] || fail "unsafe settings were read: $out"
settings
echo "ok: unsafe settings"

# --- status, test, version · команды status, test, version ---
image localhost/ghost:1 sha-g; mkcopy localhost/ghost:1 sha-g
image localhost/spaced sha-sp; image localhost/worker:1 sha-w; image localhost/web:1 sha-web1
$IK status >/dev/null || { $IK status; fail "status: everything is protected, exit must be 0"; }
image localhost/web:1 sha-web2
if $IK status >/dev/null; then fail "status: an old copy, exit must be 1"; fi
quiet; $IK test >/dev/null; has "✅ image-keeper works"
grep -q '^image-keeper [0-9]' <<<"$($IK version)" || fail "version"
echo "ok: status, test, version"

# EN: --- 1.1.0: the alert gateway (a fake tv-send): used when it is there, Telegram only when it fails
# RU: --- 1.1.0: шлюз алертов (поддельный tv-send): используется, если он есть, Telegram только при его сбое
# shellcheck disable=SC2016  # the script text itself: "$*" and ${FAKE_TV_RC} are for the fake tv-send · сам текст скрипта: "$*" и ${FAKE_TV_RC} нужны поддельному tv-send
printf '#!/bin/sh\nprintf "%%s|" "$*" >> "%s/tv.log"; cat >> "%s/tv.log"; echo >> "%s/tv.log"; exit "${FAKE_TV_RC:-0}"\n' \
  "$tmp" "$tmp" "$tmp" > "$tmp/bin/tv-send"
chmod +x "$tmp/bin/tv-send"; echo "TV_URL=x" > "$tmp/tv.env"
export IMAGE_KEEPER_TV_SEND="$tmp/bin/tv-send" IMAGE_KEEPER_TV_CONF="$tmp/tv.env"
settings; rmi localhost/web:1; quiet; : > "$tmp/tv.log"; $IK ensure web
grep -qF -- "-s image-keeper -l crit|♻️ web" "$tmp/tv.log" || { cat "$tmp/tv.log"; fail "no message through the gateway"; }
! grep -qF "· image-keeper</i>" "$tmp/tv.log" || fail "our footer went to the gateway (it signs itself)"
[[ ! -s "$tmp/tg.log" ]] || fail "sent twice: through the gateway and straight"
# EN: the gateway refused: straight
# RU: шлюз отказал: напрямую
rmi localhost/web:1; quiet; FAKE_TV_RC=2 $IK ensure web; has "♻️ web"
# EN: only the gateway, no bot
# RU: только шлюз, без бота
paths > "$tmp/settings"; rmi localhost/web:1; quiet; : > "$tmp/tv.log"; $IK ensure web
grep -qF "♻️ web" "$tmp/tv.log" || fail "gateway without a bot: no message"
[[ "$($IK test)" == "sent through the alert gateway" ]] || fail "test through the gateway"
grep -qF "image-keeper 1" "$tmp/tv.log" || fail "the test message has no version"
settings; export IMAGE_KEEPER_TV_SEND="$tmp/none"
echo "ok: alert gateway"

echo "hook: all tests passed"
