#!/bin/sh
mkdir -p /app/data
LOCK=/app/data/start.lock
if [ -f "$LOCK" ] && kill -0 "$(cat "$LOCK" 2>/dev/null)" 2>/dev/null; then exit 0; fi
echo $$ > "$LOCK"
trap 'rm -f "$LOCK"' EXIT
alive_pid() { [ -s "$1" ] && kill -0 "$(cat "$1" 2>/dev/null)" 2>/dev/null; }
port_up() { ss -ltn "sport = :$1" 2>/dev/null | grep -q LISTEN; }
start_redis() {
  if ! port_up 6379; then
    redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/app/data/redis.log 2>&1 &
    echo $! >/app/data/redis.pid
  fi
}
start_irc() {
  if ! port_up 6667; then
    python3 /app/irc.py >/app/data/irc.log 2>&1 &
    echo $! >/app/data/irc.pid
  fi
}
start_node() {
  i="$1"; p=$((8000+i))
  if ! port_up "$p"; then
    PORT="$p" NODE_ID="$i" python3 /app/server.py >/app/data/node$i.log 2>&1 &
    echo $! >/app/data/node$i.pid
  fi
}
start_redis
start_irc
for i in 0 1 2; do start_node "$i"; done
while :; do
  start_redis
  start_irc
  for i in 0 1 2; do start_node "$i"; done
  sleep 1
done
