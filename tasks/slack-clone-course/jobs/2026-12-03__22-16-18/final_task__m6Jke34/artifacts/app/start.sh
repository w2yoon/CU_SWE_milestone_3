#!/bin/sh
set -u
run_redis(){ while :; do redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no --protected-mode no >/tmp/huddle-redis.log 2>&1; sleep 1; done; }
run_node(){ n="$1"; while :; do NODE_ID="$n" python3 /app/server.py >/tmp/huddle-node-"$n".log 2>&1; sleep 1; done; }
run_redis & PR=$!
run_node 0 & P0=$!
run_node 1 & P1=$!
run_node 2 & P2=$!
trap 'kill $PR $P0 $P1 $P2 2>/dev/null; exit 0' TERM INT
wait
