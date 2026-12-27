#!/usr/bin/env bash
# CyberPanel / OpenLiteSpeed: let browsers reach the AI calling agent.
#
#   sudo bash tools/openlitespeed_agent_audio.sh [domain]      (domain: taken from TRACK_BASE_URL in .env)
#
# Adds one WebSocket rule (/agent-audio -> the `caller` container on 127.0.0.1:8093) to the website's vhost.conf,
# restarts OpenLiteSpeed and tests the connection. The old file is kept next to it, and put back if the test
# fails. Safe to run again: with the rule in place it only tests. CyberPanel can rewrite vhost.conf (for example when the
# PHP version of the site is changed): run this again if the agent stops connecting.
set -euo pipefail

LSWS="${LSWS_ROOT:-/usr/local/lsws}"
AGENT="${AGENT_ADDRESS:-127.0.0.1:8093}"
cd "$(dirname "$0")/.."
say() { echo -e "\033[1;34m==>\033[0m $1"; }
fail() { echo -e "\033[1;31mERROR:\033[0m $1" >&2; exit 1; }

DOMAIN="${1:-$(sed -n 's#^TRACK_BASE_URL=[\"'"'"']*https*://\([^/:"'"'"' ]*\).*#\1#p' .env 2>/dev/null | tail -1)}"
DOMAIN="${DOMAIN//[[:space:]]/}"          # an .env saved on Windows ends its lines with an invisible character
[ -n "$DOMAIN" ] || fail "Give the domain: sudo bash $0 panel.example.com"
CONF="$LSWS/conf/vhosts/$DOMAIN/vhost.conf"
[ -f "$CONF" ] || fail "$CONF not found. Is $DOMAIN a website in CyberPanel on this server?"
[ -w "$CONF" ] || fail "Run this as root: sudo bash $0 $DOMAIN"
curl -fsS -m 10 "http://$AGENT/healthz" >/dev/null 2>&1 \
    || fail "The agent does not answer on $AGENT. Start it first: docker compose up -d caller; docker compose logs caller"

connects() {     # the answer to a WebSocket request must be "101 Switching Protocols"
    local answer
    answer=$(curl -sk -i -m 4 --http1.1 -H "Connection: Upgrade" -H "Upgrade: websocket" -H "Sec-WebSocket-Version: 13" \
        -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" "${TEST_URL:-https://$DOMAIN}/agent-audio" 2>/dev/null | tr -d '\0' | head -1 || true)
    [[ "$answer" == *" 101 "* ]]
}

restart() { "$LSWS/bin/lswsctrl" restart >/dev/null 2>&1; sleep 3; }

if grep -Eq '^[[:space:]]*websocket[[:space:]]+/agent-audio' "$CONF"; then
    say "The rule is already in $CONF"
    connects && { say "Working: browsers can reach the AI agent."; exit 0; }
    restart
    connects && { say "Working after a restart: browsers can reach the AI agent."; exit 0; }
    fail "The rule is there but the connection fails. Look at $LSWS/logs/error.log"
fi

BACKUP="$CONF.before-agent-$(date +%Y%m%d-%H%M%S)"
cp -p "$CONF" "$BACKUP"
say "Old settings kept in $BACKUP"
printf '\n# AI calling agent (customer-outreach): sound between the browser and the caller container\nwebsocket /agent-audio {\n  address                 %s\n}\n' "$AGENT" >> "$CONF"
say "Rule added, restarting OpenLiteSpeed"
restart
for _ in 1 2 3 4 5; do
    connects && { say "Working: browsers can reach the AI agent."; exit 0; }
    sleep 2
done
cp -p "$BACKUP" "$CONF"
restart
fail "The connection still failed, so the old settings were put back. Look at $LSWS/logs/error.log"
