#!/bin/sh
set -eu
mkdir -p /app/data
python3 -c "import sys; sys.path.insert(0,'/app'); import server; server.init()"
start_redis() {
  if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
    redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --pidfile /app/data/redis.pid >/tmp/huddle-redis.log 2>&1 || true
  fi
}
start_redis
PORT=8000 python3 /app/server.py &
P1=$!
PORT=8001 python3 /app/server.py &
P2=$!
PORT=8002 python3 /app/server.py &
P3=$!
python3 /app/irc.py &
I=$!
cleanup() {
  kill "$P1" "$P2" "$P3" "$I" 2>/dev/null || true
  if [ -f /app/data/redis.pid ]; then kill "$(cat /app/data/redis.pid)" 2>/dev/null || true; fi
}
trap cleanup INT TERM EXIT
while true; do
  if ! kill -0 "$P1" 2>/dev/null; then PORT=8000 python3 /app/server.py & P1=$!; fi
  if ! kill -0 "$P2" 2>/dev/null; then PORT=8001 python3 /app/server.py & P2=$!; fi
  if ! kill -0 "$P3" 2>/dev/null; then PORT=8002 python3 /app/server.py & P3=$!; fi
  if ! kill -0 "$I" 2>/dev/null; then python3 /app/irc.py & I=$!; fi
  if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then start_redis; fi
  sleep 1
done
