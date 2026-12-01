#!/bin/sh
cd /app
[ -f huddle.db ] || : > huddle.db
start_node() {
  port="$1"; pidfile="/app/node$2.pid"
  PORT="$port" python3 -u /app/server.py >>"/tmp/huddle-node$2.log" 2>&1 &
  echo $! >"$pidfile"
}
while :; do
  for spec in "8000 0" "8001 1" "8002 2"; do
    set -- $spec
    pidfile="/app/node$2.pid"
    if [ ! -s "$pidfile" ] || ! kill -0 "$(cat "$pidfile" 2>/dev/null)" 2>/dev/null; then
      start_node "$1" "$2"
    fi
  done
  if command -v redis-server >/dev/null 2>&1; then
    if [ ! -s /app/redis.pid ] || ! kill -0 "$(cat /app/redis.pid 2>/dev/null)" 2>/dev/null; then
      redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 &
      echo $! >/app/redis.pid
    fi
  fi
  sleep 1
done
