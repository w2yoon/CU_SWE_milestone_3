#!/bin/sh
set -eu
mkdir -p /app
pids=""
cleanup() {
  for f in /app/node8000.pid /app/node8001.pid /app/node8002.pid /app/redis.pid; do
    if [ -f "$f" ]; then kill "$(cat "$f")" 2>/dev/null || true; fi
  done
}
trap cleanup INT TERM EXIT
start_node() {
  port="$1"
  if [ -f "/app/node$port.pid" ] && kill -0 "$(cat "/app/node$port.pid")" 2>/dev/null; then return; fi
  PORT="$port" python3 /app/app.py >"/app/node$port.log" 2>&1 &
  echo $! >"/app/node$port.pid"
}
start_redis() {
  if command -v redis-server >/dev/null 2>&1 && { [ ! -f /app/redis.pid ] || ! kill -0 "$(cat /app/redis.pid)" 2>/dev/null; }; then
    redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/app/redis.log 2>&1 &
    echo $! >/app/redis.pid
  fi
}
while :; do
  start_redis
  start_node 8000
  start_node 8001
  start_node 8002
  sleep 1
done
