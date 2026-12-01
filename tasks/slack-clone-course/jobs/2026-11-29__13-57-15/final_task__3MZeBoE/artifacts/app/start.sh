#!/bin/sh
mkdir -p /app/data
launch() {
  name="$1"; shift
  pidfile="/app/$name.pid"
  if test -s "$pidfile" && kill -0 "$(cat "$pidfile")" 2>/dev/null; then return; fi
  "$@" >/tmp/huddle-$name.log 2>&1 &
  echo $! >"$pidfile"
}
while :; do
  launch redis redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no
  launch irc python3 /app/irc.py
  launch node0 env NODE_ID=0 python3 /app/app.py 8000
  launch node1 env NODE_ID=1 python3 /app/app.py 8001
  launch node2 env NODE_ID=2 python3 /app/app.py 8002
  sleep 1
done
