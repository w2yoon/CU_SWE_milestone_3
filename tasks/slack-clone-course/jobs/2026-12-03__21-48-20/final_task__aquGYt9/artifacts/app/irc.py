import socketserver,sqlite3,datetime,time,threading
DB='/app/data/huddle.db'
clients=[]; clients_lock=threading.Lock()
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
def send(w,s):
 try:w.request.sendall((s+'\r\n').encode())
 except Exception:pass
def channel_row(name):
 c=db()
 try:return c.execute("select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where '#'||w.slug||'/'||c.name=?",(name,)).fetchone()
 finally:c.close()
class H(socketserver.StreamRequestHandler):
 def handle(self):
  self.nick='';self.user=None;self.passok=False;self.channels={};self.last={};self.alive=True
  with clients_lock: clients.append(self)
  self.request.settimeout(.25)
  try:
   while self.alive:
    try: raw=self.rfile.readline()
    except Exception: raw=b''
    if raw:
     a=raw.decode(errors='ignore').strip().split(' ',2); cmd=a[0].upper() if a else ''
     if cmd=='PASS':
      t=a[1] if len(a)>1 else '';c=db()
      try: r=c.execute('select user_id from tokens where token=?',(t,)).fetchone()
      finally: c.close()
      self.user=r['user_id'] if r else None;self.passok=bool(r)
      if not self.passok:send(self,'464 * :Password incorrect')
     elif cmd=='NICK' and len(a)>1:
      if not self.passok: continue
      with clients_lock: collision=any(x is not self and x.nick==a[1] for x in clients)
      if collision: send(self,':huddle 433 * '+a[1]+' :Nickname is already in use'); continue
      self.nick=a[1]
      for n in ('001 '+self.nick+' :Welcome','002 '+self.nick+' :Your host','003 '+self.nick+' :Server created','004 '+self.nick+' huddle','005 '+self.nick+' NETWORK=huddle','422 '+self.nick+' :No MOTD'): send(self,':huddle '+n)
     elif cmd=='USER' and len(a)>1:self.username=a[1]
     elif cmd=='PING':send(self,'PONG '+(a[1] if len(a)>1 else 'huddle'))
     elif cmd=='JOIN' and len(a)>1 and self.passok:
      name=a[1];r=channel_row(name)
      if not r:send(self,':huddle 403 '+self.nick+' '+name+' :No such channel')
      else:
       self.channels[r['id']]=name; self.last[r['id']]=r['seq']
       send(self,':'+self.nick+'!irc@localhost JOIN '+name);send(self,':huddle 353 '+self.nick+' = '+name+' :'+self.nick);send(self,':huddle 366 '+self.nick+' '+name+' :End of /NAMES list.')
     elif cmd=='PRIVMSG' and len(a)>2 and self.user:
      name=a[1].lstrip(':'); text=a[2].lstrip(':');r=channel_row(name)
      if r and r['id'] in self.channels:
       c=db()
       try:
        seq=r['seq']+1
        c.execute('update channels set seq=? where id=?',(seq,r['id']))
        c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(r['id'],self.user,text,datetime.datetime.now(datetime.timezone.utc).isoformat(),seq))
        c.commit()
        self.last[r['id']]=seq
       finally:
        c.close()
     elif cmd=='QUIT':break
     elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE'):pass
     elif cmd and cmd not in ('CAP','AUTH'):send(self,':huddle 421 '+self.nick+' '+cmd+' :Unknown command')
    for cid,name in list(self.channels.items()):
     cdb=db()
     try:
      rows=cdb.execute('select m.*,u.username from messages m join users u on u.id=m.author_id where m.channel_id=? and m.event_id>? order by m.event_id',(cid,self.last.get(cid,0))).fetchall()
     finally:
      cdb.close()
     for r in rows:
      send(self,':'+r['username']+'!user@huddle PRIVMSG '+name+' :'+r['body']);self.last[cid]=r['event_id']
  finally:
   self.alive=False
   with clients_lock:
    if self in clients:clients.remove(self)
class S(socketserver.ThreadingTCPServer):allow_reuse_address=True
S(('0.0.0.0',6667),H).serve_forever()
