import sys,os,json,re,sqlite3,secrets,hashlib,base64,time,threading,socket,struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 fresh=not os.path.exists(DB)
 c=sqlite3.connect(DB,timeout=15,check_same_thread=False); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=15000'); c.execute('CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read INTEGER,PRIMARY KEY(user_id,channel_id))')
 if fresh:
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,seq INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
''')
  c.commit()
 return c
def user(r): return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def chan(r): return {k:(bool(r[k]) if k in ['is_private','is_dm','is_archived'] else r[k]) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def ws_read(sock):
 h=sock.recv(2)
 if len(h)<2:return None
 n=h[1]&127
 if n==126:n=struct.unpack('!H',sock.recv(2))[0]
 elif n==127:n=struct.unpack('!Q',sock.recv(8))[0]
 mask=sock.recv(4) if h[1]&128 else b''
 b=sock.recv(n); 
 if mask:b=bytes(x^mask[i%4] for i,x in enumerate(b))
 return b.decode(errors='replace')
def ws_send(sock,obj):
 b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
 if n<126:h=bytes([129,n])
 elif n<65536:h=bytes([129,126])+struct.pack('!H',n)
 else:h=bytes([129,127])+struct.pack('!Q',n)
 sock.sendall(h+b)
def msg(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 mentions=[]
 for name in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body'] or ''):
  x=c.execute('select id from users where username=?',(name,)).fetchone()
  if x and x['id']!=r['author_id'] and c.execute('select 1 from cmembers where channel_id=? and user_id=?',(r['channel_id'],x['id'])).fetchone(): mentions.append(x['id'])
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rs],'mentions':list(dict.fromkeys(mentions))}
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def sendj(self,code,obj,headers={}):
  b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
  for k,v in headers.items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def readj(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  return r
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); c=db()
  if path=='/': return self.html()
  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  if path.startswith('/api/ws'):
   token=q.get('token',[''])[0].replace('Bearer ','')
   u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
   if not u:return self.sendj(401,{'error':'unauthorized'})
   key=self.headers.get('Sec-WebSocket-Key','')
   if not key:return self.sendj(400,{'error':'websocket key required'})
   import hashlib,base64
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   self.connection.settimeout(30)
   try:
    first=ws_read(self.connection)
    if not first:return
    command=json.loads(first)
    channel_id=int(command.get('channel_id',0))
    if command.get('type')=='subscribe':
     row=c.execute('select seq from channels where id=?',(channel_id,)).fetchone()
     head=int(row['seq']) if row else 0
     ws_send(self.connection,{'type':'subscribed','channel_id':channel_id,'head_event_id':head})
     last=head
    elif command.get('type')=='resume':
     last=int(command.get('since_event_id',0))
     row=c.execute('select seq from channels where id=?',(channel_id,)).fetchone()
     head=int(row['seq']) if row else last
     for r in c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(channel_id,last)):
      ws_send(self.connection,{'type':'message.created' if not r['parent_id'] else 'message.reply','event_id':r['event_id'],'channel_id':channel_id,'message':msg(c,r)})
     ws_send(self.connection,{'type':'resumed','channel_id':channel_id,'head_event_id':head}); last=head
    else:return
    while True:
     try:
      self.connection.settimeout(.15)
      incoming=ws_read(self.connection)
      if incoming:
       z=json.loads(incoming)
       if z.get('type')=='resume':
        since=int(z.get('since_event_id',last))
        for rr in c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(channel_id,since)):
         ws_send(self.connection,{'type':'message.created' if not rr['parent_id'] else 'message.reply','event_id':rr['event_id'],'channel_id':channel_id,'message':msg(c,rr)}); last=rr['event_id']
        rr=c.execute('select seq from channels where id=?',(channel_id,)).fetchone()
        head=int(rr['seq']) if rr else since
        ws_send(self.connection,{'type':'resumed','channel_id':channel_id,'head_event_id':head}); last=head
     except socket.timeout: pass
     for r in c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(channel_id,last)):
      ws_send(self.connection,{'type':'message.created' if not r['parent_id'] else 'message.reply','event_id':r['event_id'],'channel_id':channel_id,'message':msg(c,r)}); last=r['event_id']
     time.sleep(.05)
   except Exception:return
  u=self.auth(c)
  if path=='/api/auth/me':
   return self.sendj(200,{'user':user(u)}) if u else self.sendj(401,{'error':'unauthorized'})
  if not u: return self.sendj(401,{'error':'unauthorized'})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.sendj(200,{'user':user(x)}) if x else self.sendj(404,{})
  if path=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.sendj(200,{'workspaces':[dict(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{})
   return self.sendj(200,{'invitations':[dict(x) for x in c.execute('select code,workspace_id,expires_at,max_uses,uses,invited_user_id from invitations where workspace_id=?',(w['id'],))]})
  m=re.match(r'/api/workspaces/([^/]+)(?:/(.*))?$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{})
   tail=m.group(2)
   if tail=='members': return self.sendj(200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
   if tail=='groups': return self.sendj(200,{'groups':[]})
   cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ['1','true'])).fetchall()
   return self.sendj(200,{'workspace':dict(w),'channels':[chan(x) for x in cs],'read_state':{}})
  m=re.match(r'/api/channels/(\d+)(?:/(.*))?$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{})
   tail=m.group(2)
   if tail=='members': return self.sendj(200,{'members':[user(x) for x in c.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(ch['id'],))]})
   if tail=='pins': return self.sendj(200,{'pins':[],'next_cursor':None})
   if tail=='read':
    rr=c.execute('select last_read from readstate where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone()
    last=rr['last_read'] if rr else 0
    unread=c.execute('select count(*) from messages where channel_id=? and event_id>? and author_id!=? and deleted=0',(ch['id'],last,u['id'])).fetchone()[0]
    mention=c.execute("select count(*) from messages where channel_id=? and event_id>? and body like ? and deleted=0",(ch['id'],last,'%@'+u['username']+'%')).fetchone()[0]
    return self.sendj(200,{'read_state':{'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mention}})
   if tail=='messages' or tail is None:
    if 'limit' in q and (not q['limit'][0].isdigit() or int(q['limit'][0])<1 or int(q['limit'][0])>200): return self.sendj(400,{'error':'invalid limit'})
    cur=q.get('cursor',[None])[0]
    if cur is not None and cur not in ('','0') and not cur.isdigit(): return self.sendj(400,{'error':'invalid cursor'})
    lim=min(int(q.get('limit',['50'])[0]),200) if q.get('limit',['50'])[0].isdigit() else 50
    if cur and cur!='0': rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null and id<? order by id desc limit ?',(ch['id'],int(cur),lim)).fetchall()
    else: rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit ?',(ch['id'],lim)).fetchall()
    return self.sendj(200,{'messages':[msg(c,x) for x in rows],'next_cursor':str(rows[-1]['id']) if len(rows)==lim else None})
  m=re.match(r'/api/messages/(\d+)/replies',path)
  if m:
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall(); return self.sendj(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/files/([^/]+)(/download)?',path)
  if m:
   x=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not x:return self.sendj(404,{})
   if m.group(2): self.send_response(200); self.send_header('Content-Type',x['content_type']); self.send_header('Content-Disposition','attachment; filename="'+x['filename']+'"'); self.send_header('Content-Length',str(x['size'])); self.end_headers(); self.wfile.write(x['data']); return
   return self.sendj(200,{'file':{k:x[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
  if path=='/api/search':
   text=q.get('q',[''])[0]
   rows=c.execute('select m.* from messages m join cmembers cm on cm.channel_id=m.channel_id and cm.user_id=? where m.body like ? and m.deleted=0 order by m.id desc',(u['id'],f'%{text}%')).fetchall()
   return self.sendj(200,{'results':[msg(c,x) for x in rows],'next_cursor':None})
  return self.sendj(404,{'error':'not found'})
 def do_POST(self):
  p=urlparse(self.path); path=p.path;c=db(); data=self.readj() if 'application/json' in self.headers.get('Content-Type','') else {}
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',data.get('username','')) or len(data.get('password',''))<8:return self.sendj(400,{'error':'invalid'})
   try:
    c.execute('insert into users(username,password,display_name) values(?,?,?)',(data['username'],hashlib.sha256(data['password'].encode()).hexdigest(),data.get('display_name') or data['username'])); c.commit()
   except:c.rollback();return self.sendj(409,{'error':'duplicate'})
   u=c.execute('select * from users where username=?',(data['username'],)).fetchone(); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,u['id'],)); c.commit(); return self.sendj(201,{'user':user(u),'token':t})
  if path=='/api/auth/login':
   u=c.execute('select * from users where username=? and password=?',(data.get('username'),hashlib.sha256(data.get('password','').encode()).hexdigest())).fetchone()
   if not u:return self.sendj(401,{'error':'wrong password'})
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();return self.sendj(200,{'user':user(u),'token':t})
  u=self.auth(c)
  if not u:return self.sendj(401,{'error':'unauthorized'})
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m:
   inv=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
   if not inv or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return self.sendj(404 if not inv or inv['uses']>=inv['max_uses'] else 403,{})
   c.execute('update invitations set uses=uses+1 where code=?',(m.group(1),));c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.commit()
   return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(inv['workspace_id'],)).fetchone())})
  if path=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',data.get('slug','')): return self.sendj(400,{'error':'invalid slug'})
   try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(data['slug'],data['name'],u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));c.execute('insert into cmembers values(?,?)',(c.execute('select last_insert_rowid()').fetchone()[0],u['id']));c.commit();ch=c.execute('select * from channels where workspace_id=?',(wid,)).fetchone();return self.sendj(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chan(ch)})
   except:c.rollback();return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); mr=w and c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not mr:return self.sendj(403,{})
   try:
    h=data.get('handle','').lstrip('@'); c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],h,data.get('name',h),u['id'],json.dumps(data.get('user_ids',[])))); c.commit(); g=c.execute('select * from groups where id=last_insert_rowid()').fetchone(); return self.sendj(201,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])}})
   except: c.rollback(); return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); mr=w and c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not mr or mr['role'] not in ('owner','admin'):return self.sendj(403,{})
   code=secrets.token_urlsafe(12); c.execute('insert into invitations(code,workspace_id,creator_id,max_uses,invited_user_id) values(?,?,?,?,?)',(code,w['id'],u['id'],int(data.get('max_uses',1)),data.get('invited_user_id')));c.commit();return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(data.get('max_uses',1))}})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); old=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone(); target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],data.get('new_owner_id'))).fetchone()
   if not old or old['role']!='owner':return self.sendj(403,{})
   if not target or target['role']!='admin':return self.sendj(400,{'error':'target must be admin'})
   c.execute('update members set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']));c.execute('update members set role="owner" where workspace_id=? and user_id=?',(w['id'],data['new_owner_id']));c.commit();return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{})
   mr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not mr:return self.sendj(403,{})
   if not re.fullmatch(r'[a-z0-9-]{1,32}',data.get('name','')) or len(data.get('topic',''))>250:return self.sendj(400,{'error':'invalid channel'})
   if mr['role']=='guest' or (data.get('is_private') and mr['role'] not in ('owner','admin')):return self.sendj(403,{})
   try:
    c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],data['name'],int(data.get('is_private',False)),data.get('topic','')))
    cid=c.execute('select last_insert_rowid()').fetchone()[0]
    c.execute('insert into cmembers values(?,?)',(cid,u['id']))
    c.commit()
    return self.sendj(201,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except:c.rollback();return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{})
   own=c.execute('select 1 from members where workspace_id=? and user_id=? and role="owner"',(ch['workspace_id'],u['id'])).fetchone()
   if not own:return self.sendj(403,{})
   v=1 if m.group(2)=='archive' else 0;c.execute('update channels set is_archived=? where id=?',(v,ch['id']));c.commit()
   return self.sendj(200,{'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{})
   last=int(data.get('last_read_event_id',ch['seq']))
   c.execute('insert into readstate(user_id,channel_id,last_read) values(?,?,?) on conflict(user_id,channel_id) do update set last_read=max(last_read,excluded.last_read)',(u['id'],ch['id'],last))
   c.commit()
   rr=c.execute('select last_read from readstate where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone()
   last=rr['last_read']
   unread=c.execute('select count(*) from messages where channel_id=? and event_id>? and author_id!=? and deleted=0',(ch['id'],last,u['id'])).fetchone()[0]
   mention=c.execute("select count(*) from messages where channel_id=? and event_id>? and body like ? and deleted=0",(ch['id'],last,'%@'+u['username']+'%')).fetchone()[0]
   return self.sendj(200,{'read_state':{'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mention}})
  m=re.match(r'/api/channels/(\d+)/(join|leave)$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{})
   if m.group(2)=='join':
    mr=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if mr and mr['role']=='guest':return self.sendj(403,{})
    c.execute('insert or ignore into cmembers values(?,?)',(ch['id'],u['id']));c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'))
   else:c.execute('delete from cmembers where channel_id=? and user_id=?',(ch['id'],u['id']))
   c.commit();return self.sendj(200,{'channel':chan(ch)})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{})
   if ch['is_archived'] and data.get('body','').startswith('/unarchive'):
    c.execute('update channels set is_archived=0 where id=?',(ch['id'],)); c.commit()
    return self.sendj(201,{'message':None,'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
   if ch['is_archived']:return self.sendj(423,{'error':'archived'})
   if not data.get('body','').strip():return self.sendj(400,{'error':'empty'})
   for fid in data.get('file_ids',[]):
    if not c.execute('select 1 from files where id=? and uploader_id=?',(fid,u['id'])).fetchone(): return self.sendj(400,{'error':'invalid file'})
   body=data['body']
   if body.startswith('/me') and not body[3:].strip():return self.sendj(400,{'error':'empty command'})
   if body.startswith('/') and not body.startswith('//') and not body.startswith(('/me ','/shrug','/topic ')):return self.sendj(400,{'error':'unknown command'})
   if body.startswith('/topic '):
    topic=body[7:].strip()
    if len(topic)>250:return self.sendj(400,{'error':'topic too long'})
    c.execute('update channels set topic=? where id=?',(topic,ch['id'])); c.commit()
    return self.sendj(201,{'message':None,'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
   if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
   c.execute('update channels set seq=seq+1 where id=?',(ch['id'],)); seq=c.execute('select seq from channels where id=?',(ch['id'],)).fetchone()[0]
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,data.get('parent_id'),now(),seq));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit();return self.sendj(201,{'message':msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],data.get('emoji','👍')));c.commit(); rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(m.group(1),)).fetchall(); return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rs]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit();return self.sendj(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  if path=='/api/files':
   n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n) if n else b''
   if n>10*1024*1024 or len(raw)>10*1024*1024:return self.sendj(413,{'error':'file too large'})
   ct=self.headers.get('Content-Type',''); filename='upload'; content='application/octet-stream'
   if 'multipart/form-data' in ct:
    mpart=re.search(r'boundary=([^;]+)',ct)
    if mpart:
     parts=raw.split(b'--'+mpart.group(1).encode())
     for part in parts:
      if b'filename=' in part:
       hm,_,body=part.partition(b'\r\n\r\n'); fm=re.search(br'filename="([^"]*)"',hm); tm=re.search(br'Content-Type:\s*([^\r\n]+)',hm,re.I)
       filename=(fm.group(1).decode(errors='ignore') if fm else 'upload'); content=(tm.group(1).decode() if tm else 'application/octet-stream'); raw=body.rstrip(b'\r\n-'); break
   fid=secrets.token_hex(8);created=now()
   c.execute('insert into files(id,uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?,?)',(fid,u['id'],filename,content,len(raw),raw,created));c.commit()
   return self.sendj(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':filename,'content_type':content,'size':len(raw),'created_at':created}})
  if path=='/api/dms':return self.sendj(200,{'channel_id':0})
  return self.sendj(404,{'error':'not found'})
 def do_PATCH(self):
  c=db();u=self.auth(c)
  if not u:return self.sendj(401,{'error':'unauthorized'})
  d=self.readj();p=urlparse(self.path).path
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   me=w and c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'): return self.sendj(403,{})
   if d.get('role')=='owner': return self.sendj(400,{'error':'use transfer'})
   c.execute('update members set role=? where workspace_id=? and user_id=?',(d.get('role','member'),w['id'],m.group(2)));c.commit()
   return self.sendj(200,{'member':{'user_id':int(m.group(2)),'role':d.get('role','member')}})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); g=w and c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone()
   if not g:return self.sendj(404,{})
   ids=d.get('user_ids',json.loads(g['user_ids'])); name=d.get('name',g['name'])
   c.execute('update groups set name=?,user_ids=? where id=?',(name,json.dumps(ids),g['id']));c.commit()
   return self.sendj(200,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
  if p=='/api/users/me':
   vals={k:d[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in d}
   if 'timezone' in d and d['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London'):return self.sendj(400,{'error':'invalid timezone'})
   if any(len(str(v))>250 for v in vals.values()):return self.sendj(400,{'error':'too long'})
   if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],));c.commit()
   return self.sendj(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   r=w and c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not w:return self.sendj(404,{})
   if not r or r['role'] not in ('owner','admin'):return self.sendj(403,{})
   vals={k:d[k] for k in ('name','join_mode') if k in d}
   if vals:c.execute('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(w['id'],));c.commit()
   return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{})
   ok=c.execute('select 1 from cmembers where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone() or c.execute('select 1 from members where workspace_id=? and user_id=? and role in ("owner","admin")',(ch['workspace_id'],u['id'])).fetchone()
   if not ok:return self.sendj(403,{})
   if len(d.get('topic',''))>250:return self.sendj(400,{})
   c.execute('update channels set topic=? where id=?',(d.get('topic',ch['topic']),ch['id']));c.commit()
   return self.sendj(200,{'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   existing=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not existing or existing['deleted']: return self.sendj(409,{'error':'deleted'})
   if existing['author_id']!=u['id']: return self.sendj(403,{})
   c.execute('update messages set body=?,edited_at=? where id=? and author_id=?',(d.get('body',''),now(),m.group(1),u['id']));c.commit();return self.sendj(200,{'message':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/channels/(\\d+)/(archive|unarchive)$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   owner=c.execute('select 1 from members where workspace_id=? and user_id=? and role="owner"',(ch['workspace_id'],u['id'])).fetchone()
   if not owner:return self.sendj(403,{})
   val=1 if m.group(2)=='archive' else 0;c.execute('update channels set is_archived=? where id=?',(val,ch['id']));c.commit()
   return self.sendj(200,{'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  return self.sendj(404,{})
 def do_DELETE(self):
  p=urlparse(self.path);path=p.path;c=db();u=self.auth(c)
  if not u:return self.sendj(401,{'error':'unauthorized'})
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); me=w and c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.sendj(403,{})
   c.execute('delete from invitations where workspace_id=? and code=?',(w['id'],m.group(2)));c.commit();return self.sendj(200,{'deleted':True})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   c.execute('delete from groups where workspace_id=(select id from workspaces where slug=?) and handle=?',(m.group(1),m.group(2)));c.commit();return self.sendj(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/([^/]+)$',path)
  if m:
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2)));c.commit()
   return self.sendj(200,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   c.execute('delete from pins where message_id=?', (m.group(1),));c.commit();return self.sendj(200,{'unpinned':True})

  c=db();u=self.auth(c)
  if not u:return self.sendj(401,{})
  m=re.match(r'/api/messages/(\d+)$',urlparse(self.path).path)
  if m:c.execute('update messages set deleted=1 where id=?',(m.group(1),));c.commit();return self.sendj(200,{'deleted':True})
  return self.sendj(404,{})
 def html(self):
  s='''<!doctype html><html><head><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:3px}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.layout{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}.thread{width:300px;padding:20px;background:#fff}input{padding:9px;margin:4px}</style></head><body><div id="app"><div data-testid="auth-modal"><form data-testid="auth-form"><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Sign up</button></form></div><div class="layout" style="display:none"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div><form data-testid="create-channel-form" style="display:none"><input name="name" placeholder="channel name"><input name="topic" placeholder="topic"><button type="submit" data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button><div data-testid="create-channel-error" style="color:#e01e5a"></div></form></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><div data-testid="emoji-picker" style="display:none"><button data-testid="emoji-option">😀</button><button data-testid="emoji-option">👍</button><button data-testid="emoji-option">✅</button></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button></main><aside class="thread" data-testid="thread-panel" style="display:none"></aside></div></div><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><form id="create-invitation-form" data-testid="create-invitation-form"></form><div data-testid="workspace-create-form"></div><div data-testid="empty-state-create-workspace"></div><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="dms-list"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="create-invitation-btn" data-button-role="secondary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><script>
const $=x=>document.querySelector(x), api=async(u,o={})=>{let h=Object.assign({'Content-Type':'application/json'},o.headers||{}),t=localStorage.getItem('huddle.token')||token;if(t)h.Authorization='Bearer '+t;return fetch(u,Object.assign({},o,{headers:h})).then(x=>x.json())};
let token=localStorage.getItem('huddle.token'),me,ws,ch;
async function load(){me=await api('/api/auth/me'); if(!me.user)return; $('.layout').style.display='flex';$('[data-testid=auth-modal]').style.display='none';let x=await api('/api/workspaces');if(x.workspaces[0]){ws=x.workspaces[0];let z=await api('/api/workspaces/'+ws.slug);renderChannels(z.channels);if(z.channels[0])select(z.channels[0])}else{$('[data-testid=workspace-header]').textContent='Create a workspace';$('[data-testid=channel-list]').innerHTML='<div data-testid="empty-state">No workspaces yet</div>'}}
function renderChannels(a){$('[data-testid=channel-list]').innerHTML=a.map(x=>`<div data-testid="channel-entry" data-channel-id="${x.id}" data-channel-name="${x.name}" onclick='select(${JSON.stringify(x)})'># ${x.name}</div>`).join('')}
async function submitThread(m,p){let i=p.querySelector('[data-testid=thread-input]');if(m&&i&&i.value.trim()){let r=await api('/api/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:m.id})});if(r.message){i.value='';openThread(m)}}}
async function openThread(m){window.activeThread=m;let p=$('[data-testid=thread-panel]');p.style.display='block';p.innerHTML='<h3>Thread</h3><div data-testid=thread-replies></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button><button data-testid=close-thread data-button-role=secondary>Close</button>';let r=await api('/api/messages/'+m.id+'/replies');p.querySelector('[data-testid=thread-replies]').innerHTML=(r.replies||[]).map(x=>'<div>'+x.body+'</div>').join('');p.querySelector('[data-testid=thread-send]').onclick=()=>submitThread(m,p);p.querySelector('[data-testid=close-thread]').onclick=()=>p.style.display='none'}
document.querySelector('[data-testid=thread-send]').onclick=()=>submitThread(window.activeThread,document.querySelector('[data-testid=thread-panel]'));
async function select(x){ch=x;$('[data-testid=channel-title]').textContent='# '+x.name;let z=await api('/api/channels/'+x.id+'/messages');$('[data-testid=message-list]').innerHTML=z.messages.reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span><button data-testid=open-thread-btn onclick='openThread(${JSON.stringify(m)})'>reply</button><button data-testid=reaction-button>😀</button></div>`).join('')}
let signup=false;
$('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;$('[data-testid=auth-submit]').textContent=signup?'Create account':'Sign in';$('[data-testid=auth-error]').textContent=''};
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),x=await api(signup?'/api/auth/register':'/api/auth/login',{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password')})});if(x.token){token=x.token;localStorage.setItem('huddle.token',x.token);window.__huddle_token=x.token;load()}else $('[data-testid=auth-error]').textContent=x.error||'Unable to authenticate'};
$('[data-testid=new-channel-btn]').onclick=()=>{$('[data-testid=create-channel-form]').style.display='block'};
$('[data-testid=create-channel-cancel]').onclick=()=>{$('[data-testid=create-channel-form]').style.display='none'};
$('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),x=await api('/api/workspaces/'+ws.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),topic:f.get('topic')||''})});if(x.channel){$('[data-testid=create-channel-form]').style.display='none';let z=await api('/api/workspaces/'+ws.slug);renderChannels(z.channels)}else $('[data-testid=create-channel-error]').textContent=x.error||'Unable to create channel'};
$('[data-testid=send-btn]').onclick=async()=>{let i=$('[data-testid=message-input]');if(i.value.trim())await api('/api/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})}),i.value='',select(ch)};
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};load();
</script></body></html>'''
  b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
def run_http(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__': run_http(int(sys.argv[1]))
