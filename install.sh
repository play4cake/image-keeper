#!/usr/bin/env bash
# Installs or updates image-keeper on this host (root, rootful Podman with Quadlet):
#   the image localhost/image-keeper:<version>  built here (the tests run during the build)
#   quadlet/*                                    -> /etc/containers/systemd/ (the service, its proxy, a network, a volume)
#   host/image-keeper                            -> /usr/local/sbin/image-keeper (the hook, loads lost images)
#   quadlet/50-image-keeper.conf                 -> /etc/containers/systemd/container.d/ (the hook before every container)
#   settings: /etc/image-keeper.env (created if missing), on top of /etc/container-notify.env if that exists
#   podman.socket is enabled if it is not (the proxy talks to Podman through it)
#
#   sudo ./install.sh              install or update; only the two image-keeper containers are restarted
#   sudo ./install.sh --uninstall  remove the containers, units and hook; copies, settings and image stay
set -Eeuo pipefail

QUADLET_DIR="/etc/containers/systemd"
DROPIN_DIR="$QUADLET_DIR/container.d"
BIN="/usr/local/sbin/image-keeper"
LINK="/usr/sbin/image-keeper"           # sudo on RHEL-like systems does not look into /usr/local/sbin
KEEP_DIR="/var/lib/image-keeper"
OWN_ENV="/etc/image-keeper.env"
SHARED_ENV="/etc/container-notify.env"
UNITS=(image-keeper-proxy image-keeper)
QFILES=(image-keeper.network image-keeper-proxy.volume image-keeper-proxy.container image-keeper.container)

UNINSTALL=0
for arg in "$@"; do
  case "$arg" in
    --uninstall) UNINSTALL=1 ;;
    -h|--help)   sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)           echo "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "run it as root: sudo ./install.sh" >&2; exit 1; }
command -v systemctl >/dev/null || { echo "systemd is needed" >&2; exit 1; }
command -v podman >/dev/null || { echo "podman is not installed" >&2; exit 1; }
cd "$(dirname "$0")"

if (( UNINSTALL )); then
  for u in "${UNITS[@]}"; do systemctl stop "$u.service" 2>/dev/null || true; done
  for f in "${QFILES[@]}"; do rm -f "${QUADLET_DIR:?}/$f"; done
  rm -f "$DROPIN_DIR/50-image-keeper.conf"
  rmdir "$DROPIN_DIR" 2>/dev/null || true
  [[ -L "$LINK" ]] && rm -f "$LINK"
  rm -f "$BIN"
  systemctl daemon-reload
  podman volume rm -f image-keeper-proxy >/dev/null 2>&1 || true     # it held only the proxy socket
  echo "Removed. The copies are still in $KEEP_DIR, the settings in $OWN_ENV (if any),"
  echo "the image in podman: delete them if you don't need them."
  exit 0
fi

