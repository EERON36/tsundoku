#!/usr/bin/env bash
# Asks for the Discord token and channel, writes .env and (re)starts Tsundoku.
set -euo pipefail
cd "$(dirname "$0")"

read -rsp "Discord bot token (hidden as you type): " token; echo
read -rp "Reading channel ID (or the channel link): " channel
channel=${channel%%/}; channel=${channel##*/}  # accept a full channel link: keep the last number

[[ -n $token ]] || { echo "The token is empty. Run this again."; exit 1; }
[[ $channel =~ ^[0-9]+$ ]] || { echo "The channel ID should be only digits. Run this again."; exit 1; }

umask 077
printf 'DISCORD_TOKEN=%s\nREADING_CHANNEL_ID=%s\n' "$token" "$channel" > .env
echo "Saved. Restarting Tsundoku..."
docker compose up -d --force-recreate
sleep 8
docker logs --tail 5 tsundoku
