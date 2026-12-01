#!/bin/sh
mkdir -p /app
[ -f /app/data.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"files":{},"events":{},"groups":{},"invites":{},"dms":{}}' >/app/data.json
python3 /app/server.py >/app/node0.log 2>&1 & echo $! >/app/node0.pid
PORT=8001 NODE_ID=1 python3 /app/server.py >/app/node1.log 2>&1 & echo $! >/app/node1.pid
PORT=8002 NODE_ID=2 python3 /app/server.py >/app/node2.log 2>&1 & echo $! >/app/node2.pid
wait
