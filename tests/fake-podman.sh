#!/usr/bin/env bash
# A fake podman for the tests: an image is a file in $FAKE_STORE that holds its ID.
# Only what the hook uses: image inspect / image exists / load -i ARCHIVE.
# An archive is a real tar with manifest.json (as podman save writes it) and a file fake-id.
# Like the real podman load, it tags every name it finds in the manifest, and it reads the keys
# without regard to case (as Go does): a weak check in the hook would show up in the tests.
set -uo pipefail
store="${FAKE_STORE:?FAKE_STORE is not set}"
full() { if [[ "${1##*/}" == *:* ]]; then printf '%s' "$1"; else printf '%s:latest' "$1"; fi; }
file() { local s; s=$(full "$1"); s="${s//\//%}"; printf '%s/%s' "$store" "${s//:/^}"; }

case "${1:-} ${2:-}" in
  "image inspect")                     # podman image inspect --format '{{.Id}}' IMAGE
    img="${!#}"
    [[ -f "$(file "$img")" ]] || { echo "Error: $img: image not known" >&2; exit 125; }
    cat "$(file "$img")" ;;
  "image exists")                      # podman image exists IMAGE
    [[ -f "$(file "$3")" ]] ;;
  load*)                               # podman load -q -i ARCHIVE
    shift; in=""
    while (( $# )); do case "$1" in -i) in="$2"; shift 2 ;; *) shift ;; esac; done
    [[ -f "$in" ]] || { echo "Error: no archive" >&2; exit 125; }
    id=$(tar -xOf "$in" fake-id 2>/dev/null) || { echo "Error: not an archive" >&2; exit 125; }
    names=$(tar -xOf "$in" manifest.json 2>/dev/null | python3 -c 'import json, sys
for item in json.load(sys.stdin):
    for key, value in item.items():
        if key.lower() == "repotags":
            print("\n".join(value))') || { echo "Error: bad manifest" >&2; exit 125; }
    while IFS= read -r img; do
      [[ -n "$img" ]] || continue
      printf '%s\n' "$id" > "$(file "$img")"
      echo "Loaded image: $img"
    done <<<"$names" ;;
  *)
    echo "fake podman: not supported: $*" >&2; exit 125 ;;
esac
