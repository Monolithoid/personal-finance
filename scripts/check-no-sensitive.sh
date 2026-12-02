#!/usr/bin/env bash
# Fails if a tracked or staged file looks like personal data or a secret.
# Usage: scripts/check-no-sensitive.sh [--staged]
set -u
if [ "${1:-}" = "--staged" ]; then
  files=$(git diff --cached --name-only --diff-filter=ACM)
  read_file() { git show ":$1"; }
else
  files=$(git ls-files)
  read_file() { cat "$1"; }
fi
status=0
fail() { echo "BLOCKED: $1" >&2; status=1; }

while IFS= read -r f; do
  [ -z "$f" ] && continue
  case "$f" in
    *.csv|*.tsv|*.ofx|*.qif|*.xls|*.xlsx|*.pdf|*.sqlite|*.sqlite3|*.db|*.enc|*.gpg|*.age|*.pem|*.key|data/*|.env|.env.*)
      [ "$f" = ".env.example" ] || fail "$f: data or secret file type must not be committed" ;;
  esac
  [ "$f" = "scripts/check-no-sensitive.sh" ] && continue
  content=$(read_file "$f" 2>/dev/null | tr -d '\000')
  # IBAN (compact or spaced), ignoring obvious placeholders
  if printf '%s' "$content" | grep -Eq '\b[A-Z]{2}[0-9]{2}( ?[A-Z0-9]{4}){3,7}( ?[A-Z0-9]{1,4})?\b' \
     && ! printf '%s' "$content" | grep -Eq 'FR00|XX00'; then
    fail "$f: looks like an IBAN (use FR00 0000 ... placeholders in fixtures)"
  fi
  printf '%s' "$content" | grep -Eq 'sk-[A-Za-z0-9_-]{20,}|sk-ant-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|GOCSPX-[A-Za-z0-9_-]{20,}' \
    && fail "$f: looks like an API key or private key"
done <<< "$files"
exit $status
