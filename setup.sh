#!/usr/bin/env bash
# Asks for Tsundoku's settings, writes .env and (re)starts it. Press Enter at a prompt to keep the current value.
set -euo pipefail
cd "$(dirname "$0")"

current() { [[ -f .env ]] && grep -m1 "^$1=" .env | cut -d= -f2- || true; }
token=$(current DISCORD_TOKEN); channel=$(current READING_CHANNEL_ID); hardcover=$(current HARDCOVER_TOKEN)
keep() { [[ -n $1 ]] && echo " (Enter keeps the current one)" || true; }

read -rsp "Discord bot token, hidden as you type$(keep "$token"): " v; echo; token=${v:-$token}
read -rp "Reading channel ID or link$(keep "$channel"): " v
v=${v%%/}; v=${v##*/}; channel=${v:-$channel}  # accept a full channel link: keep the last number
read -rsp "Hardcover API key, hidden, optional$(keep "$hardcover"): " v; echo
v=${v#Bearer }; hardcover=${v:-$hardcover}

[[ -n $token ]] || { echo "The Discord token is empty. Run this again."; exit 1; }
[[ $channel =~ ^[0-9]+$ ]] || { echo "The channel ID should be only digits. Run this again."; exit 1; }

umask 077
printf 'DISCORD_TOKEN=%s\nREADING_CHANNEL_ID=%s\nHARDCOVER_TOKEN=%s\n' "$token" "$channel" "$hardcover" > .env
echo "Saved. Restarting Tsundoku..."
docker compose up -d --force-recreate
sleep 8
docker logs --tail 5 tsundoku
