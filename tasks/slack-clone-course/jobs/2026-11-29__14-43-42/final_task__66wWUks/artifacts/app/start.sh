#!/bin/sh
set -e
mkdir -p /app/data
python3 -c 'import sys;sys.path.insert(0,"/app");from server import init;init()'
p0= p1= p2= rp= ip=
cleanup() {
  trap - TERM INT EXIT
  for p in "$p0" "$p1" "$p2" "$rp" "$ip"; do
    [ -n "$p" ] && kill "$p" 2>/dev/null || true
  done
  exit 0
}
trap cleanup TERM INT EXIT
start_redis() {
  if command -v redis-server >/dev/null 2>&1; then
    redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no --daemonize no >/app/data/redis.log 2>&1 &
    rp=$!
  fi
}
start_irc() { python3 /app/irc.py >/app/data/irc.log 2>&1 & ip=$!; }
start_node() {
  n="$1"
  NODE_ID="$n" PORT="$((8000+n))" python3 /app/server.py >/app/data/node-"$n".log 2>&1 &
  case "$n" in
    0) p0=$! ;;
    1) p1=$! ;;
    2) p2=$! ;;
  esac
}
start_redis
start_irc
start_node 0
start_node 1
start_node 2
while :; do
  if [ -n "$rp" ] && ! kill -0 "$rp" 2>/dev/null; then start_redis; fi
  if [ -n "$ip" ] && ! kill -0 "$ip" 2>/dev/null; then start_irc; fi
  if [ -n "$p0" ] && ! kill -0 "$p0" 2>/dev/null; then start_node 0; fi
  if [ -n "$p1" ] && ! kill -0 "$p1" 2>/dev/null; then start_node 1; fi
  if [ -n "$p2" ] && ! kill -0 "$p2" 2>/dev/null; then start_node 2; fi
  sleep 1
done
