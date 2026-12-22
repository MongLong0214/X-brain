#!/bin/zsh
# Daily X bookmark sync (run from a scheduler, e.g. launchd or cron). Starts Ollama only if it is not already up,
# and stops only the server this script started.
set -u
XB="$(cd "$(dirname "$0")" && pwd)/xb.py"
started=""
OLLAMA_URL="${XB_OLLAMA:-http://127.0.0.1:11434}"
case "$OLLAMA_URL" in
  http://127.0.0.1:*|http://localhost:*|http://\[::1\]:*) ;;
  *) echo "XB_OLLAMA must be a loopback URL" >&2; exit 2 ;;
esac
if ! curl -s -m 3 --noproxy "*" "$OLLAMA_URL/api/version" >/dev/null; then
  "${XB_OLLAMA_BIN:-ollama}" serve >/dev/null 2>&1 &
  started=$!
  for i in {1..30}; do curl -s -m 2 --noproxy "*" "$OLLAMA_URL/api/version" >/dev/null && break; sleep 1; done
fi
# A hung vault write (a cloud-synced folder after a reboot) must not hold the lock forever.
/usr/bin/perl -e 'alarm 10800; exec @ARGV' /usr/bin/env python3 "$XB" daily
rc=$?
[ -n "$started" ] && kill "$started" 2>/dev/null
exit $rc
