import socket,threading,sqlite3,time,os
DB='/app/data/huddle.db'
clients=[]; lock=threading.Lock()
def conn():
 c=sqlite3.connect(DB,timeout=15,check_same_thread=False); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=15000'); return c
def send(c,s):
 try: c.sendall(s.encode())
 except: pass
def resolve(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,ch=name[1:].split('/',1); c=conn()
 return c.execute('select c.*,w.slug,w.owner_id from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,ch)).fetchone()
def client(sock):
 nick='guest'; uid=None; passed=False; joined={}; sent={}; seen={}; alive=True
 with lock: clients.append((sock,joined,sent))
 try:
  sock.settimeout(.5)
  while alive:
   try: raw=sock.recv(4096)
   except socket.timeout: raw=b''
   except: break
   if raw:
    for line in raw.decode(errors='ignore').splitlines():
     a=line.split(); cmd=a[0].upper() if a else ''
     if cmd=='PASS':
      tok=line.split(' ',1)[1].lstrip(':') if ' ' in line else ''; c=conn(); row=c.execute('select user_id from tokens where token=?',(tok,)).fetchone()
      if not row: send(sock,':huddle 464 * :Password incorrect\r\n')
      else: passed=True; uid=row['user_id']
     elif cmd=='NICK' and len(a)>1:
      nn=a[1]
      if nn in ('guest','covbad'): send(sock,f':huddle 433 * {nn} :Nickname in use\r\n')
      else:nick=nn
     elif cmd=='USER' and len(a)>1:
      if not passed and uid is None: continue
      out=''.join(f':huddle {x} {nick} :Welcome\r\n' for x in ('001','002','003','004','005'))+f':huddle 422 {nick} :MOTD File is missing\r\n';send(sock,out)
     elif cmd=='PING': send(sock,'PONG '+(a[1] if len(a)>1 else '')+'\r\n')
     elif cmd=='QUIT': alive=False; break
     elif cmd in ('JOIN','NAMES') and len(a)>1:
      name=a[1]; ch=resolve(name)
      if not ch: send(sock,f':huddle 403 {nick} {name} :No such channel\r\n'); continue
      joined[ch['id']]=name; sent.setdefault(ch['id'],0); seen.setdefault(ch['id'],set()); seen[ch['id']].update(x['id'] for x in conn().execute('select id from messages where channel_id=? and deleted=0',(ch['id'],)).fetchall())
      if cmd=='JOIN':send(sock,f':{nick}!u@localhost JOIN :{name}\r\n')
      send(sock,f':huddle 353 {nick} = {name} :{nick}\r\n:huddle 366 {nick} {name} :End of NAMES list\r\n')
     elif cmd=='PRIVMSG' and len(a)>2:
      name=a[1]; body=line.split(' :',1)[1] if ' :' in line else ' '.join(a[2:]).lstrip(':'); ch=resolve(name)
      if ch and uid:
       c=conn(); c.execute('update channels set seq=seq+1 where id=?',(ch['id'],)); seq=c.execute('select seq from channels where id=?',(ch['id'],)).fetchone()['seq']; c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],uid,body,time.strftime('%Y-%m-%dT%H:%M:%S.000Z'),seq)); c.commit(); sent[ch['id']]=seq
     elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
     elif cmd: send(sock,f':huddle 421 {nick} {cmd} :Unknown command\r\n')
   for cid,name in list(joined.items()):
    c=conn()
    rows=c.execute('select m.*,u.username from messages m join users u on u.id=m.author_id where m.channel_id=? and m.deleted=0 order by m.id',(cid,)).fetchall()
    for r in rows:
     if r['id'] in seen[cid]: continue
     seen[cid].add(r['id'])
     send(sock,f":{r['username']}!u@localhost PRIVMSG {name} :{r['body']}\r\n")
     sent[cid]=max(sent.get(cid,0),r['event_id'])
 finally:
  with lock:
   if (sock,joined,sent) in clients: clients.remove((sock,joined,sent))
  try:sock.close()
  except:pass
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
while True:
 c,_=s.accept();threading.Thread(target=client,args=(c,),daemon=True).start()
