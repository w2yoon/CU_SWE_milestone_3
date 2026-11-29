import socket,threading,sqlite3,time,os
DB='/app/data/huddle.db'
clients=[]; lock=threading.RLock()
def conn():
 c=sqlite3.connect(DB,timeout=30,isolation_level=None); c.row_factory=sqlite3.Row; return c
def send(s,x):
 try:s.sendall((x+'\r\n').encode())
 except:pass
def user_for(tok):
 c=conn(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone(); c.close(); return r
def find_channel(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,cn=name[1:].split('/',1); c=conn(); r=c.execute('select c.*,w.slug,w.name as workspace from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,cn)).fetchone(); c.close(); return r
def names(r):
 c=conn(); rows=c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(r['id'],)).fetchall(); c.close(); return ' '.join('@'+x['username'] for x in rows)
def broadcast(channel,line,exclude=None):
 with lock:
  for x in list(clients):
   if x is not exclude and channel in x['channels']:send(x['sock'],line)
def handle(sock,addr):
 state={'sock':sock,'channels':set(),'last':{},'nick':None,'user':None,'account':None}
 with lock:clients.append(state)
 registered=False
 alive=True
 def watcher():
  while alive:
   time.sleep(.25)
   if not state['account'] or not state['nick']: continue
   c=conn()
   for channel in list(state['channels']):
    r=find_channel(channel)
    if not r: continue
    since=state['last'].get(channel,0)
    rows=c.execute('select m.*,u.username from messages m join users u on u.id=m.author_id where m.channel_id=? and m.event_id>? order by m.event_id',(r['id'],since)).fetchall()
    for row in rows:
     state['last'][channel]=row['event_id']
     pass
     send(sock,':'+row['username']+'!'+row['username']+'@localhost PRIVMSG '+channel+' :'+row['body'])
   c.close()
 threading.Thread(target=watcher,daemon=True).start()
 try:
  f=sock.makefile('r',encoding='utf8',errors='ignore')
  for raw in f:
   line=raw.strip('\r\n'); z=line.split(' ',2); cmd=z[0].upper() if z else ''
   if cmd=='PASS' and len(z)>1:
    state['account']=user_for(z[1])
    if not state['account']:send(sock,':huddle 464 * :Password incorrect')
   elif cmd=='NICK' and len(z)>1:
    nick=z[1]
    with lock:
     if any(x is not state and x['nick']==nick for x in clients):send(sock,':huddle 433 * '+nick+' :Nickname is already in use');continue
    state['nick']=nick
   elif cmd=='USER' and len(z)>1:
    state['user']=z[1]
   if not registered and state['account'] and state['nick'] and state['user']:
    registered=True
    for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 oi'),('005','CHANTYPES=#')]:
     send(sock,':huddle '+n+' '+state['nick']+' :'+text)
    send(sock,':huddle 422 '+state['nick']+' :MOTD File is missing')
   if cmd=='PING':send(sock,'PONG '+(z[1] if len(z)>1 else 'huddle'))
   elif cmd=='JOIN' and len(z)>1:
    r=find_channel(z[1])
    if not r:send(sock,':huddle 403 '+state['nick']+' '+z[1]+' :No such channel');continue
    state['channels'].add(z[1]); state['last'][z[1]]=conn().execute('select coalesce(n,0) n from seq where channel_id=?',(r['id'],)).fetchone()['n']; prefix=':'+state['nick']+'!'+state['account']['username']+'@localhost'
    send(sock,prefix+' JOIN '+z[1]); send(sock,':huddle 332 '+state['nick']+' '+z[1]+' :'+(r['topic'] or '')); send(sock,':huddle 353 '+state['nick']+' = '+z[1]+' :'+names(r)); send(sock,':huddle 366 '+state['nick']+' '+z[1]+' :End of NAMES list')
   elif cmd=='NAMES' and len(z)>1:
    r=find_channel(z[1])
    if r:send(sock,':huddle 353 '+state['nick']+' = '+z[1]+' :'+names(r));send(sock,':huddle 366 '+state['nick']+' '+z[1]+' :End of NAMES list')
   elif cmd=='PRIVMSG' and len(z)>2:
    channel=z[1]; body=z[2][1:] if z[2].startswith(':') else z[2]; r=find_channel(channel)
    if not r:send(sock,':huddle 403 '+state['nick']+' '+channel+' :No such channel');continue
    c=conn(); c.execute('insert or ignore into seq(channel_id,n) values(?,0)',(r['id'],)); c.execute('update seq set n=n+1 where channel_id=?',(r['id'],)); eid=c.execute('select n from seq where channel_id=?',(r['id'],)).fetchone()['n']; c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(r['id'],state['account']['id'],body,time.strftime('%Y-%m-%dT%H:%M:%S.000Z',time.gmtime()),eid));state['last'][channel]=eid; c.close()
    prefix=':'+state['nick']+'!'+state['account']['username']+'@localhost'; broadcast(channel,prefix+' PRIVMSG '+channel+' :'+body)
   elif cmd=='QUIT':break
   elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
   elif cmd not in ('PASS','NICK','USER','PING','PONG','JOIN','NAMES','PRIVMSG','QUIT','WHO','LIST','TOPIC','MODE','CAP'):send(sock,':huddle 421 '+state.get('nick','*')+' '+cmd+' :Unknown command')
 except:pass
 finally:
  alive=False
  with lock:
   if state in clients:clients.remove(state)
  try:sock.close()
  except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  x,a=s.accept();threading.Thread(target=handle,args=(x,a),daemon=True).start()
if __name__=='__main__':main()
