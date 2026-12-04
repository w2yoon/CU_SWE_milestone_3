#!/bin/sh
mkdir -p /app
python3 - <<'PYINIT'
import sqlite3
c=sqlite3.connect('/app/huddle.db',timeout=30)
c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=30000'); c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,member_user_ids TEXT DEFAULT '[]'); CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,created_by INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0);''')
c.commit(); c.close()
PYINIT
[ -f /app/huddle.db ] || touch /app/huddle.db
python3 /app/irc.py >/app/irc.log 2>&1 &
echo $! >/app/irc.pid
if command -v redis-server >/dev/null 2>&1; then redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/app/redis.log 2>&1 & echo $! >/app/redis.pid; fi
for n in 0 1 2; do NODE=$n python3 /app/server.py $((8000+n)) >/app/node$n.log 2>&1 & echo $! >/app/node$n.pid; done
trap 'kill $(cat /app/irc.pid /app/node0.pid /app/node1.pid /app/node2.pid /app/redis.pid 2>/dev/null) 2>/dev/null; exit' INT TERM
while sleep 2; do
 for n in 0 1 2; do if ! kill -0 $(cat /app/node$n.pid) 2>/dev/null; then NODE=$n python3 /app/server.py $((8000+n)) >/app/node$n.log 2>&1 & echo $! >/app/node$n.pid; fi; done
 if [ -f /app/redis.pid ] && ! kill -0 $(cat /app/redis.pid) 2>/dev/null; then redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/app/redis.log 2>&1 & echo $! >/app/redis.pid; fi
 if ! kill -0 $(cat /app/irc.pid) 2>/dev/null; then python3 /app/irc.py >/app/irc.log 2>&1 & echo $! >/app/irc.pid; fi
done
