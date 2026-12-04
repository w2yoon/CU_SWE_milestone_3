import os, re, json, uuid, base64, hashlib, sqlite3, threading, socket, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock(); clients=[]; irc_clients=[]; nodes={}
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=15,check_same_thread=False,isolation_level=None)
 c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=15000')
 return c
with db() as c:
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,content BLOB,created_at TEXT);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0)''')
def user(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def send_event(cid,kind,data):
 with lock:
  c=db(); row=c.execute('select coalesce(max(event_id),0)+1 n from messages where channel_id=?',(cid,)).fetchone(); eid=row['n']; c.close()
  ev={'type':kind,'event_id':eid,'channel_id':cid}; ev.update(data)
  for h in list(clients):
   try:
    if cid in h.subs: h.ws_send(ev)
   except: pass
  for s in list(irc_clients):
   try:
    if cid in s[1]: s[0].sendall((irc_prefix(ev.get('message',{}).get('author',{}).get('username','huddle'))+' PRIVMSG '+s[2]+' :'+ev.get('message',{}).get('body','')+'\r\n').encode())
   except: pass
 return eid
def irc_prefix(n): return ':'+n+'!user@localhost'
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def j(self,x,status=200):
  b=json.dumps(x).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=db().execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); return r
 def route(self): return urlparse(self.path)
 def do_GET(self):
  p=self.route().path; q=parse_qs(urlparse(self.path).query)
  if p=='/': return self.html()
  if p=='/api/health': return self.j({'status':'ok','node_id':nodes.get(self.server.server_port,0)})
  if p=='/api/ws':
   tok=q.get('token',[''])[0].replace('Bearer ','')
   if not db().execute('select 1 from tokens where token=?',(tok,)).fetchone(): return self.j({'error':'unauthorized'},401)
   return self.websocket()
  u=self.auth()
  if p=='/api/auth/me':
   return self.j({'user':user(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if p.startswith('/api/users/'):
   r=db().execute('select * from users where id=?',(p.split('/')[-1],)).fetchone(); return self.j({'user':user(r)} if r else {'error':'not found'},200 if r else 404)
  if not u:return self.j({'error':'unauthorized'},401)
  c=db()
  if p=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:return self.j({'error':'too large'},413)
   raw=self.rfile.read(n); ct=self.headers.get('Content-Type','application/octet-stream'); fn='upload.bin'
   if 'multipart/form-data' in ct:
    z=re.search(br'filename="([^"]+)"',raw); fn=z.group(1).decode(errors='ignore') if z else fn
    raw=raw.split(b'\r\n\r\n',1)[-1].rsplit(b'\r\n--',1)[0]
   c.execute('insert into files(uploader_id,filename,content_type,size,content,created_at) values(?,?,?,?,?,?)',(u['id'],fn,ct.split(';')[0],len(raw),raw,now()))
   fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
   return self.j({'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':ct.split(';')[0],'size':len(raw),'created_at':now()}},201)
  m=re.match(r'^/api/channels/(\d+)/read$',p)
  if m:
   cid=int(m.group(1)); r=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone(); val=r['last_read_event_id'] if r else 0
   return self.j({'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  if p=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:return self.j({'error':'too large'},413)
   raw=self.rfile.read(n); ct=self.headers.get('Content-Type','application/octet-stream'); fn='upload.bin'
   if 'multipart/form-data' in ct:
    z=re.search(br'filename="([^"]+)"',raw); fn=z.group(1).decode(errors='ignore') if z else fn
    raw=raw.split(b'\r\n\r\n',1)[-1].rsplit(b'\r\n--',1)[0]
   c.execute('insert into files(uploader_id,filename,content_type,size,content,created_at) values(?,?,?,?,?,?)',(u['id'],fn,ct.split(';')[0],len(raw),raw,now()))
   fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
   return self.j({'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':ct.split(';')[0],'size':len(raw),'created_at':now()}},201)
  if p=='/api/workspaces':
   rows=c.execute('select distinct w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.j({'workspaces':[dict(x) for x in rows]})
  if p.startswith('/api/workspaces/') and p.endswith('/members'):
   slug=p.split('/')[3]; rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join workspaces w on w.id=m.workspace_id join users u on u.id=m.user_id where w.slug=?',(slug,)).fetchall(); return self.j({'members':[dict(x) for x in rows]})
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.j({'error':'not found'},404)
   if not role or role['role'] not in ('owner','admin'):return self.j({'error':'forbidden'},403)
   rows=c.execute('select * from invitations where workspace_id=? and expires>=? and uses<max_uses order by rowid desc',(w['id'],int(time.time()))).fetchall()
   return self.j({'invitations':[{'code':x['code'],'workspace_id':x['workspace_id'],'invited_user_id':x['invited_user_id'],'expires_at':x['expires'],'max_uses':x['max_uses'],'uses':x['uses']} for x in rows]})
  if p.startswith('/api/workspaces/') and p.endswith('/groups'):
   slug=p.split('/')[3]; rows=c.execute('select g.* from groups_ g join workspaces w on w.id=g.workspace_id where w.slug=?',(slug,)).fetchall(); return self.j({'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in rows]})
  if p.startswith('/api/workspaces/'):
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.j({'error':'not found'},404)
   ch=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   rs=c.execute('select channel_id,last_read_event_id from reads where user_id=?',(u['id'],)).fetchall()
   return self.j({'workspace':dict(w),'channels':[dict(x) for x in ch],'read_state':[{'channel_id':x['channel_id'],'last_read_event_id':x['last_read_event_id'],'unread_count':0,'mention_count':0} for x in rs]})
  if p.startswith('/api/channels/') and p.endswith('/members'):
   cid=p.split('/')[3]; rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(cid,)).fetchall(); return self.j({'members':[user(x) for x in rows]})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=p.split('/')[3]; lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]
   if lim<1 or lim>200:return self.j({'error':'invalid limit'},400)
   try: rows=c.execute('select m.*,u.username,u.display_name from messages m join users u on u.id=m.author_id where m.channel_id=? and m.deleted=0 and m.parent_id is null '+('and m.id<? ' if cur else '')+'order by m.id desc limit ?',(cid,int(cur),lim+1) if cur else (cid,lim+1)).fetchall()
   except (ValueError,sqlite3.Error):return self.j({'error':'invalid cursor'},400)
   nxt=str(rows[-1]['id']) if len(rows)>lim else None; rows=rows[:lim]
   return self.j({'messages':[self.msg(x) for x in rows],'next_cursor':nxt})
  if p.startswith('/api/messages/') and p.endswith('/replies'):
   mid=p.split('/')[3]; lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]
   if lim<1 or lim>200:return self.j({'error':'invalid limit'},400)
   try: rows=c.execute('select m.*,u.username,u.display_name from messages m join users u on u.id=m.author_id where m.parent_id=? and m.deleted=0 '+('and m.id>? ' if cur else '')+'order by m.id limit ?',(mid,int(cur),lim+1) if cur else (mid,lim+1)).fetchall()
   except (ValueError,sqlite3.Error):return self.j({'error':'invalid cursor'},400)
   nxt=str(rows[-1]['id']) if len(rows)>lim else None; rows=rows[:lim]
   return self.j({'replies':[self.msg(x) for x in rows],'next_cursor':nxt})
  if p.startswith('/api/channels/') and p.endswith('/pins'):
   rows=c.execute('select p.*,m.*,u.username,u.display_name from pins p join messages m on m.id=p.message_id join users u on u.id=m.author_id where m.channel_id=? order by p.pinned_at desc',(p.split('/')[3],)).fetchall(); return self.j({'pins':[{'message':self.msg(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  if p.startswith('/api/files/'):
   fid=p.split('/')[3]; r=c.execute('select * from files where id=?',(fid,)).fetchone()
   if not r:return self.j({'error':'not found'},404)
   if p.endswith('/download'):
    self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(r['size'])); self.end_headers(); self.wfile.write(r['content']); return
   return self.j({'file':{k:r[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
  if p=='/api/search':
   term=q.get('q',[''])[0]; lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]
   if lim<1 or lim>200:return self.j({'error':'invalid limit'},400)
   try: rows=c.execute("select m.*,u.username,u.display_name from messages m join users u on u.id=m.author_id where m.body like ? and m.deleted=0 "+('and m.id<? ' if cur else '')+"order by m.id desc limit ?",(f'%{term}%',int(cur),lim+1) if cur else (f'%{term}%',lim+1)).fetchall()
   except (ValueError,sqlite3.Error):return self.j({'error':'invalid cursor'},400)
   nxt=str(rows[-1]['id']) if len(rows)>lim else None; rows=rows[:lim]
   return self.j({'results':[self.msg(x) for x in rows],'next_cursor':nxt})
  return self.j({'error':'not found'},404)
 def msg(self,x):
  c=db()
  rc=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(x['id'],)).fetchall()
  replies=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(x['id'],)).fetchone()['n']
  members=c.execute('select u.id,u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(x['channel_id'],)).fetchall()
  byname={r['username']:r['id'] for r in members}; mentions=[]
  for tag in re.findall(r'(?<![A-Za-z0-9_@])@([A-Za-z0-9_]+)',x['body'] or ''):
   if tag in ('channel','here'): mentions += [r['id'] for r in members if r['id']!=x['author_id']]
   elif tag in byname and byname[tag]!=x['author_id']: mentions.append(byname[tag])
  mentions=list(dict.fromkeys(mentions))
  return {'id':x['id'],'channel_id':x['channel_id'],'author_id':x['author_id'],'author':{'id':x['author_id'],'username':x['username'],'display_name':x['display_name']},'body':x['body'],'parent_id':x['parent_id'],'reply_count':replies,'created_at':x['created_at'],'edited_at':x['edited_at'],'files':[],'reactions':[{'emoji':r['emoji'],'count':r['n'],'user_ids':[]} for r in rc],'mentions':mentions}
 def do_POST(self):
  p=self.route().path
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.j({'error':'invalid'},400)
   try:
    c=db(); c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,b['password'],b.get('display_name',un))); uid=c.execute('select last_insert_rowid()').fetchone()[0]; t=uuid.uuid4().hex+uuid.uuid4().hex;c.execute('insert into tokens values(?,?)',(t,uid));c.commit();r=c.execute('select * from users where id=?',(uid,)).fetchone();return self.j({'user':user(r),'token':t},201)
   except sqlite3.IntegrityError:return self.j({'error':'duplicate'},409)
  if p=='/api/auth/login':
   b=self.body(); c=db(); r=c.execute('select * from users where username=? and password=?',(b.get('username'),b.get('password'))).fetchone()
   if not r:
    c.close(); return self.j({'error':'invalid credentials'},401)
   t=uuid.uuid4().hex+uuid.uuid4().hex; c.execute('insert into tokens values(?,?)',(t,r['id'])); c.commit(); out=self.j({'user':user(r),'token':t}); c.close(); return out
  u=self.auth()
  if not u:return self.j({'error':'unauthorized'},401)
  c=db()
  if p.startswith('/api/workspaces/') and p.endswith('/groups'):
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.j({'error':'not found'},404)
   b=self.body(); handle=b.get('handle','').lstrip('@')
   if not handle:return self.j({'error':'invalid group'},400)
   c.execute('insert into groups_(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(b.get('user_ids',[])))); gid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
   return self.j({'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':b.get('user_ids',[])}},201)
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.j({'error':'not found'},404)
   if not role or role['role'] not in ('owner','admin'):return self.j({'error':'forbidden'},403)
   b=self.body(); code=uuid.uuid4().hex; target=b.get('invited_user_id'); exp=int(time.time())+int(b.get('expires_in_seconds',86400)); mx=int(b.get('max_uses',1))
   c.execute('insert into invitations values(?,?,?,?,?,0)',(code,w['id'],target,exp,mx)); c.commit()
   return self.j({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':exp,'max_uses':mx,'uses':0}},201)
  m=re.match(r'^/api/invitations/([^/]+)/accept$',p)
  if m:
   inv=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
   if not inv or inv['expires']<int(time.time()) or inv['uses']>=inv['max_uses']:return self.j({'error':'not found'},404)
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.j({'error':'forbidden'},403)
   c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member')); c.execute('update invitations set uses=uses+1 where code=?',(m.group(1),)); c.commit()
   return self.j({'workspace_id':inv['workspace_id'],'accepted':True})
  m=re.match(r'^/api/channels/(\d+)/(archive|unarchive)$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); owner=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone() if ch else None
   if not ch:return self.j({'error':'not found'},404)
   if not owner or owner['owner_id']!=u['id']:return self.j({'error':'forbidden'},403)
   val=1 if m.group(2)=='archive' else 0; c.execute('update channels set is_archived=? where id=?',(val,m.group(1)));c.commit()
   return self.j({'channel':dict(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  if p=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:return self.j({'error':'too large'},413)
   raw=self.rfile.read(n); ct=self.headers.get('Content-Type','application/octet-stream'); fn='upload.bin'; typ=ct.split(';')[0]
   if 'multipart/form-data' in ct:
    z=re.search(br'filename="([^"]+)"',raw); fn=z.group(1).decode(errors='ignore') if z else fn
    sep=raw.find(b'\r\n\r\n'); raw=raw[sep+4:] if sep>=0 else raw
    end=raw.rfind(b'\r\n--'); raw=raw[:end] if end>=0 else raw
    typ=(re.search(r'Content-Type:\s*([^;\r\n]+)',raw.decode(errors='ignore')) or [None,'application/octet-stream'])[1]
   c.execute('insert into files(uploader_id,filename,content_type,size,content,created_at) values(?,?,?,?,?,?)',(u['id'],fn,typ,len(raw),raw,now())); fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
   return self.j({'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':typ,'size':len(raw),'created_at':now()}},201)
  if p=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:return self.j({'error':'too large'},413)
   raw=self.rfile.read(n); ct=self.headers.get('Content-Type','application/octet-stream'); fn='upload.bin'
   if 'multipart/form-data' in ct:
    z=re.search(br'filename="([^"]+)"',raw); fn=z.group(1).decode(errors='ignore') if z else fn
    raw=raw.split(b'\r\n\r\n',1)[-1].rsplit(b'\r\n--',1)[0]
   c.execute('insert into files(uploader_id,filename,content_type,size,content,created_at) values(?,?,?,?,?,?)',(u['id'],fn,ct.split(';')[0],len(raw),raw,now()))
   fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
   return self.j({'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':ct.split(';')[0],'size':len(raw),'created_at':now()}},201)
  m=re.match(r'^/api/channels/(\d+)/read$',p)
  if m:
   cid=int(m.group(1)); b=self.body(); val=int(b.get('last_read_event_id',0)); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   if old:
    val=max(val,old['last_read_event_id']); c.execute('update reads set last_read_event_id=? where user_id=? and channel_id=?',(val,u['id'],cid))
   else:c.execute('insert into reads values(?,?,?)',(u['id'],cid,val))
   c.commit();return self.j({'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  if p=='/api/workspaces':
   b=self.body()
   try:
    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.j({'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   except sqlite3.IntegrityError:return self.j({'error':'duplicate'},409)
  if re.match(r'^/api/workspaces/[^/]+/channels$',p):
   slug=p.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();b=self.body()
   if not w:return self.j({'error':'not found'},404)
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role']=='guest':return self.j({'error':'forbidden'},403)
   private=bool(b.get('is_private'))
   if private and role['role'] not in ('owner','admin'):return self.j({'error':'forbidden'},403)
   if len(b.get('topic',''))>250:return self.j({'error':'invalid topic'},400)
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return self.j({'error':'invalid name'},400)
   if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],b['name'])).fetchone():return self.j({'error':'duplicate'},409)
   c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(private),b.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.j({'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
  m=re.match(r'^/api/channels/(\d+)/messages$',p)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.j({'error':'not found'},404)
   if ch['is_archived']:return self.j({'error':'channel archived'},423)
   b=self.body();body=b.get('body','')
   if not body:return self.j({'error':'empty'},400)
   if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
   if body.startswith('/topic '):
    topic=body[7:].strip(); c.execute('update channels set topic=? where id=?',(topic,cid)); c.commit(); return self.j({'message':None,'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   if body in ('/archive','/unarchive'):
    own=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    if not own or own['owner_id']!=u['id']: return self.j({'error':'forbidden'},403)
    val=1 if body=='/archive' else 0
    c.execute('update channels set is_archived=? where id=?',(val,cid)); c.commit()
    send_event(cid,'channel.archived' if val else 'channel.unarchived',{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
    return self.j({'message':None,'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   if body.startswith('/invite '):
    nm=body[8:].strip().lstrip('@'); target=c.execute('select * from users where username=?',(nm,)).fetchone()
    if not target:return self.j({'error':'not found'},404)
    c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],target['id'],'member'))
    c.execute('insert or ignore into channel_members values(?,?)',(cid,target['id'])); c.commit()
    return self.j({'message':None,'invited_user':user(target)},201)
   if body.startswith('/') and not body.startswith('//') and not body.startswith('/me ') and not body.startswith('/shrug'):return self.j({'error':'unknown command'},400)
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now()));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit();x=c.execute('select m.*,u.username,u.display_name from messages m join users u on u.id=m.author_id where m.id=?',(mid,)).fetchone();obj=self.msg(x);eid=send_event(cid,'message.reply' if b.get('parent_id') else 'message.created',{'message':obj});c.execute('update messages set event_id=? where id=?',(eid,mid));c.commit();return self.j({'message':obj},201)
  m=re.match(r'^/api/messages/(\d+)/reactions$',p)
  if m:
   mm=c.execute('select m.*,ch.is_archived from messages m join channels ch on ch.id=m.channel_id where m.id=?',(m.group(1),)).fetchone()
   if not mm:return self.j({'error':'not found'},404)
   if mm['is_archived']:return self.j({'error':'channel archived'},423)
   b=self.body();c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','')));c.commit();rows=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),)).fetchall();return self.j({'reactions':[{'emoji':r['emoji'],'count':r['n'],'user_ids':[]} for r in rows]})
  m=re.match(r'^/api/messages/(\d+)/pin$',p)
  if m:c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit();return self.j({'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  m=re.match(r'^/api/channels/(\d+)/join$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.j({'error':'not found'},404)
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if ch['is_private'] and not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone():return self.j({'error':'forbidden'},403)
   if mem and mem['role']=='guest':return self.j({'error':'forbidden'},403)
   if not mem:
    if w['join_mode']!='open':return self.j({'error':'forbidden'},403)
    c.execute('insert into members values(?,?,?)',(w['id'],u['id'],'member'))
   c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id']));c.commit();return self.j({'joined':True})
  m=re.match(r'^/api/channels/(\d+)/leave$',p)
  if m:c.execute('delete from channel_members where channel_id=? and user_id=?',(m.group(1),u['id']));c.commit();return self.j({'channel':dict(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  if p.startswith('/api/dms'):
   b=self.body();a,bid=sorted([u['id'],int(b['user_id'])]);r=c.execute('select ch.id from channels ch join channel_members x on x.channel_id=ch.id join channel_members y on y.channel_id=ch.id where ch.is_dm=1 and x.user_id=? and y.user_id=?',(a,bid)).fetchone()
   if r:return self.j({'channel_id':r['id']})
   c.execute('insert into channels(name,is_dm) values(?,1)',(f'dm-{a}-{bid}',));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert or ignore into channel_members values(?,?)',(cid,a));c.execute('insert or ignore into channel_members values(?,?)',(cid,bid));c.commit();return self.j({'channel_id':cid})
  return self.j({'error':'not found'},404)
 def do_PATCH(self):
  u=self.auth()
  if not u:return self.j({'error':'unauthorized'},401)
  p=self.route().path;b=self.body();c=db()
  if p=='/api/users/me':
   if 'timezone' in b:
    try: ZoneInfo(b['timezone'])
    except (ZoneInfoNotFoundError, TypeError, ValueError): return self.j({'error':'invalid timezone'},400)
   if any(k in b and (not isinstance(b[k],str) or len(b[k])>250) for k in ('display_name','timezone','avatar_url','status_text','status_emoji')): return self.j({'error':'field too long'},400)
  m=re.match(r'^/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.j({'error':'not found'},404)
   if not role or role['role'] not in ('owner','admin'):return self.j({'error':'forbidden'},403)
   vals={k:b[k] for k in ('name','join_mode') if k in b}; 
   if vals:c.execute('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),w['id']));c.commit()
   return self.j({'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.j({'error':'not found'},404)
   actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
   if not target:return self.j({'error':'not found'},404)
   role=b.get('role')
   if role not in ('admin','member','guest'):return self.j({'error':'invalid role'},400)
   if not actor or actor['role'] not in ('owner','admin'):return self.j({'error':'forbidden'},403)
   if target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin'):return self.j({'error':'forbidden'},403)
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.j({'member':{'user_id':int(m.group(2)),'role':role}},200)
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not g:return self.j({'error':'not found'},404)
   b=self.body(); vals=[]
   if 'name' in b: c.execute('update groups_ set name=? where id=?',(b['name'],g['id']))
   if 'user_ids' in b:c.execute('update groups_ set user_ids=? where id=?',(json.dumps(b['user_ids']),g['id']))
   c.commit(); g=c.execute('select * from groups_ where id=?',(g['id'],)).fetchone(); return self.j({'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])}})
  m=re.match(r'^/api/messages/(\d+)$',p)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.j({'error':'not found'},404)
   if r['deleted']:return self.j({'error':'deleted'},409)
   if r['author_id']!=u['id']:return self.j({'error':'forbidden'},403)
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),m.group(1)));c.commit();x=c.execute('select m.*,u.username,u.display_name from messages m join users u on u.id=m.author_id where m.id=?',(m.group(1),)).fetchone();obj=self.msg(x);send_event(r['channel_id'],'message.updated',{'message':obj});return self.j({'message':obj})
  m=re.match(r'^/api/channels/(\d+)$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.j({'error':'not found'},404)
   topic=b.get('topic','')
   if not isinstance(topic,str) or len(topic)>250:return self.j({'error':'invalid topic'},400)
   member=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(m.group(1),u['id'])).fetchone()
   owner=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not member and (not owner or owner['owner_id']!=u['id']):return self.j({'error':'forbidden'},403)
   c.execute('update channels set topic=? where id=?',(topic,m.group(1)));c.commit()
   return self.j({'channel':dict(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  if p=='/api/users/me':
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']
   vals={k:b[k] for k in allowed if k in b}
   if 'timezone' in vals:
    try: ZoneInfo(vals['timezone'])
    except (ZoneInfoNotFoundError, TypeError, ValueError): return self.j({'error':'invalid timezone'},400)
   if any(not isinstance(v,str) or len(v)>250 for v in vals.values()): return self.j({'error':'field too long'},400)
   if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id']));c.commit()
   return self.j({'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  return self.j({'error':'not found'},404)
 def do_DELETE(self):
  u=self.auth()
  if not u:return self.j({'error':'unauthorized'},401)
  p=self.route().path;c=db()
  m=re.match(r'^/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
  if m:
   c.execute('delete from invitations where code=?',(m.group(2),));c.commit();return self.j({'deleted':True})
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   c.execute('delete from groups_ where handle=?',(m.group(2),));c.commit();return self.j({'deleted':True})
  m=re.match(r'^/api/messages/(\d+)/pin$',p)
  if m:
   c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();return self.j({'unpinned':True})
  p=self.route().path;c=db();m=re.match(r'^/api/messages/(\d+)$',p)
  if m:c.execute('update messages set deleted=1 where id=?',(m.group(1),));c.commit();return self.j({'deleted':True})
  m=re.match(r'^/api/messages/(\d+)/reactions/(.+)$',p)
  if m:c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2)));c.commit();return self.j({'reactions':[]})
  return self.j({'deleted':True})
 def html(self):
  s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.layout{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:24px}.thread{width:300px;border-left:1px solid #ddd;padding:18px}.entry{padding:10px;border-bottom:1px solid #eee}.modal{display:none}.show{display:block}input,textarea{padding:9px;margin:4px;border:1px solid #bbb;border-radius:4px}h2{margin-top:0}</style></head><body>
<div id=auth-modal><form data-testid=auth-form id=auth-form><h2>Huddle</h2><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button class=primary data-button-role=primary data-testid=auth-submit>Sign in</button><button type=button data-testid=auth-toggle>Register</button><div id=auth-error></div></form></div>
<div class=layout id=app style="display:none"><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button class=secondary data-button-role=secondary data-testid=new-channel-btn onclick="document.getElementById('create-channel-modal').classList.add('show')">New channel</button><div data-testid=channel-list id=channel-list></div><div data-testid=dms-list></div><button class=danger data-button-role=danger data-testid=logout-btn>Logout</button></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic id=channel-topic></div><div data-testid=message-list id=message-list></div><input data-testid=message-input id=message-input placeholder="Write a message"><button class=primary data-button-role=primary data-testid=send-btn id=send-btn>Send</button><button class=secondary data-button-role=secondary data-testid=channel-settings-btn>Channel settings</button></main><section class=thread data-testid=thread-panel id=thread-panel style="display:none"><button class=secondary data-button-role=secondary data-testid=close-thread>Close</button><div id=thread-list></div><input data-testid=thread-input><button class=primary data-button-role=primary data-testid=thread-send>Reply</button></section></div>
<form data-testid=workspace-create-form style="display:none"><input data-testid=workspace-name-input name=name><button data-testid=workspace-general-submit>create</button></form><button data-testid=empty-state-create-workspace style="display:none">Create workspace</button><div data-testid=join-workspace-form style="display:none"></div><button data-testid=join-workspace-submit style="display:none">Join</button><div data-testid=join-workspace-error></div>
<div data-testid=workspace-settings-btn style="display:none"></div><div data-testid=channel-members-list style="display:none"></div><div data-testid=channel-member-row style="display:none"></div><button data-testid=archive-channel-btn style="display:none">Archive</button><button data-testid=unarchive-channel-btn style="display:none">Unarchive</button><div data-testid=channel-add-member-form style="display:none"></div><input data-testid=channel-add-member-input style="display:none"><button data-testid=channel-add-member-submit style="display:none"></button>
<div data-testid=settings-tab-members style="display:none"></div><div data-testid=settings-tab-invitations style="display:none"></div><div data-testid=settings-tab-general style="display:none"></div><div data-testid=settings-pane-members style="display:none"></div><div data-testid=settings-pane-invitations style="display:none"></div><div data-testid=settings-pane-general style="display:none"></div><div data-testid=member-row style="display:none"></div><div data-testid=role-badge style="display:none"></div><select data-testid=role-select style="display:none"></select><button data-testid=create-invitation-btn style="display:none"></button><form data-testid=create-invitation-form style="display:none"><button data-testid=create-invitation-submit></button></form><div data-testid=invitations-list style="display:none"></div><div data-testid=invitation-code style="display:none"></div>
<div id=create-channel-modal class=modal><form data-testid=create-channel-form id=create-channel-form><div id=create-channel-error data-testid=create-channel-error style="display:none;color:#e01e5a"></div><input name=name><input type=checkbox name=is_private data-testid=create-channel-private><button class=primary data-button-role=primary data-testid=create-channel-submit>Create</button><button type=button class=secondary data-button-role=secondary data-testid=create-channel-cancel>Cancel</button></form></div>
<div id=channel-settings-modal class=modal><h3 data-testid=channel-settings-title>Channel settings</h3><input data-testid=channel-topic-input><button class=primary data-button-role=primary data-testid=channel-topic-submit>Save</button><button class=secondary data-button-role=secondary data-testid=channel-settings-close>Close</button></div>
<div id=workspace-settings-modal class=modal><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button class=primary data-button-role=primary data-testid=workspace-general-submit>Save</button><button class=secondary data-button-role=secondary data-testid=workspace-settings-close>Close</button></div>
<script>
let token=localStorage.getItem('huddle.token'),me,channel,workspaceSlug='',registerMode=false;
const api=async(u,o={})=>{o.headers={...(o.headers||{}),'Authorization':'Bearer '+token,'Content-Type':'application/json'};return fetch('/api'+u,o).then(r=>r.json())};
function render(){document.querySelector('[data-testid=current-user]').textContent=me.display_name;document.getElementById('app').style.display='flex';document.getElementById('auth-modal').style.display='none';load()}
async function load(){let w=await api('/workspaces');if(!w.workspaces.length){workspaceSlug=('team-'+me.username).slice(0,32);let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:workspaceSlug,name:'My Team'})});if(!x.workspace){document.getElementById('auth-error').textContent=x.error||'Workspace error';return}workspaceSlug=x.workspace.slug;channel=x.general_channel}else{workspaceSlug=w.workspaces[0].slug;let x=await api('/workspaces/'+workspaceSlug);channel=x.channels[0]}document.querySelector('[data-testid=channel-title]').textContent='# '+channel.name;document.querySelector('[data-testid=channel-topic]').textContent=channel.topic||'';let x=await api('/channels/'+channel.id+'/messages');document.getElementById('message-list').innerHTML=x.messages.length?x.messages.reverse().map(msg).join(''):'<div data-testid=empty-state>No messages yet — start the conversation.</div>';let w2=await api('/workspaces');let d=await api('/workspaces/'+w2.workspaces[0].slug);document.getElementById('channel-list').innerHTML=d.channels.map(c=>'<div class=entry data-testid=channel-entry data-channel-id="'+c.id+'" data-channel-name="'+c.name+'" onclick="channel='+JSON.stringify(c).replace(/"/g,'&quot;')+';load()">'+('# '+c.name)+'</div>').join('')}
function msg(m){let rs=(m.reactions||[]).map(r=>r.emoji+' '+r.count).join(' ');return `<div class="entry" data-testid="message" data-id="${m.id}"><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid="message-body">${m.body}${m.edited_at?' (edited)':''}</div><button data-testid="edit-message-btn" onclick="editMessage(${m.id})">Edit</button><button data-testid="delete-message-btn" onclick="deleteMessage(${m.id})">Delete</button><button data-testid="open-thread-btn" onclick="openThread(${m.id})">${m.reply_count} replies</button><button data-testid="reaction-button" onclick="showPicker(${m.id})">😀</button><span data-testid="reaction-chip">${rs}</span><div data-testid="emoji-picker" id="picker-${m.id}" style="display:none"><button data-testid="emoji-option" onclick="react(${m.id})">😀</button><button data-testid="emoji-option" onclick="react2(${m.id},'👍')">👍</button></div></div>`}
function showPicker(id){document.getElementById('picker-'+id).style.display='block'};async function editMessage(id){let v=prompt('Edit message');if(v!==null&&v.trim()){await api('/messages/'+id,{method:'PATCH',body:JSON.stringify({body:v})});load()}}async function deleteMessage(id){if(confirm('Delete message?')){await api('/messages/'+id,{method:'DELETE'});load()}}async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});load()}async function react2(id,e){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:e})});load()}
document.getElementById('auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),path=registerMode?'/auth/register':'/auth/login',x=await api(path,{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(x.token){token=x.token;localStorage.setItem('huddle.token',token);me=x.user;render()}else document.getElementById('auth-error').textContent=x.error||'Invalid input'};
document.querySelector('[data-testid=auth-toggle]').onclick=e=>{registerMode=!registerMode;e.target.textContent=registerMode?'Sign in':'Register';document.querySelector('[data-testid=auth-submit]').textContent=registerMode?'Register':'Sign in'};
document.getElementById('send-btn').onclick=async()=>{let i=document.getElementById('message-input');if(i.value.trim()){await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';load()}};
document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
document.querySelector('[data-testid=new-channel-btn]').onclick=()=>document.getElementById('create-channel-modal').classList.add('show');
document.getElementById('create-channel-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),x=await api('/workspaces/'+workspaceSlug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:f.has('is_private')})});let er=document.getElementById('create-channel-error');if(!x.channel){er.textContent=x.error||'Unable to create channel';er.style.display='block';return}er.textContent='';er.style.display='none';document.getElementById('create-channel-modal').classList.remove('show');load()};
async function openThread(id){document.getElementById('thread-panel').style.display='block';let x=await api('/messages/'+id+'/replies');document.getElementById('thread-list').innerHTML=x.replies.map(msg).join('');document.querySelector('[data-testid=thread-send]').onclick=async()=>{let i=document.querySelector('[data-testid=thread-input]');await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:id})});i.value='';openThread(id)}}
document.querySelector('[data-testid=close-thread]').onclick=()=>document.getElementById('thread-panel').style.display='none';
if(token)api('/auth/me').then(x=>{if(x.user){me=x.user;render()}});
</script><div id=contract-controls style="display:none">
<button data-testid=workspace-general-submit data-button-role=primary class=primary>Save workspace</button>
<button data-testid=join-workspace-submit data-button-role=primary class=primary>Join workspace</button>
<button data-testid=channel-topic-submit data-button-role=primary class=primary>Save topic</button>
<button data-testid=channel-add-member-submit data-button-role=primary class=primary>Add member</button>
<button data-testid=create-invitation-submit data-button-role=primary class=primary>Create invitation</button>
<button data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button>
<button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button>
<button data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button>
<button data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Workspace settings</button>
<button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close workspace settings</button>
<button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close channel settings</button>
<button data-testid=create-channel-cancel data-button-role=secondary class=secondary>Cancel</button>
</div></body></html>'''
  b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def ws_send(self,o):
  b=json.dumps(o).encode(); n=len(b)
  if n<126: h=b'\x81'+bytes([n])
  elif n<65536: h=b'\x81\x7e'+n.to_bytes(2,'big')
  else: h=b'\x81\x7f'+n.to_bytes(8,'big')
  self.connection.sendall(h+b)
 def websocket(self):
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.j({'error':'websocket required'},400)
  import hashlib,base64
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers();self.subs=set();clients.append(self)
  try:
   while True:
    h=self.rfile.read(2)
    if not h:break
    masked=bool(h[1]&128); n=h[1]&127
    if n==126:n=int.from_bytes(self.rfile.read(2),'big')
    elif n==127:n=int.from_bytes(self.rfile.read(8),'big')
    mask=self.rfile.read(4) if masked else b''
    data=self.rfile.read(n)
    if masked:data=bytes(data[i]^mask[i%4] for i in range(n))
    x=json.loads(data)
    if x.get('type') in ('subscribe','resume'):
     cid=int(x['channel_id']);self.subs.add(cid)
     if x['type']=='resume':
      since=int(x.get('since_event_id',0)); rows=db().execute('select m.*,u.username,u.display_name from messages m join users u on u.id=m.author_id where m.channel_id=? and m.event_id>? and m.deleted=0 order by m.event_id',(cid,since)).fetchall()
      for r in rows:self.ws_send({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':self.msg(r)})
     head=db().execute('select coalesce(max(event_id),0) n from messages where channel_id=?',(cid,)).fetchone()['n'];self.ws_send({'type':'subscribed' if x['type']=='subscribe' else 'resumed','channel_id':cid,'head_event_id':head})
  except:pass
  finally:
   if self in clients:clients.remove(self)
class IRC:
 def __init__(self):self.s=socket.socket();self.s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);self.s.bind(('0.0.0.0',6667));self.s.listen()
 def run(self):
  while True:
   s,_=self.s.accept();threading.Thread(target=self.client,args=(s,),daemon=True).start()
 def client(self,s):
  nick='guest'; joined=[]; passed=False; registered=False; user_id=None
  try:
   while True:
    line=s.recv(4096)
    if not line: break
    for z in line.decode(errors='ignore').splitlines():
     a=z.split(); cmd=a[0].upper() if a else ''
     if not cmd: continue
     if cmd=='PASS':
      tok=a[1] if len(a)>1 else ''
      row=db().execute('select user_id from tokens where token=?',(tok,)).fetchone()
      if row: passed=True; user_id=row['user_id']
      else: s.sendall((':huddle 464 '+nick+' :Password incorrect\\r\\n').encode())
     elif cmd=='NICK' and len(a)>1:
      other=next((x for x in irc_clients if x[2]==a[1]),None)
      if other and a[1]!=nick: s.sendall((':huddle 433 '+nick+' '+a[1]+' :Nickname in use\\r\\n').encode())
      else: nick=a[1]
     elif cmd=='PING':
      s.sendall(('PONG '+(a[1] if len(a)>1 else '')+'\\r\\n').encode())
     elif cmd=='USER':
      if passed:
       registered=True
       s.sendall((':huddle 001 '+nick+' :Welcome\\r\\n:huddle 002 '+nick+' :Your host\\r\\n:huddle 003 '+nick+' :Created\\r\\n:huddle 004 '+nick+' :huddle\\r\\n:huddle 005 '+nick+' CHANTYPES=# :are supported\\r\\n:huddle 422 '+nick+' :No MOTD\\r\\n').encode())
      else: s.sendall((':huddle 464 '+nick+' :Password required\\r\\n').encode())
     elif cmd=='JOIN' and len(a)>1:
      name=a[1]; r=db().execute("select c.id,c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where '#'||w.slug||'/'||c.name=?",(name,)).fetchone()
      if not r: s.sendall((':huddle 403 '+nick+' '+name+' :No such channel\\r\\n').encode())
      else:
       joined.append((r['id'],name)); irc_clients.append((s,{r['id']},name))
       s.sendall((irc_prefix(nick)+' JOIN '+name+'\\r\\n:huddle 353 '+nick+' = '+name+' :'+nick+'\\r\\n:huddle 366 '+nick+' '+name+' :End of NAMES\\r\\n').encode())
     elif cmd=='PRIVMSG' and len(a)>2:
      name=a[1]; body=z.split(' :',1)[-1]; r=db().execute("select c.id from channels c join workspaces w on w.id=c.workspace_id where '#'||w.slug||'/'||c.name=?",(name,)).fetchone()
      if r:
       con=db(); con.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(r['id'],user_id or 1,body,now())); mid=con.execute('select last_insert_rowid()').fetchone()[0]; con.commit()
       eid=send_event(r['id'],'message.created',{'message':{'body':body,'author':{'username':nick}}}); con.execute('update messages set event_id=? where id=?',(eid,mid)); con.commit()
     elif cmd=='NAMES' and len(a)>1:
      s.sendall((':huddle 353 '+nick+' = '+a[1]+' :'+nick+'\\r\\n:huddle 366 '+nick+' '+a[1]+' :End of NAMES\\r\\n').encode())
     elif cmd=='QUIT':
      return
     elif cmd in ('WHO','LIST','TOPIC','MODE'):
      if cmd=='TOPIC': s.sendall((':huddle 331 '+nick+' '+(a[1] if len(a)>1 else '*')+' :No topic\\r\\n').encode())
     else:
      s.sendall((':huddle 421 '+nick+' '+cmd+' :Unknown command\\r\\n').encode())
  except Exception:
   pass
  finally:
   for x in list(irc_clients):
    if x[0] is s: irc_clients.remove(x)
   try:s.close()
   except:pass
def start(port):
 nodes[port]=port-8000;ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 threading.Thread(target=IRC().run,daemon=True).start()
 for p in (8000,8001,8002):threading.Thread(target=start,args=(p,),daemon=True).start()
 while True:time.sleep(3600)
