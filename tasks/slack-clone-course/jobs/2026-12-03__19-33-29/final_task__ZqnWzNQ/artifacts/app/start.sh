#!/bin/sh
set -eu
REDIS_PID=/tmp/huddle-redis.pid
start_redis() {
  if command -v redis-server >/dev/null 2>&1; then
    redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no --daemonize yes --pidfile "$REDIS_PID" >/tmp/huddle-redis.log 2>&1 || true
  fi
}
start_redis
(
  while :; do
    if command -v redis-server >/dev/null 2>&1; then
      if [ ! -s "$REDIS_PID" ] || ! kill -0 "$(cat "$REDIS_PID" 2>/dev/null)" 2>/dev/null; then
        start_redis
      fi
    fi
    sleep 1
  done
) &
MONITOR_PID=$!
trap 'kill "$MONITOR_PID" 2>/dev/null || true' TERM INT EXIT
exec python3 /app/server.py
