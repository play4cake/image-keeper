#!/usr/bin/env bash
# EN: End-to-end test on a real host: root, rootful Podman with Quadlet, systemd, network for two small
#   base images. Use a disposable VM: it installs image-keeper, builds a local image, makes a Quadlet unit,
#   waits for the copy, deletes the image, starts the unit and checks that the image came back.
#   Then it removes everything it made.
#     sudo bash tests/real-podman.sh
# RU: Сквозной тест на настоящем хосте: root, Podman от root с Quadlet, systemd, сеть для двух маленьких
#   базовых образов. Берите одноразовую ВМ: он ставит image-keeper, собирает локальный образ, создаёт юнит Quadlet,
#   ждёт копию, удаляет образ, запускает юнит и проверяет, что образ вернулся.
#   Затем удаляет всё, что создал.
#     sudo bash tests/real-podman.sh
set -Eeuo pipefail
cd "$(dirname "$0")/.."
[[ $EUID -eq 0 ]] || { echo "run it as root on a disposable host" >&2; exit 1; }
for f in /usr/local/sbin/image-keeper /var/lib/image-keeper /etc/image-keeper.env /etc/container-notify.env \
         /etc/containers/systemd/image-keeper.container; do
  [[ ! -e "$f" ]] || { echo "$f exists: this host is in use, the test stops here" >&2; exit 1; }
done

IMG=localhost/image-keeper-test:1
UNIT=image-keeper-test
QF="/etc/containers/systemd/$UNIT.container"
COPY=/var/lib/image-keeper/localhost_image-keeper-test_1.tar.zst
[[ ! -e "$QF" ]] || { echo "$QF exists, the test stops here" >&2; exit 1; }
ctx=$(mktemp -d)

fail() {
  echo "FAIL: $*" >&2
  journalctl -u image-keeper --since "-10min" --no-pager | tail -n 20 >&2
  journalctl -t image-keeper --since "-10min" --no-pager | tail -n 10 >&2
  exit 1
}
cleanup() {
  systemctl stop "$UNIT" 2>/dev/null || true
  rm -f "$QF"
  ./install.sh --uninstall >/dev/null 2>&1 || true
  podman rmi -f "$IMG" >/dev/null 2>&1 || true
  rm -rf /var/lib/image-keeper /etc/image-keeper.env "$ctx"
}
trap cleanup EXIT

printf 'FROM docker.io/library/busybox:1.37\nCMD ["sleep", "3600"]\n' > "$ctx/Containerfile"
podman build -q -t "$IMG" "$ctx" >/dev/null
mkdir -p /etc/containers/systemd
printf '[Container]\nImage=%s\nExec=sleep 3600\n\n[Service]\nRestart=no\n' "$IMG" > "$QF"

./install.sh
# EN: not in a pipe: grep -q would cut it (pipefail)
# RU: не в конвейере: grep -q оборвал бы его (pipefail)
unit_text=$(systemctl cat "$UNIT" 2>/dev/null || true)
grep -q 'image-keeper ensure' <<<"$unit_text" || fail "Quadlet does not apply container.d drop-ins here"
systemctl is-active -q image-keeper || fail "the image-keeper container is not running"
podman exec image-keeper python -m image_keeper healthcheck || fail "image-keeper is not healthy"
for _ in $(seq 120); do [[ -f "$COPY" ]] && break; sleep 1; done
[[ -f "$COPY" ]] || fail "no copy 2 minutes after the install"
echo "ok: the container saved the copy"

# EN: ask_proxy <request line>: the status code the proxy answers image-keeper with
# RU: ask_proxy <строка запроса>: код ответа, который прокси даёт image-keeper
ask_proxy() {
  podman exec image-keeper python -c 'import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect("/proxy/podman.sock")
s.sendall(sys.argv[1].encode() + b"\r\nHost: x\r\n\r\n"); print(s.recv(64).split()[1].decode())' "$1"
}
for r in "GET /containers/json HTTP/1.1" "GET /events HTTP/1.1" "POST /images/json HTTP/1.1"; do
  [[ "$(ask_proxy "$r")" == 403 ]] || fail "the proxy let through: $r"
done
[[ "$(ask_proxy "GET /images/json HTTP/1.1")" == 200 ]] || fail "the proxy does not give the list of images"
[[ "$(podman inspect image-keeper-proxy --format '{{.HostConfig.NetworkMode}}')" == none ]] || fail "the proxy has a network"
echo "ok: the proxy gives images only and has no network"

podman rmi -f "$IMG" >/dev/null
systemctl start "$UNIT" || fail "the unit did not start"
podman image exists "$IMG" || fail "the image was not loaded"
log_text=$(journalctl -t image-keeper --since "-5min" --no-pager 2>/dev/null || true)
grep -q 'was missing, loaded from the copy' <<<"$log_text" || fail "no log line about the load"
echo "ok: the unit started with the image from the copy"

image-keeper status || fail "status"
echo "real podman: all tests passed"
