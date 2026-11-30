#!/usr/bin/env bash
# Keep the endpoint alive every 10 minutes: GET /models + a 1-token chat.OINT (OpenAI-compatible):
# Run: bash scripts/ping_endpoint.sh
# Stop: Ctrl+C, or kill "$(cat /tmp/ping_endpoint.pid)".
# Configuration is fixed below; no environment variables or env file needed.
set -uo pipefail
BASE_URL="http://localhost:8000/v1"
MODEL=qwen3.5-27b-awq
INTERVAL=600
PIDFILE=/tmp/ping_endpoint.pid
REQUEST_BODY="{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}],\"max_tokens\":1}"

echo $$ > "$PIDFILE"
trap 'rm -f "$PIDFILE"' EXIT
trap 'exit 0' INT TERM
echo $BASE_URL
while true; do
  models=$(curl -s -o /dev/null -w '%{http_code}' -m 30 "$BASE_URL/models")
  chat=$(curl -s -o /dev/null -w '%{http_code}' -m 60 "$BASE_URL/chat/completions" \
    -H 'Content-Type: application/json' \
    -d "$REQUEST_BODY")
  echo "$(date '+%F %T') models=$models chat=$chat"
  sleep "$INTERVAL" &
  wait $!
done
