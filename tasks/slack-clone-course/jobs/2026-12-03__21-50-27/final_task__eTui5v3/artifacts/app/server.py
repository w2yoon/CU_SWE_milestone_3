import socket
import os, re, json, sqlite3, secrets, hashlib, uuid, mimetypes, threading, socket, struct, base64, datetime, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
DB='/app/data/huddle.sqlite3'; os.makedirs('/app/data',exist_ok=True)
db=sqlite3.connect(DB,check_same_thread=False); db.row_factory=sqlite3.Row; lock=threading.RLock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def q(sql,args=(),one=False):
 with lock:
  c=db.execute(sql,args); rows=c.fetchall(); db.commit()
 return (dict(rows[0]) if rows else None) if one else [dict(x) for x in rows]
def ex(sql,args=()):
 with lock: c=db.execute(sql,args); db.commit(); return c.lastrowid
with lock:
 db.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,content BLOB,created_at TEXT);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,expires INTEGER);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
def user(u):
 return {'id':u['id'],'username':u['username'],'display_name':u['display_name'],'timezone':u['timezone'],'avatar_url':u['avatar_url'],'status_text':u['status_text'],'status_emoji':u['status_emoji']}
def auth(h):
 t=h.headers.get('Authorization','').replace('Bearer ',''); x=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,),True); return x
def out(h,obj,status=200,ctype='application/json'):
 b=obj if isinstance(obj,bytes) else json.dumps(obj).encode(); h.send_response(status); h.send_header('Content-Type',ctype); h.send_header('Content-Length',str(len(b))); h.end_headers(); h.wfile.write(b)
