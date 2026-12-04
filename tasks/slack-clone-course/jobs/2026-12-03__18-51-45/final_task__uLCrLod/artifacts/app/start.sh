#!/bin/sh
mkdir -p /app/data
[ -f /app/data/state.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"members":{},"messages":{},"reactions":{},"files":{},"pins":{},"events":{}}' > /app/data/state.json
while :; do python3 /app/redis_stub.py >/tmp/redis.log 2>&1; sleep .2; done &
while :; do NODE_ID=0 PORT=8000 python3 /app/server.py; sleep .2; done &
while :; do NODE_ID=1 PORT=8001 python3 /app/server.py; sleep .2; done &
while :; do NODE_ID=2 PORT=8002 python3 /app/server.py; sleep .2; done &
python3 - <<'PY' &
import socket,threading,time
exec(open('/app/server.py').read().split("def main():")[0])
def relay():
    while True:
        try:
            d=load()
            for c in list(IRC_CLIENTS):
                cid=getattr(c,'cid',None)
                if not cid: continue
                frames=d.get('event_log',{}).get(cid,[])
                last=getattr(c,'last_sent_event',getattr(c,'start_event',0))
                ch=d.get('channels',{}).get(cid,{})
                w=next((x for x in d.get('workspaces',{}).values() if x.get('id')==ch.get('workspace_id')),{})
                name='#'+w.get('slug','')+'/'+ch.get('name','')
                for fr in frames:
                    eid=fr.get('event_id',0)
                    if eid<=last: continue
                    last=eid
                    msg=fr.get('message',{}); body=msg.get('body','')
                    if body:
                        u=d.get('users',{}).get(msg.get('author_id'),{})
                        try:
                            c.request.sendall((':'+u.get('username','huddle')+'!user@local PRIVMSG '+name+' :'+body+'\r\n').encode())
                        except:
                            try: IRC_CLIENTS.remove(c)
                            except: pass
                c.last_sent_event=last
        except: pass
        time.sleep(.01)
threading.Thread(target=relay,daemon=True).start()
class S(ThreadingTCPServer): allow_reuse_address=True
S(('0.0.0.0',6667),I).serve_forever()
PY
wait
