#!/usr/bin/env bash
# EN: Looks for things that must never be published: keys, tokens, passwords, e-mail addresses,
#   public IP addresses, home-folder paths. Scans the git-tracked files (or all files if this is not
#   a git checkout). Add your own regex with AUDIT_EXTRA='word1|word2'.
# RU: Ищет то, что нельзя публиковать: ключи, токены, пароли, адреса почты,
#   публичные IP-адреса, пути домашних папок. Проверяет файлы из git (или все файлы, если это
#   не копия git). Своё регулярное выражение добавляется через AUDIT_EXTRA='word1|word2'.
set -euo pipefail
cd "$(dirname "$0")/.."
if git rev-parse --git-dir >/dev/null 2>&1; then mapfile -d '' files < <(git ls-files -z --cached --others --exclude-standard)
else mapfile -d '' files < <(find . -type f -not -path './.git/*' -print0); fi
bad=0
check() {  # arguments: NAME REGEX · аргументы: ИМЯ РЕГУЛЯРНОЕ_ВЫРАЖЕНИЕ
  local hits
  # EN: documentation addresses (RFC 5737), loopback and 0.0.0.0 are fine; long lines are cut for display
  # RU: адреса для документации (RFC 5737), loopback и 0.0.0.0 допустимы; длинные строки обрезаются при выводе
  hits=$(grep -InE -e "$2" -- "${files[@]}" 2>/dev/null | grep -vE '^(\./)?tools/audit\.sh:' \
         | grep -vE '(^|[^0-9.])(192\.0\.2|198\.51\.100|203\.0\.113|127\.0\.0|0\.0\.0\.0)\.?[0-9]*([^0-9]|$)' | cut -c1-200 || true)
  if [ -n "$hits" ]; then echo "AUDIT FAIL: $1"; echo "$hits" | head -10; bad=1; fi
}
check "private key"        'BEGIN [A-Z ]*PRIVATE KEY'
check "GitHub token"       '(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}'
check "cloud / chat token" 'AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|[0-9]{8,10}:[A-Za-z0-9_-]{35}|AIza[0-9A-Za-z_-]{35}'
check "password-like line" '(passw(or)?d|secret|token|api[_-]?key)[[:space:]]*[:=][[:space:]]*[^[:space:]#<$@{]{6,}'
check "e-mail address"     '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
check "home folder path"   '/home/[a-z_][a-z0-9_-]*/|/Users/[A-Za-z]'
check "IPv4 address"       '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b'
check "SSH key file"       '\.ssh/|id_ed25519|id_rsa|id_ecdsa'
[ -z "${AUDIT_EXTRA:-}" ] || check "your own terms" "$AUDIT_EXTRA"
if [ "$bad" = 0 ]; then echo "audit ok (${#files[@]} files)"; else exit 1; fi
