#!/usr/bin/env bash
# Store one secret in <repo>/.env (mode 600) without showing it.
# Usage (from your PC):  ssh -t lighthouse '~/zabbix-agent-hw/scripts/set-secret.sh ZABBIX_API_TOKEN'
# The value is read with `read -s` and written with the printf builtin, so it never
# appears on the screen, in a command line, in `ps` or in shell history.
set -euo pipefail
umask 077

key="${1:-}"
case "$key" in
  ZABBIX_API_TOKEN|ANTHROPIC_API_KEY) ;;
  *) echo "usage: $0 ZABBIX_API_TOKEN|ANTHROPIC_API_KEY" >&2; exit 2 ;;
esac
[ -t 0 ] || { echo "run it in a terminal (ssh -t ...)" >&2; exit 2; }

f="$(cd "$(dirname "$0")/.." && pwd)/.env"
IFS= read -rs -p "$key (input hidden): " v; echo
[ -n "$v" ] || { echo "empty value, nothing saved" >&2; exit 1; }
case "$v" in *[[:space:]]*) unset v; echo "value contains whitespace, nothing saved" >&2; exit 1 ;; esac

touch "$f"; chmod 600 "$f"
tmp="$(mktemp "$f.XXXXXX")"
grep -v "^${key}=" "$f" > "$tmp" || true
printf '%s=%s\n' "$key" "$v" >> "$tmp"
unset v
mv "$tmp" "$f"; chmod 600 "$f"

echo "saved $key -> $f (mode $(stat -c '%a' "$f"))"
echo "keys in file: $(grep -o '^[A-Z_][A-Z0-9_]*=' "$f" | tr -d '=' | paste -sd' ')"