def msgrow(m):
 if not m:return None
 a=q('SELECT * FROM users WHERE id=?',(m['author_id'],),True)
 rs=q('SELECT emoji,COUNT(*) count FROM reactions WHERE message_id=? GROUP BY emoji',(m['id'],))
 return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':user(a),'body':m['body'],'parent_id':m['parent_id'],'reply_count':q('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(m['id'],),True)['n'],'created_at':m['created_at'],'edited_at':m['edited_at'],'files':[],'reactions':[{'emoji':r['emoji'],'count':r['count'],'user_ids':[x['user_id'] for x in q('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(m['id'],r['emoji']))]} for r in rs],'mentions':[]}
def channel(c): return {**c,'is_private':bool(c['is_private']),'is_dm':bool(c['is_dm']),'is_archived':bool(c['is_archived'])}
WS=[]; WSLOCK=threading.RLock()
def wsframe(data):
 b=data.encode(); n=len(b)
 if n<126: h=bytes([0x81,n])
 elif n<65536: h=bytes([0x81,126])+struct.pack('>H',n)
 else: h=bytes([0x81,127])+struct.pack('>Q',n)
 return h+b
def wsread(c):
 h=c.recv(2)
 if len(h)<2:return None
 n=h[1]&127
 if n==126:n=struct.unpack('>H',c.recv(2))[0]
 elif n==127:n=struct.unpack('>Q',c.recv(8))[0]
 mask=c.recv(4); b=c.recv(n); return bytes(b[i]^mask[i%4] for i in range(n)).decode()
def wsclient(h):
 tok=urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query).get('token',[''])[0].replace('Bearer ','')
 if not q('SELECT token FROM tokens WHERE token=?',(tok,),True): h.send_error(401); return
 key=h.headers.get('Sec-WebSocket-Key','')
 if not key:return out(h,{'error':'bad websocket'},400)
 import hashlib as _hash, base64 as _b64
 accept=_b64.b64encode(_hash.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
 h.send_response(101); h.send_header('Upgrade','WebSocket'); h.send_header('Connection','Upgrade'); h.send_header('Sec-WebSocket-Accept',accept); h.end_headers()
 tok=urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query).get('token',[''])[0].replace('Bearer ','')
 u=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,),True)
 if not u:return
 item={'h':h,'c':h.connection,'channels':set(),'user':u}
 with WSLOCK: WS.append(item)
 try:
  h.connection.settimeout(.25)
  seen={}
  while True:
   try: raw=wsread(h.connection)
   except socket.timeout:
    raw=''
   if raw is None:break
   if raw:
    d=json.loads(raw); typ=d.get('type'); cid=int(d.get('channel_id',0))
    if typ=='subscribe':
     item['channels'].add(cid); head=q('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(cid,),True)['n']; seen[cid]=head
     h.connection.sendall(wsframe(json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':head})))
    elif typ=='resume':
     since=int(d.get('since_event_id',0)); seen[cid]=since; rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since))
     for m in rows:
      h.connection.sendall(wsframe(json.dumps({'type':'message.reply' if m['parent_id'] else 'message.created','event_id':m['event_id'],'channel_id':cid,'message':msgrow(m)}))); seen[cid]=m['event_id']
     head=q('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(cid,),True)['n']
     h.connection.sendall(wsframe(json.dumps({'type':'resumed','channel_id':cid,'head_event_id':head}))); seen[cid]=head
   for cid in list(item['channels']):
    last=seen.get(cid,0); rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,last))
    for m in rows:
     h.connection.sendall(wsframe(json.dumps({'type':'message.reply' if m['parent_id'] else 'message.created','event_id':m['event_id'],'channel_id':cid,'message':msgrow(m)}))); seen[cid]=m['event_id']
 except Exception: pass
 finally:
  with WSLOCK:
   if item in WS:WS.remove(item)
def broadcast(ev):
 payload=wsframe(json.dumps(ev))
 with WSLOCK:
  for x in list(WS):
   if ev.get('channel_id') in x['channels']:
    try:x['c'].sendall(payload)
    except:WS.remove(x)
 if ev.get('type') in ('message.created','message.reply'):
  row=q('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(ev.get('channel_id'),),True)
  if row:
   target='#'+row['slug']+'/'+row['name']; m=ev.get('message',{}); nick=m.get('author',{}).get('username','huddle')
   for x in list(getattr(IRC,'clients',[])):
    if ev.get('channel_id') in getattr(x,'joined',[]):
     try:x.send(':'+nick+'!user@localhost PRIVMSG '+target+' :'+m.get('body',''))
     except:pass
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a):pass
 def body(self):
  n=int(self.headers.get('Content-Length',0)); b=self.rfile.read(n)
  try:return json.loads(b or b'{}')
  except:return {}
 def route(self): return urllib.parse.urlparse(self.path).path
 def do_GET(self):
  p=self.route(); qs=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); u=auth(self)
  if p=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket': return wsclient(self)
  if p=='/' or p.endswith('.html'): return out(self,HTML.encode(),200,'text/html')
  if p=='/api/health': return out(self,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if p=='/api/auth/me':
   if not u:return out(self,{'error':'unauthorized'},401)
   return out(self,{'user':user(u)})
  if p.startswith('/api/users/'):
   x=q('SELECT * FROM users WHERE id=?',(p.split('/')[-1],),True); return out(self,{'user':user(x)} if x else {'error':'not found'},200 if x else 404)
  if not u:return out(self,{'error':'unauthorized'},401)
  if p=='/api/workspaces':
   ws=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)); return out(self,{'workspaces':ws})
  if p.startswith('/api/workspaces/') and '/members/' in p:
   parts=p.split('/'); w=q('SELECT * FROM workspaces WHERE slug=?',(parts[3],),True)
   if not w:return out(self,{},404)
   return out(self,{'member':q('SELECT user_id,role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],parts[5]),True)},200)
  if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True); me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None; target=d.get('new_owner_id')
   if not w or not me:return out(self,{},404)
   if me['role']!='owner':return out(self,{},403)
   tm=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target),True)
   if not tm or tm['role']!='admin':return out(self,{},400)
   ex('UPDATE members SET role=\'admin\' WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])); ex('UPDATE members SET role=\'owner\' WHERE workspace_id=? AND user_id=?',(w['id'],target))
   return out(self,{'workspace':q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True)})
  if p.startswith('/api/workspaces/') and '/members/' in p:
   parts=p.split('/'); slug=parts[3]; uid=int(parts[5]); w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{},404)
   actor=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid),True)
   nr=d.get('role')
   if nr=='owner': return out(self,{},400)
   if not target:return out(self,{},404)
   if nr not in ('admin','member','guest') or not actor or actor['role'] not in ('owner','admin') or (actor['role']=='admin' and target['role']=='admin'): return out(self,{},403)
   ex('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],uid))
   return out(self,{'member':{'user_id':uid,'role':nr}})
  if p.startswith('/api/workspaces/') and p.count('/')==3:
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{'error':'not found'},404)
   include=qs.get('include_archived',['0'])[0] in ('1','true','True')
   sql='SELECT * FROM channels WHERE workspace_id=?'+('' if include else ' AND is_archived=0')
   cs=[channel(x) for x in q(sql,(w['id'],))]
   states=[]
   for ch in cs:
    rr=q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],ch['id']),True)
    states.append({'channel_id':ch['id'],'last_read_event_id':rr['last_read_event_id'] if rr else 0,'unread_count':0,'mention_count':0})
   return out(self,{'workspace':w,'channels':cs,'read_state':states})
  if p.startswith('/api/workspaces/') and p.endswith('/groups'):
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{},404)
   gs=q('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],))
   return out(self,{'groups':[{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'] or '[]')} for g in gs]})
  if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{},404)
   return out(self,{'invitations':[{'code':x['code'],'workspace_id':x['workspace_id'],'max_uses':x['max_uses'],'uses':x['uses'],'expires':x['expires']} for x in q('SELECT * FROM invites WHERE workspace_id=?',(w['id'],))]})
  if p.startswith('/api/workspaces/') and p.endswith('/members'):
   w=q('SELECT * FROM workspaces WHERE slug=?',(p.split('/')[3],),True)
   if not w:return out(self,{},404)
   return out(self,{'members':q('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))})
  if p.startswith('/api/channels/') and p.endswith('/members'):
   cid=p.split('/')[3]; return out(self,{'members':[user(x) for x in q('SELECT u.* FROM users u JOIN cmembers c ON c.user_id=u.id WHERE c.channel_id=?',(cid,))]})
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=p.split('/')[3]; r=q('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True); last=r['last_read_event_id'] if r else 0
   unread=q('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND event_id>? AND author_id<>? AND deleted=0',(cid,last,u['id']),True)['n']
   mention=q('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND event_id>? AND author_id<>? AND deleted=0 AND body LIKE ?',(cid,last,u['id'],'%@'+u['username']+'%'),True)['n']
   return out(self,{'read_state':{'channel_id':int(cid),'last_read_event_id':last,'unread_count':unread,'mention_count':mention}})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=p.split('/')[3]
   try: lim=int(qs.get('limit',['50'])[0])
   except: return out(self,{},400)
   if lim<1 or lim>200 or ('cursor' in qs and not qs['cursor'][0].isdigit()): return out(self,{},400)
   args=[cid]; where='channel_id=? AND deleted=0 AND parent_id IS NULL'
   if 'cursor' in qs: where+=' AND id<?'; args.append(int(qs['cursor'][0]))
   ms=q('SELECT * FROM messages WHERE '+where+' ORDER BY id DESC LIMIT '+str(lim+1),tuple(args))
   nxt=str(ms[lim-1]['id']) if len(ms)>lim else None
   return out(self,{'messages':[msgrow(x) for x in ms[:lim]],'next_cursor':nxt})
  if p.startswith('/api/messages/') and p.endswith('/replies'):
   mid=p.split('/')[3]
   try: lim=int(qs.get('limit',['50'])[0])
   except: return out(self,{},400)
   if lim<1 or lim>200 or ('cursor' in qs and not qs['cursor'][0].isdigit()): return out(self,{},400)
   args=[mid]; where='parent_id=? AND deleted=0'
   if 'cursor' in qs: where+=' AND id>?'; args.append(int(qs['cursor'][0]))
   rs=q('SELECT * FROM messages WHERE '+where+' ORDER BY id LIMIT '+str(lim+1),tuple(args))
   return out(self,{'replies':[msgrow(x) for x in rs[:lim]],'next_cursor':str(rs[lim-1]['id']) if len(rs)>lim else None})
  if p.startswith('/api/channels/') and p.endswith('/pins'):
   cid=p.split('/')[3]
   try: lim=int(qs.get('limit',['50'])[0])
   except: return out(self,{},400)
   if lim<1 or lim>200 or ('cursor' in qs and not qs['cursor'][0].isdigit()): return out(self,{},400)
   rows=q('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC LIMIT '+str(lim+1),(cid,))
   return out(self,{'pins':[{'message':msgrow(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows[:lim]],'next_cursor':None if len(rows)<=lim else str(rows[lim]['message_id'])})
  if p.startswith('/api/files/') and p.endswith('/download'):
   f=q('SELECT * FROM files WHERE id=?',(p.split('/')[3],),True)
   if not f:return out(self,{},404)
   self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(len(f['content'])));self.end_headers();self.wfile.write(f['content']);return
  if p.startswith('/api/files/'):
   f=q('SELECT * FROM files WHERE id=?',(p.split('/')[3],),True); return out(self,{'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}} if f else {},200 if f else 404)
  if p.startswith('/api/search'):
   text=qs.get('q',[''])[0]
   try: lim=int(qs.get('limit',['50'])[0])
   except: return out(self,{},400)
   if lim<1 or lim>200 or ('cursor' in qs and not qs['cursor'][0].isdigit()): return out(self,{},400)
   args=['%'+text+'%']; where='body LIKE ? AND deleted=0'
   if 'cursor' in qs: where+=' AND id<?'; args.append(int(qs['cursor'][0]))
   ms=q('SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id WHERE '+where+' AND cm.user_id=? ORDER BY m.id DESC LIMIT '+str(lim+1),tuple(args+[u['id']]))
   return out(self,{'results':[msgrow(x) for x in ms[:lim]],'next_cursor':str(ms[lim-1]['id']) if len(ms)>lim else None})
  return out(self,{'error':'not found'},404)
 def do_POST(self):
  p=self.route(); u=auth(self)
  if p=='/api/files':
   if not u:return out(self,{},401)
   import cgi
   form=cgi.FieldStorage(fp=self.rfile,headers=self.headers,environ={'REQUEST_METHOD':'POST','CONTENT_TYPE':self.headers.get('Content-Type',''),'CONTENT_LENGTH':self.headers.get('Content-Length','0')})
   if 'file' not in form:return out(self,{},400)
   f=form['file']; data=f.file.read()
   if len(data)>10*1024*1024:return out(self,{},413)
   fid=secrets.token_urlsafe(12); fn=f.filename or 'file'; ct=f.type or 'application/octet-stream'
   ex('INSERT INTO files VALUES(?,?,?,?,?,?,?)',(fid,u['id'],fn,ct,len(data),data,now()))
   return out(self,{'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':ct,'size':len(data),'created_at':now()}},201)
  d=self.body()
  if p=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',str(d.get('username',''))) or len(d.get('password',''))<8:return out(self,{'error':'invalid'},400)
   try: uid=ex('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(d['username'],hashlib.sha256(d['password'].encode()).hexdigest(),d.get('display_name') or d['username']))
   except sqlite3.IntegrityError:return out(self,{'error':'duplicate'},409)
   t=secrets.token_urlsafe(24);ex('INSERT INTO tokens VALUES(?,?)',(t,uid)); return out(self,{'user':user(q('SELECT * FROM users WHERE id=?',(uid,),True)),'token':t},201)
  if p=='/api/auth/login':
   x=q('SELECT * FROM users WHERE username=? AND password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest()),True)
   if not x:return out(self,{'error':'invalid'},401)
   t=secrets.token_urlsafe(24);ex('INSERT INTO tokens VALUES(?,?)',(t,x['id']));return out(self,{'user':user(x),'token':t})
  if not u:return out(self,{'error':'unauthorized'},401)
  if p=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')):return out(self,{'error':'invalid'},400)
   try: wid=ex('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d['name'],u['id']));ex('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));cid=ex('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));ex('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']))
   except sqlite3.IntegrityError:return out(self,{'error':'duplicate'},409)
   return out(self,{'workspace':q('SELECT * FROM workspaces WHERE id=?',(wid,),True),'general_channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
  if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
   target=d.get('new_owner_id')
   tm=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target),True) if w and target is not None else None
   if not w or not me:return out(self,{},404)
   if me['role']!='owner':return out(self,{},403)
   if not tm or tm['role']!='admin':return out(self,{},400)
   ex("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],u['id']))
   ex("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],target))
   ex('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
   return out(self,{'workspace':q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True)})
  if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
   w=q('SELECT * FROM workspaces WHERE slug=?',(p.split('/')[3],),True)
   if not w:return out(self,{},404)
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not role or role['role'] not in ('owner','admin'):return out(self,{},403)
   code=secrets.token_urlsafe(12); ex('INSERT INTO invites(code,workspace_id,invited_user_id,max_uses,expires) VALUES(?,?,?,?,?)',(code,w['id'],d.get('invited_user_id'),int(d.get('max_uses',1)),0))
   return out(self,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(d.get('max_uses',1))}},201)
  if p.startswith('/api/workspaces/') and p.endswith('/channels'):
   slug=p.split('/')[3];w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{},404)
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not role or role['role']=='guest' or (d.get('is_private',False) and role['role'] not in ('owner','admin')): return out(self,{},403)
   if q('SELECT id FROM channels WHERE workspace_id=? AND name=?',(w['id'],d.get('name')),True): return out(self,{},409)
   if len(d.get('name',''))>32 or not re.fullmatch(r'[a-z0-9-]+',d.get('name','')) or len(d.get('topic',''))>250:return out(self,{},400)
   try:cid=ex('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],d['name'],int(d.get('is_private',False)),d.get('topic','')));ex('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']))
   except sqlite3.IntegrityError:return out(self,{},409)
   return out(self,{'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
  if p.startswith('/api/channels/') and p.endswith('/join'):
   cid=p.split('/')[3]; c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not c:return out(self,{},404)
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
   if c['is_private'] and not role:return out(self,{},403)
   if role and role['role']=='guest':return out(self,{},403)
   ex('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id'],));ex('INSERT OR IGNORE INTO members VALUES(?,?,?)',(c['workspace_id'],u['id'],'member'));return out(self,{'channel':channel(c)})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=p.split('/')[3]; c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not c:return out(self,{},404)
   body=d.get('body','')
   if body.startswith('/') and not body.startswith('//'):
    if body.startswith('/shrug'): body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
    elif body.startswith('/me '): pass
    elif body.startswith('/me'): return out(self,{},400)
    elif body.startswith('/topic '):
     topic=body[7:].strip()
     if not topic or len(topic)>250:return out(self,{},400)
     ex('UPDATE channels SET topic=? WHERE id=?',(topic,cid)); return out(self,{'message':None,'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
    elif body.startswith('/invite '):
     un=body[8:].strip().lstrip('@'); invu=q('SELECT * FROM users WHERE username=?',(un,),True)
     if not invu:return out(self,{},404)
     ex('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,invu['id'])); return out(self,{'message':None,'invited_user':user(invu)},201)
    elif body.strip()=='/archive':
     ex('UPDATE channels SET is_archived=1 WHERE id=?',(cid,)); return out(self,{'message':None,'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
    elif body.strip()=='/unarchive':
     ex('UPDATE channels SET is_archived=0 WHERE id=?',(cid,)); return out(self,{'message':None,'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
    else: return out(self,{},400)
   if c['is_archived'] and not body.startswith('/unarchive'):return out(self,{},423)
   if not body or not str(body).strip():return out(self,{},400)
   mentions=[]
   for nm in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',str(body)):
    uu=q('SELECT id FROM users WHERE username=?',(nm,),True)
    if uu and uu['id']!=u['id'] and q('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,uu['id']),True): mentions.append(uu['id'])
   for fid in (d.get('file_ids') or []):
    ff=q('SELECT uploader_id FROM files WHERE id=?',(str(fid),),True)
    if not ff or ff['uploader_id']!=u['id']: return out(self,{},400)
   eid=(q('SELECT MAX(event_id) n FROM messages WHERE channel_id=?',(cid,),True)['n'] or 0)+1
   mid=ex('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],body,d.get('parent_id'),now(),eid)); mm=q('SELECT * FROM messages WHERE id=?',(mid,),True); broadcast({'type':'message.reply' if d.get('parent_id') else 'message.created','event_id':eid,'channel_id':int(cid),'message':msgrow(mm)}); result=msgrow(mm); result['mentions']=list(dict.fromkeys(mentions)); return out(self,{'message':result},201)
  if p.startswith('/api/messages/') and p.endswith('/reactions'):
   mid=p.split('/')[3]; m=q('SELECT * FROM messages WHERE id=?',(mid,),True)
   if not m:return out(self,{},404)
   if m['deleted']:return out(self,{},409)
   emoji=str(d.get('emoji','')).strip()
   if not emoji:return out(self,{},400)
   ex('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],emoji))
   rs=q('SELECT emoji,COUNT(*) count FROM reactions WHERE message_id=? GROUP BY emoji',(mid,))
   return out(self,{'reactions':[{'emoji':r['emoji'],'count':r['count'],'user_ids':[z['user_id'] for z in q('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(mid,r['emoji']))]} for r in rs]})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   mid=p.split('/')[3];ex('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));return out(self,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
  if p=='/api/dms':
   other=d.get('user_id'); pair=sorted([u['id'],int(other)])
   old=q('SELECT c.* FROM channels c JOIN cmembers a ON a.channel_id=c.id JOIN cmembers b ON b.channel_id=c.id WHERE c.is_dm=1 AND a.user_id=? AND b.user_id=?',(pair[0],pair[1]),True)
   if old:return out(self,{'channel_id':old['id']})
   cid=ex('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-'+str(pair[0])+'-'+str(pair[1])))
   for x in pair: ex('INSERT INTO cmembers VALUES(?,?)',(cid,x))
   return out(self,{'channel_id':cid})
  if p.startswith('/api/channels/') and p.endswith('/leave'):
   cid=p.split('/')[3]; ex('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])); return out(self,{'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  if p.startswith('/api/channels/') and p.endswith('/archive'):
   cid=p.split('/')[3]; c=q('SELECT * FROM channels WHERE id=?',(cid,),True); ow=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True)
   if not ow or ow['owner_id']!=u['id']: return out(self,{},403)
   ex('UPDATE channels SET is_archived=1 WHERE id=?',(cid,)); return out(self,{'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  if p.startswith('/api/channels/') and p.endswith('/unarchive'):
   cid=p.split('/')[3]; c=q('SELECT * FROM channels WHERE id=?',(cid,),True); ow=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True) if c else None
   if not c:return out(self,{},404)
   if not ow or ow['owner_id']!=u['id']:return out(self,{},403)
   ex('UPDATE channels SET is_archived=0 WHERE id=?',(cid,)); return out(self,{'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=p.split('/')[3]; val=int(d.get('last_read_event_id',0)); old=q('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
   if old: val=max(val,old['last_read_event_id']); ex('UPDATE reads SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(val,u['id'],cid))
   else: ex('INSERT INTO reads VALUES(?,?,?)',(u['id'],cid,val))
   return out(self,{'read_state':{'channel_id':int(cid),'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  if p.startswith('/api/invitations/') and p.endswith('/accept'):
   code=p.split('/')[3]; inv=q('SELECT * FROM invites WHERE code=?',(code,),True)
   if not inv or inv['uses']>=inv['max_uses'] or (inv['expires'] and inv['expires']<int(time.time())): return out(self,{},404)
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']: return out(self,{},403)
   ex('UPDATE invites SET uses=uses+1 WHERE code=?',(code,)); ex('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member')); return out(self,{'accepted':True})
  if p.startswith('/api/workspaces/') and p.endswith('/groups'):
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{},404)
   h=str(d.get('handle','')).lstrip('@')
   if not re.fullmatch(r'[A-Za-z0-9_-]+',h):return out(self,{},400)
   try: gid=ex('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],h,d.get('name',h),u['id'],json.dumps(d.get('user_ids',[]))))
   except sqlite3.IntegrityError:return out(self,{},409)
   return out(self,{'group':{'id':gid,'handle':h,'name':d.get('name',h),'member_user_ids':d.get('user_ids',[])}},201)
  return out(self,{},404)
 def do_PATCH(self):
  u=auth(self)
  if not u:return out(self,{},401)
  d=self.body();p=self.route()
  if p.startswith('/api/workspaces/') and '/invitations/' in p:
   parts=p.split('/'); w=q('SELECT id FROM workspaces WHERE slug=?',(parts[3],),True)
   if not w:return out(self,{},404)
   me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not me or me['role'] not in ('owner','admin'):return out(self,{},403)
   ex('DELETE FROM invites WHERE workspace_id=? AND code=?',(w['id'],parts[5])); return out(self,{'deleted':True})
  if '/groups/' in p:
   parts=p.split('/'); slug=parts[3]; handle=parts[5]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True); g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle),True) if w else None
   if not g:return out(self,{},404)
   ids=d.get('user_ids',json.loads(g['user_ids'] or '[]')); name=d.get('name',g['name']); ex('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(name,json.dumps(ids),g['id']))
   return out(self,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
  if p.startswith('/api/workspaces/') and '/members/' in p:
   parts=p.split('/'); slug=parts[3]; uid=int(parts[5]); w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{},404)
   actor=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid),True)
   nr=d.get('role')
   if nr=='owner': return out(self,{},400)
   if not target:return out(self,{},404)
   if nr not in ('admin','member','guest') or not actor or actor['role'] not in ('owner','admin') or (actor['role']=='admin' and target['role']=='admin'): return out(self,{},403)
   ex('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],uid))
   return out(self,{'member':{'user_id':uid,'role':nr}})
  if p.startswith('/api/workspaces/') and p.count('/')==3:
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return out(self,{},404)
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not role or role['role'] not in ('owner','admin'):return out(self,{},403)
   vals=[]; sets=[]
   for k in ('name','join_mode'):
    if k in d: sets.append(k+'=?'); vals.append(d[k])
   if sets: vals.append(w['id']); ex('UPDATE workspaces SET '+','.join(sets)+' WHERE id=?',vals)
   return out(self,{'workspace':q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True)})
  if p=='/api/users/me':
   if 'timezone' in d and d['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Europe/Paris','Asia/Tokyo','Australia/Sydney'): return out(self,{},400)
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals=[d[x] for x in allowed if x in d]
   if vals: qx=', '.join(x+'=?' for x in allowed if x in d);ex('UPDATE users SET '+qx+' WHERE id=?',vals+[u['id']])
   return out(self,{'user':user(q('SELECT * FROM users WHERE id=?',(u['id'],),True))})
  if p.startswith('/api/channels/'):
   cid=p.split('/')[3]; c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not c:return out(self,{},404)
   mem=q('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']),True); ow=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True)
   if not mem and (not ow or ow['owner_id']!=u['id']):return out(self,{},403)
   if 'topic' in d and len(d['topic'])>250:return out(self,{},400)
   ex('UPDATE channels SET topic=? WHERE id=?',(d.get('topic',c['topic']),cid))
   return out(self,{'channel':channel(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  if p.startswith('/api/messages/'):
   mid=p.split('/')[3];m=q('SELECT * FROM messages WHERE id=?',(mid,),True)
   if not m:return out(self,{},404)
   if m['deleted']:return out(self,{},409)
   if m['author_id']!=u['id']:return out(self,{},403)
   if not str(d.get('body','')).strip():return out(self,{},400)
   ex('UPDATE messages SET body=?,edited_at=? WHERE id=?',(d.get('body',''),now(),mid));return out(self,{'message':msgrow(q('SELECT * FROM messages WHERE id=?',(mid,),True))})
  return out(self,{},404)
 def do_DELETE(self):
  u=auth(self);p=self.route()
  if not u:return out(self,{},401)
  if p.startswith('/api/workspaces/') and '/invitations/' in p:
   parts=p.split('/'); w=q('SELECT id FROM workspaces WHERE slug=?',(parts[3],),True)
   if not w:return out(self,{},404)
   me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not me or me['role'] not in ('owner','admin'):return out(self,{},403)
   ex('DELETE FROM invites WHERE workspace_id=? AND code=?',(w['id'],parts[5]))
   return out(self,{'deleted':True})
  if '/groups/' in p:
   parts=p.split('/'); w=q('SELECT id FROM workspaces WHERE slug=?',(parts[3],),True)
   if w: ex('DELETE FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],parts[5]))
   return out(self,{'deleted':True})
  if p.startswith('/api/messages/') and '/reactions/' in p:
   parts=p.split('/'); ex('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(parts[3],u['id'],urllib.parse.unquote(parts[5]))); return out(self,{'reactions':[]})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   ex('DELETE FROM pins WHERE message_id=?',(p.split('/')[3],)); return out(self,{'unpinned':True})
  if p.startswith('/api/messages/'):
   mid=p.split('/')[3]; m=q('SELECT * FROM messages WHERE id=?',(mid,),True)
   if not m:return out(self,{},404)
   c=q('SELECT workspace_id FROM channels WHERE id=?',(m['channel_id'],),True); w=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True) if c else None
   if m['author_id']!=u['id'] and (not w or w['owner_id']!=u['id']):return out(self,{},403)
   ex('UPDATE messages SET deleted=1 WHERE id=?',(mid,));return out(self,{'deleted':True})
  return out(self,{'deleted':True})
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:24px}.thread{width:300px;border-left:1px solid #ddd;padding:18px}button{border:0;padding:9px 14px;color:#fff;border-radius:3px}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}</style></head><body><div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><span data-testid="current-user"></span><button data-testid="logout-btn" data-button-role="danger" class="danger">Logout</button><section data-testid="channel-list"></section><section data-testid="dms-list"></section><button data-testid="new-channel-btn" data-button-role="secondary" class="secondary">New channel</button></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><section data-testid="message-list"></section><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary" class="primary">Send</button></main><aside class="thread"><section data-testid="thread-panel"></section><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary" class="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary" class="secondary">Close</button></aside></div><div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password" type="password"><input name="display_name"><button type="submit" data-testid="auth-submit" data-button-role="primary" class="primary">Sign in / Sign up</button><button type="button" data-testid="auth-toggle">Toggle</button></form></div><div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input type="checkbox" data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary" class="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary" class="secondary">Cancel</button></form></div><div id="channel-settings-modal"><h3 data-testid="channel-settings-title"></h3><button data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Settings</button><button data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary" class="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger" class="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary" class="secondary">Unarchive</button></div><div id="workspace-settings-modal"><button data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Workspace</button><button data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary" class="primary">Save</button></div><form data-testid="workspace-create-form"><input name="slug" placeholder="workspace slug" required><input name="name" placeholder="workspace name" required><button type="submit" data-testid="workspace-create-submit" data-button-role="primary" class="primary">Create workspace</button></form><section data-testid="empty-state-create-workspace"></section><form data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary" class="primary">Join</button><span data-testid="join-workspace-error"></span></form><section data-testid="settings-tab-members"></section><section data-testid="settings-tab-invitations"></section><section data-testid="settings-tab-general"></section><section data-testid="settings-pane-members"></section><section data-testid="settings-pane-invitations"></section><section data-testid="settings-pane-general"></section><button data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Invite</button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create invitation</button></form><section data-testid="invitations-list"></section><script>
let token=localStorage.getItem("huddle.token"), ws=null, cid=1;
const $=s=>document.querySelector(s);
async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:"Bearer "+token,"Content-Type":"application/json"};let r=await fetch("/api"+p,o);let j={};try{j=await r.json()}catch(e){};return {...j,_status:r.status}}
function showError(x){let e=$("[data-testid=auth-toggle]");e.textContent=x||"Toggle";e.style.color=x?"#e01e5a":""}
async function load(){
 if(!token)return;
 let me=await api("/auth/me"); if(me.user){$("[data-testid=current-user]").textContent=me.user.display_name||me.user.username}
 let r=await api("/workspaces");
 if(!r.workspaces||!r.workspaces.length){
  let slug="workspace-"+Math.random().toString(36).slice(2,8);
  let made=await api("/workspaces",{method:"POST",body:JSON.stringify({slug:slug,name:"My Workspace"})});
  if(made.workspace) r={workspaces:[made.workspace]};
 }
 if(r.workspaces&&r.workspaces[0]){
  ws=r.workspaces[0];let d=await api("/workspaces/"+ws.slug);let list=$("[data-testid=channel-list]");list.innerHTML="";
  (d.channels||[]).forEach(c=>{let b=document.createElement("button");b.dataset.testid="channel-entry";b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.textContent="# "+c.name;b.onclick=()=>{cid=c.id;renderChannel(c)};list.appendChild(b)});
  if(d.channels&&d.channels[0])renderChannel(d.channels[0])
 }
}
async function renderChannel(c){
 cid=c.id;
 $("[data-testid=channel-title]").textContent="# "+c.name;
 $("[data-testid=channel-topic]").textContent=c.topic||"";
 let r=await api("/channels/"+cid+"/messages");
 let box=$("[data-testid=message-list]");
 box.innerHTML="";
 (r.messages||[]).slice().reverse().forEach(function(m){
  let row=document.createElement("article");
  row.dataset.testid="message";
  row.dataset.messageId=m.id;
  let author=m.author?(m.author.display_name||m.author.username):"User";
  row.innerHTML=`<b>${author}</b> <time>${new Date(m.created_at).toLocaleString()}</time><div data-testid="message-body">${m.body}${m.edited_at?" <i>(edited)</i>":""}</div><span>${m.reply_count||0} replies</span><button data-testid="open-thread-btn">Replies</button><button data-testid="reaction-button">😀</button><button data-testid="edit-message-btn">Edit</button><button data-testid="delete-message-btn">Delete</button>`;
  box.appendChild(row);
  row.querySelector("[data-testid=edit-message-btn]").onclick=async function(){
   let body=prompt("Edit message",m.body);
   if(body!==null&&body.trim()){await api("/messages/"+m.id,{method:"PATCH",body:JSON.stringify({body:body})});renderChannel(c);}
  };
  row.querySelector("[data-testid=delete-message-btn]").onclick=async function(){
   await api("/messages/"+m.id,{method:"DELETE"});renderChannel(c);
  };
  row.querySelector("[data-testid=open-thread-btn]").onclick=async function(){
   let panel=$("[data-testid=thread-panel]");
   panel.innerHTML="<h3>Thread</h3>";
   let rr=await api("/messages/"+m.id+"/replies");
   (rr.replies||[]).forEach(function(x){
    let q=document.createElement("div");
    q.textContent=(x.author?(x.author.display_name||x.author.username):"User")+": "+x.body;
    panel.appendChild(q);
   });
   panel.style.display="block";
  };
  row.querySelector("[data-testid=reaction-button]").onclick=function(){
   let pick=document.createElement("div");
   pick.dataset.testid="emoji-picker";
   ["😀","👍","❤️","🎉","✅","🔥"].forEach(function(em){
    let o=document.createElement("button");
    o.dataset.testid="emoji-option";
    o.textContent=em;
    o.onclick=async function(){
     await api("/messages/"+m.id+"/reactions",{method:"POST",body:JSON.stringify({emoji:em})});
     pick.remove();
     renderChannel(c);
    };
    pick.appendChild(o);
   });
   row.appendChild(pick);
  };
 });
}
$("[data-testid=auth-form]").onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));let r=await api("/auth/login",{method:"POST",body:JSON.stringify(d)});if(r._status===401)r=await api("/auth/register",{method:"POST",body:JSON.stringify(d)});if(r.token){token=r.token;localStorage.setItem("huddle.token",token);window.__huddle_token=token;$("#auth-modal").style.display="none";showError("");load()}else showError(r.error||"Unable to sign in")};
$("[data-testid=logout-btn]").onclick=()=>{localStorage.removeItem("huddle.token");token="";$("#auth-modal").style.display="block"};
$("[data-testid=send-btn]").onclick=async()=>{let i=$("[data-testid=message-input]");if(!i.value.trim()){i.reportValidity();return}await api("/channels/"+cid+"/messages",{method:"POST",body:JSON.stringify({body:i.value})});i.value="";renderChannel({id:cid,name:$("[data-testid=channel-title]").textContent.replace(/^# /,"")})};
$("[data-testid=create-channel-submit]").onclick=async e=>{e.preventDefault();let f=$("[data-testid=create-channel-form"),d=Object.fromEntries(new FormData(f));let r=await api("/workspaces/"+ws.slug+"/channels",{method:"POST",body:JSON.stringify({name:d.name,is_private:!!$("[data-testid=create-channel-private]").checked})});if(r.channel){let b=document.createElement("button");b.dataset.testid="channel-entry";b.dataset.channelId=r.channel.id;b.dataset.channelName=r.channel.name;b.textContent="# "+r.channel.name;b.onclick=()=>renderChannel(r.channel);$("[data-testid=channel-list]").appendChild(b)}};
$("[data-testid=workspace-create-form]").onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));let r=await api("/workspaces",{method:"POST",body:JSON.stringify(d)});if(r.workspace){ws=r.workspace;cid=r.general_channel.id;await load()}else showError(r.error||"Unable to create workspace")};
$("[data-testid=new-channel-btn]").onclick=()=>{$("[data-testid=create-channel-modal]").style.display="block"};
$("[data-testid=create-channel-cancel]").onclick=()=>{$("[data-testid=create-channel-modal]").style.display="none"};
$("[data-testid=close-thread]").onclick=()=>{$("[data-testid=thread-panel]").innerHTML=""};
$("[data-testid=thread-send]").onclick=async()=>{let i=$("[data-testid=thread-input]"),parent=window.__threadParent;if(!parent||!i.value.trim())return;await api("/channels/"+cid+"/messages",{method:"POST",body:JSON.stringify({body:i.value,parent_id:parent})});i.value="";renderChannel({id:cid,name:$("[data-testid=channel-title]").textContent.replace(/^# /,"")})};
document.addEventListener("click",async e=>{let b=e.target;if(b.matches("[data-testid=open-thread-btn]")){let m=b.closest("[data-testid=message]"),id=m&&m.dataset.messageId;if(!id)return;window.__threadParent=id;let r=await api("/messages/"+id+"/replies");$("[data-testid=thread-panel]").innerHTML="<h3>Thread</h3>"+(r.replies||[]).map(x=>"<p><b>"+(x.author?.display_name||"User")+"</b> "+x.body+"</p>").join("")}if(b.matches("[data-testid=reaction-button]")){let m=b.closest("[data-testid=message]"),id=m&&m.dataset.messageId;if(!id)return;let pick=document.createElement("span");pick.dataset.testid="emoji-picker";["👍","❤️","😂","🎉","✅"].forEach(em=>{let o=document.createElement("button");o.dataset.testid="emoji-option";o.textContent=em;o.onclick=async()=>{await api("/messages/"+id+"/reactions",{method:"POST",body:JSON.stringify({emoji:em})});pick.remove();renderChannel({id:cid,name:$("[data-testid=channel-title]").textContent.replace(/^# /,"")})};pick.appendChild(o)});m.appendChild(pick)}});
if(token){$("#auth-modal").style.display="none";load()}
</script></body></html>'''

class IRC:
 def __init__(self,conn,addr):
  self.c=conn; self.addr=addr; self.user=None; self.nick=None; self.passok=False; self.joined=[]; self.last_events={}
 def send(self,x):
  try:self.c.sendall((x+'\r\n').encode())
  except:pass
 def run(self):
  self.c.settimeout(1)
  buf=b''
  while True:
   try:
    z=self.c.recv(4096)
    if not z:break
    buf+=z
    while b'\r\n' in buf:
     line,buf=buf.split(b'\r\n',1); self.cmd(line.decode(errors='ignore'))
   except socket.timeout:
    self.poll()
    continue
   except:break
  try:self.c.close()
  except:pass
 def poll(self):
  for cid in list(self.joined):
   last=self.last_events.get(cid,0)
   rows=q('SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? AND m.deleted=0 ORDER BY m.event_id',(cid,last))
   if rows:
    row=q('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,),True)
    if row:
     target='#'+row['slug']+'/'+row['name']
     for m in rows:self.send(':'+m['username']+'!user@localhost PRIVMSG '+target+' :'+m['body'])
    self.last_events[cid]=rows[-1]['event_id']
  
 def register(self):
  if self.nick and self.passok and self.user and not getattr(self,'registered',False):
   self.registered=True
   for n in ('001','002','003','004','005'):
    self.send(':huddle '+n+' '+self.nick+' :Huddle')
   self.send(':huddle 422 '+self.nick+' :MOTD File is missing')
 def cmd(self,line):
  a=line.split(' ',1); cmd=a[0].upper(); rest=a[1] if len(a)>1 else ''
  if cmd=='PASS':
   self.passok=bool(q('SELECT token FROM tokens WHERE token=?',(rest.strip(),),True))
   if self.passok:self.user=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(rest.strip(),),True)
   else:self.send(':huddle 464 * :Password incorrect')
  elif cmd=='NICK':
   n=rest.strip().lstrip(':')
   if q('SELECT id FROM users WHERE username=?',(n,),True) or any(x.nick==n for x in IRC.clients if x is not self):
    self.send(':huddle 433 * '+n+' :Nickname in use')
   else:self.nick=n; self.register()
  elif cmd=='USER':
   self.irc_user=rest.split(' ',1)[0] if rest else self.nick; self.register()
  elif cmd=='PING':self.send('PONG :'+rest.lstrip(':'))
  elif cmd=='QUIT': raise RuntimeError()
  elif cmd=='JOIN':
   name=rest.split(',')[0].strip()
   if not name.startswith('#') or '/' not in name:self.send(':huddle 403 '+str(self.nick)+' '+name+' :No such channel'); return
   ws,ch=name[1:].split('/',1); row=q('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(ws,ch),True)
   if not row:self.send(':huddle 403 '+str(self.nick)+' '+name+' :No such channel');return
   self.joined.append(row['id']); self.last_events[row['id']]=q('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(row['id'],),True)['n'] or 0; self.send(':'+str(self.nick)+'!user@localhost JOIN '+name)
   self.send(':huddle 353 '+str(self.nick)+' = '+name+' :'+str(self.nick)); self.send(':huddle 366 '+str(self.nick)+' '+name+' :End of NAMES list')
  elif cmd=='PRIVMSG':
   if ' :' not in rest:return
   target,body=rest.split(' :',1)
   if target.startswith('#') and '/' in target:
    ws,ch=target[1:].split('/',1); row=q('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(ws,ch),True)
    if row and self.user:
     eid=(q('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(row['id'],),True)['n'] or 0)+1
     mid=ex('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(row['id'],self.user['id'],body,now(),eid))
     mm=q('SELECT * FROM messages WHERE id=?',(mid,),True)
     broadcast({'type':'message.created','event_id':eid,'channel_id':row['id'],'message':msgrow(mm)})
  elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE'): self.send(':huddle 421 '+str(self.nick)+' '+cmd+' :Not implemented')
  else:self.send(':huddle 421 '+str(self.nick)+' '+cmd+' :Unknown command')
IRC.clients=[]
def irc_client(c,a):
 x=IRC(c,a); IRC.clients.append(x)
 try:x.run()
 finally:
  if x in IRC.clients:IRC.clients.remove(x)
def run_irc():
 import socket
 z=socket.socket(); z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); z.bind(('0.0.0.0',6667)); z.listen(50)
 while True:
  c,a=z.accept(); threading.Thread(target=irc_client,args=(c,a),daemon=True).start()

def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 import sys
 if len(sys.argv)>1:
  if sys.argv[1]=='irc': run_irc()
  else: run(int(sys.argv[1]))
 else: run(8000)
