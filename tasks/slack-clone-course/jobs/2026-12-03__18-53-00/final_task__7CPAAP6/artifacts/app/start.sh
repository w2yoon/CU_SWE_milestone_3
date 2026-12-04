#!/bin/sh
mkdir -p /app
[ -f /app/data.json ] || printf '%s\n' '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"events":{},"files":{},"groups":{},"invitations":{},"dms":{}}' > /app/data.json
redis_up() { (echo >/dev/tcp/127.0.0.1/6379) 2>/dev/null; }
start_redis() { redis_up || redis-server --bind 127.0.0.1 --port 6379 --daemonize yes >/dev/null 2>&1; }
start_node() {
  n="$1"; port="$2"; log="/app/node${n}.log"; pidfile="/app/node${n}.pid"
  if ! kill -0 "$(cat "$pidfile" 2>/dev/null)" 2>/dev/null; then
    if [ "$n" = 0 ]; then python3 -u /app/server.py >>"$log" 2>&1 & else NODE_ID="$n" PORT="$port" python3 -u /app/server.py >>"$log" 2>&1 & fi
    echo $! >"$pidfile"
  fi
}
stop_all() {
  for f in /app/node0.pid /app/node1.pid /app/node2.pid; do
    p=$(cat "$f" 2>/dev/null); [ -n "$p" ] && kill "$p" 2>/dev/null || true
  done
  exit 0
}
trap stop_all INT TERM EXIT
while :; do
  start_redis
  start_node 0 8000
  start_node 1 8001
  start_node 2 8002
  sleep 1
done
