#!/usr/bin/env bash
# Fails if a tracked or staged file looks like personal data or a secret.
# Usage: scripts/check-no-sensitive.sh [--staged]
set -u
if [ "${1:-}" = "--staged" ]; then
  files=$(git diff --cached --name-only --diff-filter=ACMR)
  read_file() { git show ":$1"; }
else
  files=$(git ls-files)
  read_file() { cat "$1"; }
fi
status=0
fail() { echo "BLOCKED: $1" >&2; status=1; }

while IFS= read -r f; do
  [ -z "$f" ] && continue
  lf=$(printf '%s' "$f" | tr '[:upper:]' '[:lower:]')
  case "$lf" in
    *.csv|*.tsv|*.ofx|*.qif|*.xls|*.xlsx|*.pdf|*.qfx|*.sqlite|*.sqlite3|*.sqlite-*|*.db|*.db-*|*.enc|*.gpg|*.age|*.pem|*.key|data/*|.env|.env.*)
      [ "$f" = ".env.example" ] || fail "$f: data or secret file type must not be committed" ;;
  esac
  [ "$f" = "scripts/check-no-sensitive.sh" ] && continue
  content=$(read_file "$f" 2>/dev/null | tr -d '\000')
  # IBAN (compact or spaced); placeholders (FR00 / XX00 prefix) are exempted per match
  ibans=$(printf '%s' "$content" | grep -Eo '\b[A-Z]{2}[0-9]{2}( ?[A-Z0-9]{4}){3,7}( ?[A-Z0-9]{1,4})?\b' | grep -Ev '^(FR00|XX00)')
  [ -n "$ibans" ] && fail "$f: looks like an IBAN (use FR00 0000 ... placeholders in fixtures)"
  # card / long account numbers (13-19 digits in a row)
  printf '%s' "$content" | grep -Eq '(^|[^0-9])[0-9]{13,19}([^0-9]|$)' \
    && fail "$f: contains a 13-19 digit number (card or account number?)"
  printf '%s' "$content" | grep -Eq 'sk-[A-Za-z0-9_-]{20,}|sk-ant-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|GOCSPX-[A-Za-z0-9_-]{20,}' \
    && fail "$f: looks like an API key or private key"
done <<< "$files"
exit $status
