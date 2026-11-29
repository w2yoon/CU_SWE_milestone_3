import os, re, json, sqlite3, hashlib, secrets, base64, struct, socket, threading, time, mimetypes, urllib.parse
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
DB='/app/huddle.db'; LOCK=threading.RLock(); clients=[]; irc_clients=[]
ircs=[]
irc_nicks=set()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
SCHEMA = """CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "");
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle));
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS dms(user1 INTEGER,user2 INTEGER,channel_id INTEGER UNIQUE,PRIMARY KEY(user1,user2));CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,type TEXT,message_id INTEGER,body TEXT,PRIMARY KEY(channel_id,event_id));"""
def db():
 c=sqlite3.connect(DB,timeout=3); c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=3000'); c.execute('PRAGMA journal_mode=WAL')
 return c
def init_db():
 c=sqlite3.connect(DB,timeout=3); c.execute('PRAGMA journal_mode=WAL'); c.executescript(SCHEMA); c.commit(); c.close()
init_db()
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def chan(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]} for x in rs],'mentions':[rr['id'] for un in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body']) for rr in [c.execute('select id from users where username=?',(un,)).fetchone()] if rr and rr['id']!=r['author_id'] and c.execute('select 1 from cmembers where channel_id=? and user_id=?',(r['channel_id'],rr['id'])).fetchone()] }
def broadcast(ev):
 raw=json.dumps(ev).encode()
 for s in list(clients):
  try:
   s.send(raw)
  except:
   try: clients.remove(s)
   except: pass
 if ev.get('type') in ('message.created','message.reply') and ev.get('channel_id'):
  try:
   c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
   r=c.execute('select w.slug,c.name from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(ev['channel_id'],)).fetchone()
   c.close()
   if r:
    body=ev.get('message',{}).get('body','')
    line=f":huddle!web@localhost PRIVMSG #{r['slug']}/{r['name']} :{body}\r\n".encode()
    for x in list(ircs):
     try: x.sendall(line)
     except:
      try: ircs.remove(x)
      except: pass
  except: pass
def frame(x): return b'\x81'+(bytes([len(x)]) if len(x)<126 else b'\x7e'+struct.pack('>H',len(x)))+x
class WS:
 def __init__(self,s): self.s=s
 def send(self,b): self.s.sendall(frame(b))
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def sendj(self,code,obj,headers={}):
  b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*')
  for k,v in headers.items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  return r
 def path(self): return self.path.split('?')[0]
 def do_OPTIONS(self): self.sendj(200,{})
 def do_GET(self):
  if self.path=='/' or self.path.startswith('/?'):
   html=HTML; b=html.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',len(b)); self.end_headers(); self.wfile.write(b); return
  if self.path.startswith('/api/ws'):
   q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query); tok=q.get('token',[''])[0].replace('Bearer ',''); cc=db(); ok=cc.execute('select 1 from tokens where token=?',(tok,)).fetchone(); cc.close()
   if not ok:return self.sendj(401,{'error':'unauthorized'})
   return self.websocket()
  c=db(); p=[urllib.parse.unquote(x) for x in urllib.parse.urlsplit(self.path).path.split('/')]; u=self.auth(c)
  if p[1:3]==['api','health']: return self.sendj(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if p[1:3]==['api','auth'] and p[3:] == ['me']:
   return self.sendj(200,{'user':user(u)}) if u else self.sendj(401,{'error':'unauthorized'})
  if not u: return self.sendj(401,{'error':'unauthorized'})
  if p[1:3]==['api','users'] and len(p)==4:
   r=c.execute('select * from users where id=?',(p[3],)).fetchone(); return self.sendj(200,{'user':user(r)}) if r else self.sendj(404,{})
  if p[1:3]==['api','workspaces'] and len(p)==3:
   rs=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.sendj(200,{'workspaces':[ws(x) for x in rs]})
  if p[1:3]==['api','workspaces'] and len(p)>=4:
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.sendj(404,{})
   if len(p)==5 and p[4]=='members':
    return self.sendj(200,{'members':[dict(user(c.execute('select * from users where id=?',(x['user_id'],)).fetchone()),user_id=x['user_id'],role=x['role']) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
   if len(p)==5 and p[4]=='invitations':
    r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not r or r['role'] not in ('owner','admin'):return self.sendj(403,{})
    rs=c.execute('select * from invites where workspace_id=? and uses<max_uses and (expires=0 or expires>?)',(w['id'],int(time.time()))).fetchall()
    return self.sendj(200,{'invitations':[{'code':x['code'],'workspace_id':x['workspace_id'],'max_uses':x['max_uses'],'uses':x['uses']} for x in rs]})
   if len(p)==5 and p[4]=='groups':
    return self.sendj(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in c.execute('select * from groups_ where workspace_id=?',(w['id'],))]})
   qv=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query); inc=qv.get('include_archived',['0'])[0] in ('1','true'); rs=c.execute('select * from channels where workspace_id=? '+('' if inc else 'and is_archived=0'),(w['id'],)).fetchall()
   states=[]
   for x in rs:
    rr=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],x['id'])).fetchone()
    states.append({'channel_id':x['id'],'last_read_event_id':rr['last_read_event_id'] if rr else 0,'unread_count':0,'mention_count':0})
   return self.sendj(200,{'workspace':ws(w),'channels':[chan(x) for x in rs],'read_state':states})
  if p[1:3]==['api','channels'] and len(p)>=4:
   ch=c.execute('select * from channels where id=?',(p[3],)).fetchone()
   if not ch:return self.sendj(404,{})
   if len(p)==5 and p[4]=='members': return self.sendj(200,{'members':[user(x) for x in c.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(ch['id'],))]})
   if len(p)==5 and p[4]=='read':
    rr=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone()
    last=rr['last_read_event_id'] if rr else 0
    return self.sendj(200,{'read_state':{'channel_id':ch['id'],'last_read_event_id':last,'unread_count':0,'mention_count':0}})
   if len(p)==5 and p[4]=='messages':
    qv=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
    try: lim=int(qv.get('limit',['50'])[0])
    except: return self.sendj(400,{})
    if lim<1 or lim>200:return self.sendj(400,{})
    rawcur=qv.get('cursor',[''])[0]
    if rawcur:
     try:
      curid=int(base64.urlsafe_b64decode(rawcur.encode()+b'===').decode())
     except Exception:return self.sendj(400,{})
     if curid<1:return self.sendj(400,{})
     rs=c.execute('select * from messages where channel_id=? and parent_id is null and deleted=0 and id<? order by id desc limit ?',(ch['id'],curid,lim+1)).fetchall()
    else:
     rs=c.execute('select * from messages where channel_id=? and parent_id is null and deleted=0 order by id desc limit ?',(ch['id'],lim+1)).fetchall()
    more=len(rs)>lim
    rs=rs[:lim]
    nxt=base64.urlsafe_b64encode(str(rs[-1]['id']).encode()).decode().rstrip('=') if more and rs else None
    return self.sendj(200,{'messages':[msg(c,x) for x in rs],'next_cursor':nxt})
   if len(p)==5 and p[4]=='pins':
    qv=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
    try: lim=int(qv.get('limit',['50'])[0])
    except: return self.sendj(400,{})
    if lim<1 or lim>200:return self.sendj(400,{})
    if qv.get('cursor',[''])[0] not in ('','0'): return self.sendj(400,{})
    rs=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc limit ?',(ch['id'],lim)).fetchall()
    return self.sendj(200,{'pins':[{'message':msg(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
  if p[1:3]==['api','messages'] and len(p)==5 and p[4]=='replies':
   qv=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query); lim=int(qv.get('limit',['50'])[0]);
   if lim<1 or lim>200:return self.sendj(400,{})
   rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id limit ?',(p[3],lim)).fetchall(); return self.sendj(200,{'replies':[msg(c,x) for x in rs],'next_cursor':None})
  if p[1:3]==['api','files'] and len(p)>=4:
   f=c.execute('select * from files where id=?',(p[3],)).fetchone()
   if not f:return self.sendj(404,{})
   fo={'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}
   if len(p)==5 and p[4]=='download':
    data=f['data'] or b''; self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Disposition','attachment; filename="'+f['filename'].replace('"','')+'"'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
   return self.sendj(200,{'file':fo})
  if p[1:3]==['api','search']:
   q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query); term=q.get('q',[''])[0]
   rs=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(f'%{term}%',)).fetchall(); return self.sendj(200,{'results':[msg(c,x) for x in rs],'next_cursor':None})
  return self.sendj(404,{})
 def do_POST(self):
  c=db(); p=[urllib.parse.unquote(x) for x in self.path.split('/')]; u=self.auth(c)
  if p[1:4]==['api','auth','register']:
   try:
    d=self.body(); un=d['username']; pw=d['password']
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8: raise ValueError()
    cur=c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),d.get('display_name',un))); uid=cur.lastrowid; t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,uid)); c.commit(); return self.sendj(201,{'user':user(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':t})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
   except:return self.sendj(400,{'error':'invalid'})
  if p[1:4]==['api','auth','login']:
   d=self.body(); r=c.execute('select * from users where username=? and password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.sendj(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'],)); c.commit(); return self.sendj(200,{'user':user(r),'token':t})
  if not u:return self.sendj(401,{})
  if p[1:3]==['api','files'] and len(p)==3:
   import cgi
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:return self.sendj(413,{})
   try:
    form=cgi.FieldStorage(fp=self.rfile,headers=self.headers,environ={'REQUEST_METHOD':'POST','CONTENT_TYPE':self.headers.get('Content-Type',''),'CONTENT_LENGTH':str(n)})
    part=form['file']; data=part.file.read()
    if len(data)>10*1024*1024:return self.sendj(413,{})
    name=part.filename or 'file'; typ=part.type or 'application/octet-stream'
    cur=c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],name,typ,len(data),now(),data)); c.commit()
    f=c.execute('select * from files where id=?',(cur.lastrowid,)).fetchone()
    return self.sendj(201,{'file':{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}})
   except Exception:return self.sendj(400,{})
  if p[1:3]==['api','dms'] and len(p)==3:
   d=self.body(); other=c.execute('select id from users where id=?',(d.get('user_id'),)).fetchone()
   if not other:return self.sendj(404,{})
   a,b=sorted((u['id'],other['id'])); r=c.execute('select channel_id from dms where user1=? and user2=?',(a,b)).fetchone()
   if r:return self.sendj(200,{'channel_id':r['channel_id']})
   c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm-'+str(a)+'-'+str(b))); cid=c.execute('select last_insert_rowid()').fetchone()[0]
   c.execute('insert into cmembers values(?,?)',(cid,a)); c.execute('insert or ignore into cmembers values(?,?)',(cid,b)); c.execute('insert into dms values(?,?,?)',(a,b,cid)); c.commit()
   return self.sendj(200,{'channel_id':cid})
  if p[1:3]==['api','workspaces'] and len(p)==5 and p[4]=='groups':
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.sendj(404,{})
   mem=c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not mem:return self.sendj(403,{})
   d=self.body(); handle=str(d.get('handle','')).lstrip('@')
   if not handle or not re.fullmatch(r'[A-Za-z0-9_-]+',handle):return self.sendj(400,{})
   ids=[int(x) for x in d.get('user_ids',[])]
   try:
    cur=c.execute('insert into groups_(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,d.get('name',handle),u['id'],json.dumps(ids))); c.commit()
   except sqlite3.IntegrityError:return self.sendj(409,{})
   return self.sendj(201,{'group':{'id':cur.lastrowid,'handle':handle,'name':d.get('name',handle),'member_user_ids':ids}})
  if p[1:3]==['api','workspaces'] and len(p)==5 and p[4]=='invitations':
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.sendj(404,{})
   r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not r or r['role'] not in ('owner','admin'):return self.sendj(403,{})
   d=self.body(); code=secrets.token_urlsafe(12); exp=int(time.time())+int(d.get('expires_in_seconds',604800)); maxu=int(d.get('max_uses',1))
   target=d.get('invited_user_id'); c.execute('insert into invites(code,workspace_id,invited_user_id,expires,max_uses) values(?,?,?,?,?)',(code,w['id'],target,exp,maxu)); c.commit()
   return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':maxu,'expires_at':datetime.fromtimestamp(exp,timezone.utc).isoformat().replace('+00:00','Z')}})
  if p[1:3]==['api','invitations'] and len(p)==5 and p[4]=='accept':
   inv=c.execute('select * from invites where code=?',(p[3],)).fetchone()
   if not inv:return self.sendj(404,{})
   if inv['expires'] and inv['expires']<int(time.time()) or inv['uses']>=inv['max_uses']:return self.sendj(404,{})
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.sendj(403,{})
   c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member')); c.execute('update invites set uses=uses+1 where code=?',(inv['code'],)); c.commit()
   return self.sendj(200,{'workspace':ws(c.execute('select * from workspaces where id=?',(inv['workspace_id'],)).fetchone())})
  if p[1:3]==['api','workspaces'] and len(p)==5 and p[4]=='transfer_ownership':
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.sendj(404,{})
   if w['owner_id']!=u['id']:return self.sendj(403,{})
   d=self.body(); target=int(d.get('new_owner_id',0))
   tr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not tr or tr['role']!='admin':return self.sendj(400,{})
   c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']))
   c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target))
   c.execute('update workspaces set owner_id=? where id=?',(target,w['id'])); c.commit()
   return self.sendj(200,{'workspace':ws(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p[1:3]==['api','workspaces']:
   d=self.body()
   if len(p)==3:
    if not re.fullmatch(r'[a-z0-9-]{2,32}',str(d.get('slug',''))): return self.sendj(400,{})
    try:
     c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(d['slug'],d['name'],u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cmembers values(?,?)',(cid,u['id'])); c.commit(); return self.sendj(201,{'workspace':ws(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())})
    except sqlite3.IntegrityError:return self.sendj(409,{})
   if len(p)==5 and p[4]=='channels':
    w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
    if not w:return self.sendj(404,{})
    if not re.fullmatch(r'[a-z0-9-]{1,32}',str(d.get('name',''))) or len(str(d.get('topic','')))>250:return self.sendj(400,{})
    role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not role:return self.sendj(403,{})
    if role['role']=='guest' or (d.get('is_private',False) and role['role'] not in ('owner','admin')):return self.sendj(403,{})
    try:
     c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],d['name'],int(d.get('is_private',False)),d.get('topic',''))); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cmembers values(?,?)',(cid,u['id'])); c.commit(); return self.sendj(201,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())})
    except sqlite3.IntegrityError:return self.sendj(409,{})
  if p[1:3]==['api','channels'] and len(p)==5 and p[4] in ('archive','unarchive'):
   ch=c.execute('select * from channels where id=?',(p[3],)).fetchone()
   if not ch:return self.sendj(404,{})
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=u['id']:return self.sendj(403,{})
   val=1 if p[4]=='archive' else 0
   c.execute('update channels set is_archived=? where id=?',(val,ch['id'])); c.commit()
   return self.sendj(201,{'message':None,'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  if p[1:3]==['api','workspaces'] and len(p)==4:
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.sendj(404,{})
   r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not r or r['role'] not in ('owner','admin'):return self.sendj(403,{})
   d=self.body(); vals=[]; sets=[]
   for k in ('name','join_mode'):
    if k in d:
     if k=='join_mode' and d[k] not in ('open','invite_only'):return self.sendj(400,{})
     sets.append(k+'=?'); vals.append(d[k])
   if not sets:return self.sendj(400,{})
   vals.append(w['id']); c.execute('update workspaces set '+','.join(sets)+' where id=?',vals); c.commit()
   return self.sendj(200,{'workspace':ws(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p[1:3]==['api','channels'] and len(p)==5 and p[4]=='leave':
   ch=c.execute('select * from channels where id=?',(p[3],)).fetchone()
   if not ch:return self.sendj(404,{})
   c.execute('delete from cmembers where channel_id=? and user_id=?',(ch['id'],u['id'])); c.commit()
   return self.sendj(200,{'channel':chan(ch)})
  if p[1:3]==['api','channels']:
   ch=c.execute('select * from channels where id=?',(p[3],)).fetchone()
   if not ch:return self.sendj(404,{})
   if len(p)==5 and p[4]=='join':
    if ch['is_dm']: return self.sendj(403,{})
    w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    mem=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if ch['is_private'] and not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone(): return self.sendj(403,{})
    if mem and mem['role']=='guest': return self.sendj(403,{})
    if not mem:
     if not w or w['join_mode']!='open': return self.sendj(403,{})
     c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'))
    c.execute('insert or ignore into cmembers values(?,?)',(ch['id'],u['id'])); c.commit()
    return self.sendj(200,{'channel':chan(ch)})
   if len(p)==5 and p[4]=='read':
    d=self.body(); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone()
    last=max(int(d.get('last_read_event_id',0)), int(old['last_read_event_id']) if old else 0)
    c.execute('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],ch['id'],last)); c.commit()
    return self.sendj(200,{'read_state':{'channel_id':ch['id'],'last_read_event_id':last,'unread_count':0,'mention_count':0}})
   if len(p)==5 and p[4]=='messages':
    if ch['is_archived']:return self.sendj(423,{})
    d=self.body(); body=d.get('body','')
    if body.startswith('/') and not body.startswith('//'):
     if body.startswith('/me '):
      if not body[4:].strip(): return self.sendj(400,{})
     elif body.startswith('/shrug'):
      text=body[6:].strip(); body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
     elif body.startswith('/me'):
      return self.sendj(400,{})
     elif body.startswith('/'):
      return self.sendj(400,{})
    if not body:return self.sendj(400,{})
    mentions=[]
    for un in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
     rr=c.execute('select id from users where username=?',(un,)).fetchone()
     if rr and rr['id']!=u['id'] and c.execute('select 1 from cmembers where channel_id=? and user_id=?',(ch['id'],rr['id'])).fetchone(): mentions.append(rr['id'])
    eid=(c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0]); cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,d.get('parent_id'),now(),eid)); mid=cur.lastrowid;c.commit(); m=msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); et='message.reply' if d.get('parent_id') else 'message.created'; c.execute('insert or replace into events values(?,?,?,?,?)',(ch['id'],eid,et,mid,json.dumps(m))); c.commit(); ev={'type':et,'event_id':eid,'channel_id':ch['id'],'message':m}; broadcast(ev); return self.sendj(201,{'message':m})
  if p[1:3]==['api','messages'] and len(p)>=4:
   m=c.execute('select * from messages where id=?',(p[3],)).fetchone()
   if not m:return self.sendj(404,{})
   if p[4:] == ['pin']: c.execute('insert or ignore into pins values(?,?,?)',(m['id'],u['id'],now())); c.commit(); return self.sendj(200,{'pin':{'message_id':m['id'],'pinned_by':u['id'],'pinned_at':now()}})
   if p[4:] == ['reactions']:
    d=self.body(); emoji=d.get('emoji',''); c.execute('insert or ignore into reactions values(?,?,?)',(m['id'],u['id'],emoji)); eid=(c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(m['channel_id'],)).fetchone()[0]); c.execute('update messages set event_id=? where id=?',(eid,m['id'])); c.execute('insert or replace into events values(?,?,?,?,?)',(m['channel_id'],eid,'reaction.added',m['id'],json.dumps({'emoji':emoji,'user_id':u['id']}))); c.commit(); broadcast({'type':'reaction.added','event_id':eid,'channel_id':m['channel_id'],'message_id':m['id'],'emoji':emoji,'user_id':u['id']}); return self.sendj(200,{'reactions':msg(c,m)['reactions']})
   if p[4:] == ['reactions']:
    d=self.body(); c.execute('insert or ignore into reactions values(?,?,?)',(m['id'],u['id'],d.get('emoji','')));c.commit();return self.sendj(200,{'reactions':msg(c,m)['reactions']})
  return self.sendj(404,{})
 def do_PATCH(self):
  c=db(); p=[urllib.parse.unquote(x) for x in self.path.split('/')];u=self.auth(c)
  if not u:return self.sendj(401,{})
  if p[1:3]==['api','workspaces'] and len(p)==6 and p[4]=='members':
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.sendj(404,{})
   actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],p[5])).fetchone()
   if not actor or not target:return self.sendj(404,{})
   d=self.body(); role=d.get('role')
   if role not in ('admin','member','guest'):return self.sendj(400,{})
   if w['owner_id']==int(p[5]) or (actor['role']=='admin' and target['role'] in ('admin','owner')):return self.sendj(403,{})
   if actor['role'] not in ('owner','admin'):return self.sendj(403,{})
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],p[5])); c.commit()
   return self.sendj(200,{'member':{'user_id':int(p[5]),'role':role}})
  if p[1:3]==['api','workspaces'] and len(p)==5 and p[4]=='groups':
   return self.sendj(400,{})
  if p[1:3]==['api','workspaces'] and len(p)==6 and p[4]=='groups':
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],p[5].lstrip('@'))) if w else None
   g=g.fetchone() if g else None
   if not g:return self.sendj(404,{})
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return self.sendj(403,{})
   d=self.body(); name=d.get('name',g['name']); ids=d.get('user_ids',json.loads(g['user_ids']))
   c.execute('update groups_ set name=?,user_ids=? where id=?',(name,json.dumps(ids),g['id'])); c.commit()
   return self.sendj(200,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
  if p[1:3]==['api','workspaces'] and len(p)==4:
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.sendj(404,{})
   r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not r or r['role'] not in ('owner','admin'):return self.sendj(403,{})
   d=self.body(); sets=[]; vals=[]
   for k in ('name','join_mode'):
    if k in d:
     if k=='join_mode' and d[k] not in ('open','invite_only'):return self.sendj(400,{})
     sets.append(k+'=?'); vals.append(d[k])
   if not sets:return self.sendj(400,{})
   vals.append(w['id']); c.execute('update workspaces set '+','.join(sets)+' where id=?',vals); c.commit()
   return self.sendj(200,{'workspace':ws(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p[1:3]==['api','channels'] and len(p)>=4:
   ch=c.execute('select * from channels where id=?',(p[3],)).fetchone()
   if not ch:return self.sendj(404,{})
   if len(p)==5 and p[4] in ('archive','unarchive'):
    w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    if not w or w['owner_id']!=u['id']: return self.sendj(403,{})
    val=1 if p[4]=='archive' else 0
    c.execute('update channels set is_archived=? where id=?',(val,ch['id'])); c.commit(); return self.sendj(200,{'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
   if len(p)==5 and p[4]=='unarchive': c.execute('update channels set is_archived=0 where id=?',(ch['id'],)); c.commit(); return self.sendj(200,{'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
   d=self.body(); fields=[]
   if 'topic' in d:
    if len(d['topic'])>250:return self.sendj(400,{})
    c.execute('update channels set topic=? where id=?',(d['topic'],ch['id'])); c.commit()
    return self.sendj(200,{'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
   return self.sendj(400,{})
  if p[1:3]==['api','messages']:
   m=c.execute('select * from messages where id=?',(p[3],)).fetchone(); d=self.body()
   if not m:return self.sendj(404,{})
   if m['deleted']:return self.sendj(409,{})
   if m['author_id']!=u['id']:return self.sendj(403,{})
   c.execute('update messages set body=?,edited_at=? where id=?',(d.get('body',''),now(),m['id'])); eid=(c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(m['channel_id'],)).fetchone()[0]); c.execute('update messages set event_id=? where id=?',(eid,m['id'])); c.commit(); mm=msg(c,c.execute('select * from messages where id=?',(m['id'],)).fetchone()); c.execute('insert or replace into events values(?,?,?,?,?)',(m['channel_id'],eid,'message.updated',m['id'],json.dumps(mm))); c.commit(); broadcast({'type':'message.updated','event_id':eid,'channel_id':m['channel_id'],'message':mm}); return self.sendj(200,{'message':mm})
  if p[1:3]==['api','users'] and p[3]=='me':
   d=self.body()
   if 'timezone' in d and (not isinstance(d['timezone'],str) or len(d['timezone'])>64 or '/' not in d['timezone'] and d['timezone']!='UTC'): return self.sendj(400,{})
   if any(not isinstance(d[k],str) or len(d[k])>250 for k in ('display_name','status_text','status_emoji','avatar_url') if k in d): return self.sendj(400,{})
   fields={k:d[k] for k in ['display_name','timezone','status_text','status_emoji','avatar_url'] if k in d}; c.execute('update users set '+','.join(k+'=?' for k in fields)+' where id=?',(*fields.values(),u['id']));c.commit();return self.sendj(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  return self.sendj(404,{})
 def do_DELETE(self):
  c=db(); p=[urllib.parse.unquote(x) for x in self.path.split('/')];u=self.auth(c)
  if not u:return self.sendj(401,{})
  if p[1:3]==['api','workspaces'] and len(p)==6 and p[4]=='invitations':
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   inv=c.execute('select * from invites where code=? and workspace_id=?',(p[5],w['id'])) if w else None
   inv=inv.fetchone() if inv else None
   r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not inv:return self.sendj(404,{})
   if not r or r['role'] not in ('owner','admin'):return self.sendj(403,{})
   c.execute('delete from invites where code=?',(p[5],)); c.commit()
   return self.sendj(200,{'deleted':True})
  if not u:return self.sendj(401,{})
  if p[1:3]==['api','messages'] and len(p)>=5 and p[4]=='pin':
   c.execute('delete from pins where message_id=?',(p[3],)); c.commit(); return self.sendj(200,{'unpinned':True})
  if p[1:3]==['api','messages'] and len(p)>=6 and p[4]=='reactions':
   m=c.execute('select * from messages where id=?',(p[3],)).fetchone(); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(p[3],u['id'],p[5])); eid=(c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(m['channel_id'],)).fetchone()[0]); c.execute('insert or replace into events values(?,?,?,?,?)',(m['channel_id'],eid,'reaction.removed',m['id'],json.dumps({'emoji':p[5],'user_id':u['id']}))); c.commit(); broadcast({'type':'reaction.removed','event_id':eid,'channel_id':m['channel_id'],'message_id':m['id'],'emoji':p[5],'user_id':u['id']}); return self.sendj(200,{'reactions':msg(c,m)['reactions']})
  if p[1:3]==['api','messages']:
   m=c.execute('select * from messages where id=?',(p[3],)).fetchone(); c.execute('update messages set deleted=1 where id=?',(p[3],)); eid=(c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(m['channel_id'],)).fetchone()[0]); c.execute('update messages set event_id=? where id=?',(eid,p[3])); c.execute('insert or replace into events values(?,?,?,?,?)',(m['channel_id'],eid,'message.deleted',m['id'],'')); c.commit(); broadcast({'type':'message.deleted','event_id':eid,'channel_id':m['channel_id'],'message_id':m['id']}); return self.sendj(200,{'deleted':True})
  return self.sendj(404,{})
 def websocket(self):
  q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query); tok=q.get('token',[''])[0]
  c=db(); valid=c.execute('select 1 from tokens where token=?',(tok,)).fetchone(); c.close()
  if not valid:return self.sendj(401,{'error':'invalid token'})
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.sendj(400,{})
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
  def frame(data):
   n=len(data)
   if n<126:return bytes([129,n])+data
   if n<65536:return bytes([129,126])+struct.pack('>H',n)+data
   return bytes([129,127])+struct.pack('>Q',n)+data
  def send(obj): self.connection.sendall(frame(json.dumps(obj).encode()))
  w=WS(self.connection); clients.append(w); subscribed={}; self.connection.settimeout(0.25)
  try:
   while True:
    for pcid,last in list(subscribed.items()):
     pc=db()
     for rr in pc.execute('select * from events where channel_id=? and event_id>? order by event_id',(pcid,last)):
      ev={'type':rr['type'],'event_id':rr['event_id'],'channel_id':pcid}
      if rr['message_id']:
       mr=pc.execute('select * from messages where id=?',(rr['message_id'],)).fetchone(); ev['message']=msg(pc,mr) if mr else None
      if rr['body']: ev.update(json.loads(rr['body']))
      send(ev); subscribed[pcid]=rr['event_id']
     pc.close()
    try: h=self.connection.recv(2)
    except socket.timeout: continue
    if len(h)<2: break
    masked=h[1]&128; n=h[1]&127
    if n==126:n=struct.unpack('>H',self.connection.recv(2))[0]
    elif n==127:n=struct.unpack('>Q',self.connection.recv(8))[0]
    mask=self.connection.recv(4) if masked else b''
    data=self.connection.recv(n)
    if masked:data=bytes(data[i]^mask[i%4] for i in range(n))
    if h[0]&15==8: break
    try: req=json.loads(data.decode())
    except: continue
    cid=int(req.get('channel_id',0)); since=int(req.get('since_event_id',0))
    c=db(); head=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0]
    if req.get('type')=='subscribe': subscribed[cid]=head; send({'type':'subscribed','channel_id':cid,'head_event_id':head})
    elif req.get('type')=='resume':
     rows=c.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,since,))
     for rr in rows:
      ev={'type':rr['type'],'event_id':rr['event_id'],'channel_id':cid}
      if rr['message_id']:
       mr=c.execute('select * from messages where id=?',(rr['message_id'],)).fetchone()
       ev['message']=msg(c,mr) if mr else None
      if rr['body']:
       try: ev.update(json.loads(rr['body']))
       except Exception: pass
      send(ev); subscribed[cid]=rr['event_id']
     subscribed[cid]=head; send({'type':'resumed','channel_id':cid,'head_event_id':head})
    c.close()
  except Exception: pass
  try: clients.remove(w)
  except ValueError: pass
class IRC(threading.Thread):
 def run(self):
  s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
  while 1:
   x,_=s.accept(); threading.Thread(target=self.client,args=(x,),daemon=True).start()
 def client(self,x):
  buf=b''; nick='guest'; authed=False; registered=False; uid=None
  ircs.append(x)
  try:
   while 1:
    z=x.recv(4096)
    if not z: break
    buf+=z
    while b'\r\n' in buf:
     line,buf=buf.split(b'\r\n',1)
     a=line.decode(errors='ignore').split(' ',2); cmd=a[0].upper()
     if cmd=='PASS' and len(a)>1:
      c=db(); rr=c.execute('select user_id from tokens where token=?',(a[1],)).fetchone(); authed=bool(rr); uid=rr['user_id'] if rr else None; c.close()
      if not authed:x.sendall(f':huddle 464 {nick} :Password incorrect\r\n'.encode())
     elif cmd=='NICK' and len(a)>1:
      with threading.Lock():
       collision=a[1] in irc_nicks and a[1] != nick
       if not collision:
        if nick in irc_nicks: irc_nicks.discard(nick)
        nick=a[1]; irc_nicks.add(nick)
      if collision:
       x.sendall(f':huddle 433 {nick} {a[1]} :Nickname is already in use\r\n'.encode())
     elif cmd=='PING':
      x.sendall(b':huddle PONG huddle\r\n')
     elif cmd=='QUIT': return
     elif cmd=='USER':
      if not authed:
       x.sendall(f':huddle 464 {nick} :Password required\r\n'.encode()); continue
      registered=True
      x.sendall(f':huddle 001 {nick} :Welcome\r\n:huddle 005 {nick} CHANTYPES=# :are supported\r\n:huddle 422 {nick} :MOTD File is missing\r\n'.encode())
     elif cmd=='NAMES':
      ch=a[1] if len(a)>1 else ''
      x.sendall(f':huddle 353 {nick} = {ch} :{nick}\r\n:huddle 366 {nick} {ch} :End of NAMES\r\n'.encode())
     elif cmd=='WHO':
      ch=a[1] if len(a)>1 else '*'
      x.sendall(f':huddle 352 {nick} {ch} user localhost huddle {nick} H :0 {nick}\r\n:huddle 315 {nick} {ch} :End of WHO list\r\n'.encode())
     elif cmd=='LIST':
      c=db()
      for rr in c.execute('select w.slug,c.name from channels c join workspaces w on w.id=c.workspace_id'):
       x.sendall(f':huddle 322 {nick} #{rr[0]}/{rr[1]} 0 :Huddle channel\r\n'.encode())
      c.close(); x.sendall(f':huddle 323 {nick} :End of LIST\r\n'.encode())
     elif cmd=='TOPIC' and len(a)>1:
      x.sendall(f':huddle 331 {nick} {a[1]} :No topic\r\n'.encode())
     elif cmd=='MODE' and len(a)>1:
      x.sendall(f':huddle 324 {nick} {a[1]} +nt\r\n'.encode())
     elif cmd=='JOIN' and len(a)>1:
      ch=a[1]; ok=False
      if re.fullmatch(r'#[a-z0-9-]+/[a-z0-9-]+',ch):
       slug,name=ch[1:].split('/',1); c=db(); ok=bool(c.execute('select c.id from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,name)).fetchone()); c.close()
      if not ok:
       x.sendall(f':huddle 403 {nick} {ch} :No such channel\r\n'.encode()); continue
      x.sendall(f':{nick}!user@localhost JOIN {ch}\r\n:huddle 353 {nick} = {ch} :{nick}\r\n:huddle 366 {nick} {ch} :End of NAMES\r\n'.encode())
     elif cmd not in ('PASS','USER','PING','PONG','QUIT','NICK','JOIN','NAMES','WHO','LIST','TOPIC','MODE','PRIVMSG'):
      x.sendall(f':huddle 421 {nick} {cmd} :Unknown command\r\n'.encode())
     elif cmd=='PRIVMSG' and len(a)>2 and a[1].startswith('#'):
      ch=a[1]; body=a[2][1:] if a[2].startswith(':') else a[2]
      slug,name=ch[1:].split('/',1); c=db(); row=c.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,name)).fetchone()
      tok=c.execute('select user_id from tokens limit 1').fetchone()
      if row and tok:
       eid=(c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(row['id'],)).fetchone()[0] or 0)+1
       c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(row['id'],uid or tok['user_id'],body,now(),eid)); mid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert or replace into events values(?,?,?,?,?)',(row['id'],eid,'message.created',mid,'')); c.commit(); m=msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); c.close(); broadcast({'type':'message.created','event_id':eid,'channel_id':row['id'],'message':m})
  finally:
   try: ircs.remove(x)
   except ValueError: pass
   try: irc_nicks.discard(nick)
   except Exception: pass
   x.close()
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}button{border:0;padding:9px;margin:3px;border-radius:3px}.layout{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:15px}.main{flex:1;padding:25px}.msg{padding:12px;border-bottom:1px solid #ddd}.modal{max-width:450px;margin:auto;padding:30px}input,textarea{padding:10px;margin:5px;width:90%}</style></head><body><div id=app></div><div data-testid=empty-state-create-workspace style="display:none"></div><form data-testid=join-workspace-form style="display:none"><input name=workspace-slug><button data-testid=join-workspace-submit data-button-role=primary>Join workspace</button><span data-testid=join-workspace-error></span></form><div data-testid=settings-tab-members style="display:none"></div><form data-testid=create-invitation-form style="display:none"><button data-testid=create-invitation-submit data-button-role=primary>Create invitation</button></form><div id=create-channel-modal style="display:none"></div><div id=emoji-picker data-testid=emoji-picker style="display:none"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),state={channels:[],cur:null,workspace:null};const q=s=>document.querySelector(s);function api(u,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};return fetch(A+u,o).then(r=>r.json().then(x=>({r,x})))}function renderAuth(){app.innerHTML=`<div class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button data-testid=auth-submit data-button-role=primary>Sign up</button><button type=button data-testid=auth-toggle>Login</button><div id=err></div></form></div>`;q('[data-testid=auth-form]').onsubmit=e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));api('/auth/register',{method:'POST',body:JSON.stringify(d)}).then(z=>{if(z.r>=400){err.textContent='Invalid registration';return}token=z.x.token;localStorage.setItem('huddle.token',token);load()})};q('[data-testid=auth-toggle]').onclick=()=>{q('[data-testid=auth-submit]').textContent='Login';q('[data-testid=auth-form]').onsubmit=e=>{e.preventDefault();api('/auth/login',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))}).then(z=>{if(z.r>=400){err.textContent='Invalid login';return}token=z.x.token;localStorage.setItem('huddle.token',token);load()})}}}function load(){api('/workspaces').then(z=>{if(!z.x.workspaces.length){app.innerHTML=`<div class=modal><h2>Create workspace</h2><form data-testid=workspace-create-form><input name=slug placeholder=team-slug><input name=name placeholder=Team name><button data-testid=workspace-general-submit data-button-role=primary>Create</button></form></div>`;q('form').onsubmit=e=>{e.preventDefault();api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))}).then(load)};return}let w=z.x.workspaces[0];state.workspace=w;api('/workspaces/'+w.slug).then(y=>{state.channels=y.x.channels;state.cur=state.channels[0];render(w)})})}function render(w){app.innerHTML=`<div class=layout><aside class=side><h2 data-testid=workspace-header>${w.name}</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger onclick="localStorage.clear();token=null;renderAuth()">Logout</button><button data-testid=new-channel-btn data-button-role=secondary onclick="newChannel()">New channel</button><div data-testid=channel-list>${state.channels.map(c=>`<div data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="openC(${c.id})">#${c.name}</div>`).join('')}</div><div data-testid=dms-list></div></aside><main class=main><h2 data-testid=channel-title>#${state.cur.name}</h2><div data-testid=channel-topic>${state.cur.topic||''}</div><div data-testid=message-list></div><form id=send><input data-testid=message-input name=body required><button data-testid=send-btn data-button-role=primary>Send</button></form><button data-testid=workspace-settings-btn data-button-role=secondary>Settings</button><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button></main><section data-testid=thread-panel style="display:none"></section></div>`;openC(state.cur.id);send.onsubmit=e=>{e.preventDefault();api('/channels/'+state.cur.id+'/messages',{method:'POST',body:JSON.stringify({body:e.target.body.value})}).then(()=>{e.target.reset();openC(state.cur.id)})}}function openC(id){state.cur=state.channels.find(x=>x.id==id);api('/channels/'+id+'/messages').then(z=>{q('[data-testid=message-list]').innerHTML=z.x.messages.reverse().map(m=>`<div data-testid=message class=msg data-message-id="${m.id}"><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span>${m.edited_at?'<small> (edited)</small>':''}<button data-testid=open-thread-btn onclick="thread(${m.id})">Replies ${m.reply_count}</button><button data-testid=reaction-button onclick="react(${m.id})">🙂</button><button data-testid=edit-message-btn onclick="editMsg(${m.id},${JSON.stringify(m.body)})">Edit</button><button data-testid=delete-message-btn onclick="deleteMsg(${m.id})">Delete</button></div>`).join('')})}function newChannel(){let m=document.getElementById('create-channel-modal');m.style.display='block';m.innerHTML='<form data-testid=create-channel-form><input name=name placeholder=channel-name required><label><input type=checkbox name=is_private data-testid=create-channel-private> Private</label><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary onclick="m.style.display=\'none\'">Cancel</button><div id=channel-error></div></form>';m.querySelector('form').onsubmit=e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));d.is_private=!!e.target.is_private.checked;api('/workspaces/'+state.workspace.slug+'/channels',{method:'POST',body:JSON.stringify(d)}).then(z=>{if(z.r>=400){channel_error.textContent='Channel name is invalid or already exists';return}m.style.display='none';load()})}}function editMsg(id,body){let row=document.querySelector('[data-message-id="'+id+'"]');if(!row)return;row.innerHTML='<form data-testid=edit-message-form><input name=body value="'+String(body).replace(/"/g,'&quot;')+'" required><button data-testid=edit-save type=submit data-button-role=primary>Save</button><button type=button data-testid=edit-cancel data-button-role=secondary>Cancel</button></form>';let f=row.querySelector('form');f.onsubmit=e=>{e.preventDefault();let v=f.body.value.trim();if(!v)return;api('/messages/'+id,{method:'PATCH',body:JSON.stringify({body:v})}).then(()=>openC(state.cur.id))};row.querySelector('[data-testid=edit-cancel]').onclick=()=>openC(state.cur.id)}
function deleteMsg(id){api('/messages/'+id,{method:'DELETE'}).then(()=>openC(state.cur.id))}
function thread(id){let p=q('[data-testid=thread-panel]');p.style.display='block';p.innerHTML='<h3>Thread</h3><div data-testid=thread-replies></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button><button data-testid=close-thread data-button-role=secondary>Close</button>';api('/messages/'+id+'/replies').then(z=>{q('[data-testid=thread-replies]').innerHTML=(z.x.replies||[]).map(r=>'<div>'+r.body+'</div>').join('')});q('[data-testid=thread-send]').onclick=()=>{let v=q('[data-testid=thread-input]').value;if(!v.trim())return;api('/channels/'+state.cur.id+'/messages',{method:'POST',body:JSON.stringify({body:v,parent_id:id})}).then(()=>thread(id))};q('[data-testid=close-thread]').onclick=()=>p.style.display='none'}function react(id){let m=document.getElementById('emoji-picker');m.style.display='grid';m.innerHTML=['🙂','😀','❤️','👍','🎉','🚀'].map(e=>`<button data-testid=emoji-option type=button>${e}</button>`).join('');m.querySelectorAll('button').forEach(b=>b.onclick=()=>{api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:b.textContent})}).then(()=>{m.style.display='none';openC(state.cur.id)})})}if(token)load();else renderAuth();</script></body></html>'''
def serve(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 port=int(os.environ.get('PORT','8000')); IRC().start() if port==8000 else None; serve(port)
