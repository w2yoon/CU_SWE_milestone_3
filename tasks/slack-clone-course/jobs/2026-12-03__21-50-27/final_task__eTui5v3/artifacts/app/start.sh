#!/bin/sh
set -u
mkdir -p /app/data
while :; do
  if command -v redis-server >/dev/null 2>&1; then
    rp=0
    [ -f /tmp/huddle-redis.pid ] && rp=$(cat /tmp/huddle-redis.pid 2>/dev/null || echo 0)
    if [ "$rp" -eq 0 ] || ! kill -0 "$rp" 2>/dev/null; then
      redis-server --bind 127.0.0.1 --port 6379 --daemonize yes >/tmp/huddle-redis.log 2>&1
      sleep 1
      np=$(ss -ltnp 2>/dev/null | sed -n 's/.*:6379.*pid=\([0-9]*\).*/\1/p' | head -1)
      [ -n "$np" ] && echo "$np" >/tmp/huddle-redis.pid
    fi
  fi
  for port in 8000 8001 8002 irc; do
    pidfile="/tmp/huddle-${port}.pid"
    listenport="$port"
    [ "$port" = irc ] && listenport=6667
    pid=0
    if [ -f "$pidfile" ]; then pid=$(cat "$pidfile" 2>/dev/null || echo 0); fi
    if [ "$pid" -eq 0 ] || ! kill -0 "$pid" 2>/dev/null; then
      python3 /app/server.py "$port" >/tmp/huddle-$port.log 2>&1 &
      echo $! >"$pidfile"
    fi
  done
  sleep 1
done
