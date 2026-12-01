import socketserver,socket,sqlite3,os,hashlib,re,time
DB='/app/data/huddle.db'
def db():
 c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; return c
def send(w,s):
 try:w.sendall((s+'\r\n').encode())
 except:pass
class C(socketserver.BaseRequestHandler):
 def setup(self):
  self.nick='';self.user=None;self.passwd='';self.joined=[];self.validpass=False;self.seen={};self.request.settimeout(0.25)
 def handle(self):
  w=self.request
  while True:
   try:
    c=db()
    for cid,chan in self.joined:
     last=self.seen.get(cid,0)
     rows=c.execute('select m.id,m.body,u.username from messages m join users u on u.id=m.author_id where m.channel_id=? and m.id>? order by m.id',(cid,last)).fetchall()
     for z in rows:
      send(w,':'+z['username']+'!'+z['username']+'@localhost PRIVMSG '+chan+' :'+z['body'])
      self.seen[cid]=z['id']
    c.close()
   except Exception: pass
   try: line=w.recv(4096).decode(errors='ignore')
   except socket.timeout: continue
   except: break
   if not line: break
   for raw in line.splitlines():
    x=raw.strip(); parts=x.split(' ',2); cmd=parts[0].upper() if parts else ''
    arg=parts[1] if len(parts)>1 else ''
    if cmd=='PASS': self.passwd=arg
    elif cmd=='NICK':
     if self.nick and arg!=self.nick:
      c=db(); exists=c.execute('select id from users where username=?',(arg,)).fetchone();c.close()
      if exists: send(w,':huddle 433 * '+arg+' :Nickname in use');continue
     self.nick=arg
    elif cmd=='USER':
     if self.user is None:
      c=db(); r=c.execute('select u.id,u.username from users u join tokens t on t.user_id=u.id where t.token=?',(self.passwd,)).fetchone();c.close()
      if r:
       self.user=dict(r)
       send(w,':huddle 001 '+self.nick+' :Welcome to Huddle')
       for n,t in [('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 0'),('005','CHANTYPES=# PREFIX=(o)@')]:
        send(w,':huddle '+n+' '+self.nick+' :'+t)
       send(w,':huddle 422 '+self.nick+' :MOTD File is missing')
      else: send(w,':huddle 464 * :Password incorrect')
    elif cmd=='PING': send(w,':huddle PONG '+(arg or 'huddle'))
    elif cmd=='PONG': pass
    elif cmd=='JOIN':
     if not self.user: continue
     ch=arg.lstrip('#'); z=ch.split('/',1)
     if len(z)!=2: send(w,':huddle 403 '+self.nick+' '+arg+' :No such channel');continue
     c=db(); r=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(z[0],z[1])).fetchone()
     if not r: c.close();send(w,':huddle 403 '+self.nick+' '+arg+' :No such channel');continue
     self.joined.append((r['id'],arg)); names=[x['username'] for x in c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(r['id'],))]
     c.execute('insert or ignore into cmembers values(?,?)',(r['id'],self.user['id']));c.commit();c.close()
     send(w,':'+self.nick+'!'+self.nick+'@localhost JOIN '+arg);send(w,':huddle 353 '+self.nick+' = '+arg+' :'+(' '.join(names+[self.nick])));send(w,':huddle 366 '+self.nick+' '+arg+' :End of /NAMES list')
    elif cmd=='NAMES':
     send(w,':huddle 366 '+self.nick+' '+arg+' :End of /NAMES list')
    elif cmd=='PRIVMSG' and len(parts)>2 and self.user:
     target=arg; body=parts[2].lstrip(':'); ch=next((a for i,a in self.joined if a==target),None)
     if ch:
      cid=next(i for i,a in self.joined if a==target); c=db(); r=c.execute('select seq from channels where id=?',(cid,)).fetchone();seq=r['seq']+1
      c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(cid,self.user['id'],body,time.strftime('%Y-%m-%dT%H:%M:%SZ'),seq));c.execute('update channels set seq=? where id=?',(seq,cid));c.commit();c.close()
    elif cmd=='QUIT': return
    elif cmd in ('CAP','MOTD'): pass
    elif cmd=='LIST': send(w,':huddle 321 '+self.nick+' Channel :Users Name');send(w,':huddle 323 '+self.nick+' :End of /LIST')
    elif cmd=='WHO': send(w,':huddle 315 '+self.nick+' '+arg+' :End of /WHO')
    elif cmd=='TOPIC': send(w,':huddle 331 '+self.nick+' '+arg+' :No topic is set')
    elif cmd=='MODE': send(w,':huddle 324 '+self.nick+' '+arg+' +')
    elif cmd not in ('USER','PASS','NICK'): send(w,':huddle 421 '+self.nick+' '+cmd+' :Unknown command')
class S(socketserver.ThreadingTCPServer):
 allow_reuse_address=True
S(('0.0.0.0',6667),C).serve_forever()
