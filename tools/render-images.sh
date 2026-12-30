#!/usr/bin/env bash
# EN: Renders docs/*.svg to PNG with headless Chrome (no network, local fonts only).
#   Usage: tools/render-images.sh   (needs google-chrome or chromium)
#   The animated SVG (docs/terminal-restore.svg) is rendered with prefers-reduced-motion: the PNG shows the last frame.
#   docs/badges/*.svg are used as SVG and are not rendered.
# RU: Рисует PNG из docs/*.svg в Chrome без окна (без сети, только местные шрифты).
#   Запуск: tools/render-images.sh   (нужен google-chrome или chromium)
#   Анимированный SVG (docs/terminal-restore.svg) рисуется с prefers-reduced-motion: в PNG попадает последний кадр.
#   docs/badges/*.svg используются как SVG и не рисуются.
set -euo pipefail
cd "$(dirname "$0")/../docs"
CHROME="$(command -v google-chrome || command -v chromium || command -v chromium-browser)"
# EN: Basic password store (no unlock prompts), no first-run dialogs, no scrollbars.
# RU: Простое хранилище паролей (без запросов на разблокировку), без окон первого запуска и полос прокрутки.
FLAGS=(--headless=new --disable-gpu --no-first-run --password-store=basic --use-mock-keychain --hide-scrollbars
  --force-prefers-reduced-motion)
[ -n "${CI:-}" ] && FLAGS+=(--no-sandbox)
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
for f in *.svg; do
  w=$(grep -o 'width="[0-9]*"' "$f" | head -1 | tr -dc 0-9)
  h=$(grep -o 'height="[0-9]*"' "$f" | head -1 | tr -dc 0-9)
  printf '<html><body style="margin:0;background:transparent">%s</body></html>' "$(cat "$f")" > "$tmp/p.html"
  timeout 60 "$CHROME" "${FLAGS[@]}" --default-background-color=00000000 \
    --user-data-dir="$tmp/profile" --screenshot="$PWD/${f%.svg}.png" --window-size="$w,$h" "file://$tmp/p.html" >/dev/null 2>&1
  echo "${f%.svg}.png ${w}x${h}"
done