(( BASH_VERSINFO[0] >= 5 )) || { echo "bash 5 is needed" >&2; exit 1; }
need=()
command -v zstd  >/dev/null || need+=(zstd)
command -v curl  >/dev/null || need+=(curl)
command -v flock >/dev/null || need+=(util-linux)
if (( ${#need[@]} )); then
  echo "==> installing: ${need[*]}"
  if   command -v dnf     >/dev/null; then dnf install -y "${need[@]}"
  elif command -v apt-get >/dev/null; then apt-get update -qq || true; apt-get install -y "${need[@]}"
  fi
  for tool in zstd curl flock; do command -v "$tool" >/dev/null || { echo "please install: $tool" >&2; exit 1; }; done
fi
systemctl is-active -q podman.socket || systemctl enable --now podman.socket

VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' image_keeper/__init__.py)
[[ -n "$VERSION" ]] || { echo "can't read the version from image_keeper/__init__.py" >&2; exit 1; }
IMAGE="localhost/image-keeper:$VERSION"

echo "==> building $IMAGE (the tests run inside the build)"
old_id=$(podman image inspect --format '{{.Id}}' "$IMAGE" 2>/dev/null || true)
podman build -q --format docker -t "$IMAGE" . >/dev/null   # docker format keeps the HEALTHCHECK
new_id=$(podman image inspect --format '{{.Id}}' "$IMAGE")

echo "==> the hook $BIN"
install -m 755 host/image-keeper "$BIN"
[[ -e "$LINK" ]] || ln -s "$BIN" "$LINK"
install -d -m 700 "$KEEP_DIR"
install -d -m 755 "$QUADLET_DIR" "$DROPIN_DIR"
install -m 644 quadlet/50-image-keeper.conf "$DROPIN_DIR/50-image-keeper.conf"

if [[ ! -f "$OWN_ENV" ]]; then
  {
    echo "# image-keeper settings, see image-keeper.env.example."
    if [[ -f "$SHARED_ENV" ]]; then echo "# Telegram: the bot of $SHARED_ENV; anything set here wins."
    else echo "# Without TG_BOT_TOKEN and TG_CHAT_ID nothing is sent."; fi
    echo "UI_LANG=en"
  } > "$OWN_ENV"
fi
chmod 600 "$OWN_ENV"
drop_shared=()
if [[ -f "$SHARED_ENV" ]]; then echo "==> settings: $SHARED_ENV + $OWN_ENV"
else echo "==> settings: $OWN_ENV"; drop_shared=(-e "\\|^EnvironmentFile=$SHARED_ENV\$|d"); fi
HOST_TZ=$(timedatectl show -p Timezone --value 2>/dev/null || true)
[[ "$HOST_TZ" =~ ^[A-Za-z0-9_+/-]+$ ]] || HOST_TZ=UTC

echo "==> Quadlet units"
changed=0
put() {   # put <source> <target>: write only if different; remembers that something changed
  local tmp; tmp=$(mktemp)
  sed -e "s|@VERSION@|$VERSION|g" -e "s|@TZ@|$HOST_TZ|g" "${drop_shared[@]}" "$1" > "$tmp"
  if [[ -f "$2" ]] && cmp -s "$tmp" "$2"; then rm -f "$tmp"; return 0; fi
  install -m 644 "$tmp" "$2"; rm -f "$tmp"; changed=1
}
for f in "${QFILES[@]}"; do
  put "quadlet/$f" "$QUADLET_DIR/$f"
done
if command -v restorecon >/dev/null; then            # only what this script wrote
  restorecon -F "$BIN" "$DROPIN_DIR/50-image-keeper.conf" "${QFILES[@]/#/$QUADLET_DIR/}" 2>/dev/null || true
  restorecon -RF "$KEEP_DIR" 2>/dev/null || true
fi

QUADLET=""
for q in /usr/libexec/podman/quadlet /usr/lib/podman/quadlet; do [[ -x "$q" ]] && QUADLET="$q" && break; done
[[ -n "$QUADLET" ]] || { echo "the quadlet generator was not found: is this Podman too old for Quadlet?" >&2; exit 1; }
# the units it prints can hold settings of other units (passwords in Environment=): only its errors are shown
qerr=$(mktemp)
generated=$("$QUADLET" -dryrun 2>"$qerr") || { tail -20 "$qerr" >&2; rm -f "$qerr"; echo "quadlet -dryrun failed" >&2; exit 1; }
rm -f "$qerr"
if ! grep -q 'image-keeper ensure' <<<"$generated"; then
  echo "warning: Quadlet did not take $DROPIN_DIR/50-image-keeper.conf (this Podman may not support" >&2
  echo "         container.d drop-ins). Copies are saved, but nothing loads them before a start." >&2
fi
systemctl daemon-reload

for u in "${UNITS[@]}"; do
  if (( changed )) || ! systemctl is-active -q "$u.service" || [[ "$old_id" != "$new_id" ]]; then   # both run this image
    systemctl restart "$u.service"
  fi
done
echo "Done. The first copies are being saved now:"
echo "  journalctl -u image-keeper -f      image-keeper status      podman exec image-keeper python -m image_keeper send-test"
