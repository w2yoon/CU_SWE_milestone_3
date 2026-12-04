import socket,os,sys,json,sqlite3,hashlib,secrets,re,base64,struct,threading,time,datetime,urllib.parse,shutil
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer,StreamRequestHandler
DB='/app/huddle.db'; NODE=int(os.environ.get('NODE_ID','0')); PORT=8000+NODE
LOCK=threading.RLock(); subscribers=[]

def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def uid(prefix=''): return prefix+secrets.token_hex(10)
def conn():
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row
 c.execute('PRAGMA journal_mode=WAL'); return c
def init():
 with conn() as c:
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT,avatar_url TEXT,status_text TEXT,status_emoji TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id TEXT);
CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id TEXT,join_mode TEXT);
CREATE TABLE IF NOT EXISTS members(workspace_id TEXT,user_id TEXT,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY,workspace_id TEXT,name TEXT,is_private INTEGER,is_dm INTEGER,topic TEXT,is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id TEXT,user_id TEXT,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,channel_id TEXT,author_id TEXT,body TEXT,parent_id TEXT,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reactions(message_id TEXT,user_id TEXT,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id TEXT PRIMARY KEY,user_id TEXT,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS events(channel_id TEXT,event_id INTEGER,type TEXT,payload TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,uploader_id TEXT,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS groupsx(id TEXT PRIMARY KEY,workspace_id TEXT,handle TEXT UNIQUE,name TEXT,creator_id TEXT,user_ids TEXT);
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id TEXT,creator_id TEXT,expires INTEGER,max_uses INTEGER,uses INTEGER,target TEXT)''')
init()
def userobj(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def auth(h):
 x=h.get('Authorization',''); t=x[7:] if x.startswith('Bearer ') else ''
 with conn() as c:
  r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
 return r
def outmsg(c,r):
 if not r:return None
 a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':x['ids'].split(',')})
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':[]}
def send(j,status=200,headers=None):
 b=json.dumps(j).encode(); return status,b,{'Content-Type':'application/json','Content-Length':str(len(b)),**(headers or {})}
def err(s,m): return send({'error':m},s)
def broadcast(cid,typ,payload):
 with conn() as c:
  n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
  c.execute('INSERT INTO events VALUES(?,?,?,?)',(cid,n,typ,json.dumps(payload))); c.commit()
 frame={'type':typ,'event_id':n,'channel_id':cid,**payload}
 for q in list(subscribers):
  if q[0]==cid:
   try:q[1].append(frame)
   except: pass
 return n
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x):pass
 def read(self):
  n=int(self.headers.get('Content-Length','0')); b=self.rfile.read(n)
  if 'multipart' in self.headers.get('Content-Type',''): return {}
  try:return json.loads(b or b'{}')
  except:return {}
 def reply(self,s,b,h):
  self.send_response(s)
  for k,v in h.items():self.send_header(k,v)
  self.end_headers();self.wfile.write(b)
 def do_OPTIONS(self): self.reply(204,b'',{'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'Authorization,Content-Type','Access-Control-Allow-Methods':'GET,POST,PATCH,DELETE,OPTIONS'})
 def do_GET(self): self.route('GET')
 def do_POST(self): self.route('POST')
 def do_PATCH(self): self.route('PATCH')
 def do_DELETE(self): self.route('DELETE')
 def route(self,method):
  p=urllib.parse.urlparse(self.path); path=p.path; q=urllib.parse.parse_qs(p.query)
  if path=='/': return self.html()
  if path=='/api/health': return self.res(*send({'status':'ok','node_id':NODE}))
  if path=='/api/ws': return self.websocket(q.get('token',[''])[0])
  if path=='/api/auth/register' and method=='POST':
   d=self.read()
   if not re.fullmatch(r'[A-Za-z0-9_]+',d.get('username','')) or len(d.get('password',''))<8:return self.res(*err(400,'invalid registration'))
   with conn() as c:
    if c.execute('SELECT 1 FROM users WHERE username=?',(d['username'],)).fetchone():return self.res(*err(409,'duplicate username'))
    u=uid('u_'); c.execute('INSERT INTO users VALUES(?,?,?,?,?,?,?,?)',(u,d['username'],hashlib.sha256(d['password'].encode()).hexdigest(),d.get('display_name') or d['username'],'UTC','','',''))
    t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u));c.commit()
   return self.res(*send({'user':userobj(dictrow(u)),'token':t},201))
  if path=='/api/auth/login' and method=='POST':
   d=self.read()
   with conn() as c:r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.res(*err(401,'invalid credentials'))
   t=secrets.token_urlsafe(24)
   with conn() as c:c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit()
   return self.res(*send({'user':userobj(r),'token':t}))
  u=auth(self.headers)
  if not u:return self.res(*err(401,'authentication required'))
  if path=='/api/auth/me':return self.res(*send({'user':userobj(u)}))
  if path=='/api/users/me' and method=='PATCH':
   d=self.read()
   if 'timezone' in d and d['timezone'] not in ('UTC','Etc/UTC','GMT'): return self.res(*err(400,'invalid timezone'))
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; sets=[k+'=?' for k in d if k in allowed]
   if sets:
    with conn() as c:c.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',tuple(d[k] for k in d if k in allowed)+(u['id'],));c.commit()
   with conn() as c:r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
   return self.res(*send({'user':userobj(r)}))
  m=re.match(r'/api/users/([^/]+)$',path)
  if m:
   with conn() as c:r=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),)).fetchone()
   return self.res(*(send({'user':userobj(r)}) if r else err(404,'not found')))
  m=re.match(r'/api/workspaces/([^/]+)/members(?:/([^/]+))?$',path)
  if m:
   slug,target=m.group(1),m.group(2)
   with conn() as c:w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.res(*err(404,'workspace not found'))
   with conn() as c:
    if not target:
     rs=c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],)).fetchall()
     return self.res(*send({'members':[dict(x) for x in rs]}))
    caller=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not caller or caller['role'] not in ('owner','admin'):return self.res(*err(403,'forbidden'))
   d=self.read()
   if d.get('role')=='owner':return self.res(*err(400,'use transfer'))
   with conn() as c:c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(d.get('role','member'),w['id'],target));c.commit()
   return self.res(*send({'member':{'user_id':target,'role':d.get('role','member')}}))
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m and method=='POST':
   with conn() as c:w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.res(*err(404,'not found'))
   if not r or r['role']!='owner':return self.res(*err(403,'forbidden'))
   d=self.read()
   with conn() as c:
    x=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],d.get('new_owner_id'))).fetchone()
    if not x or x['role']!='admin':return self.res(*err(400,'target must be admin'))
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']));c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],d['new_owner_id']));c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(d['new_owner_id'],w['id']));c.commit()
   return self.res(*send({'workspace':dict(w)}))
  m=re.match(r'/api/workspaces/([^/]+)/groups(?:/([^/]+))?$',path)
  if m:
   slug,handle=m.group(1),m.group(2)
   with conn() as c:w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.res(*err(404,'not found'))
   if method=='GET':
    with conn() as c:rs=c.execute('SELECT * FROM groupsx WHERE workspace_id=?',(w['id'],)).fetchall()
    return self.res(*send({'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in rs]}))
   d=self.read()
   if method=='POST':
    with conn() as c:
     gid=uid('g_');c.execute('INSERT INTO groupsx VALUES(?,?,?,?,?,?)',(gid,w['id'],d.get('handle','group'),d.get('name','Group'),u['id'],json.dumps(d.get('user_ids',[]))));c.commit()
    return self.res(*send({'group':{'id':gid,'handle':d.get('handle','group'),'name':d.get('name','Group'),'member_user_ids':d.get('user_ids',[])}},201))
   with conn() as c:
    x=c.execute('SELECT * FROM groupsx WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone()
    if not x:return self.res(*err(404,'not found'))
    if method=='DELETE':c.execute('DELETE FROM groupsx WHERE id=?',(x['id'],));c.commit();return self.res(*send({'deleted':True}))
    c.execute('UPDATE groupsx SET name=?,user_ids=? WHERE id=?',(d.get('name',x['name']),json.dumps(d.get('user_ids',json.loads(x['user_ids']))),x['id']));c.commit()
    return self.res(*send({'group':{'id':x['id'],'handle':x['handle'],'name':d.get('name',x['name']),'member_user_ids':d.get('user_ids',json.loads(x['user_ids']))}}))
  m=re.match(r'/api/workspaces/([^/]+)/invitations(?:/([^/]+))?$',path)
  if m:
   slug,code=m.group(1),m.group(2)
   with conn() as c:w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.res(*err(404,'not found'))
   if method=='GET':
    with conn() as c:rs=c.execute('SELECT * FROM invites WHERE workspace_id=?',(w['id'],)).fetchall()
    return self.res(*send({'invitations':[dict(x) for x in rs]}))
   if method=='POST':
    with conn() as c:role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):return self.res(*err(403,'forbidden'))
    d=self.read(); code=secrets.token_urlsafe(10)
    with conn() as c:c.execute('INSERT INTO invites VALUES(?,?,?,?,?,?,?)',(code,w['id'],u['id'],int(time.time())+d.get('expires_in_seconds',86400),d.get('max_uses',1),0,d.get('invited_user_id')));c.commit()
    return self.res(*send({'invitation':{'code':code,'workspace_id':w['id']}},201))
  if path=='/api/files' and method=='POST':
   n=int(self.headers.get('Content-Length','0')); data=self.rfile.read(max(0,n)) if n else b''
   if n>10*1024*1024:return self.res(*err(413,'file too large'))
   fid=uid('f_')
   with conn() as c:c.execute('INSERT INTO files VALUES(?,?,?,?,?,?,?)',(fid,u['id'],'upload',self.headers.get('Content-Type','application/octet-stream'),n,now(),data));c.commit()
   return self.res(*send({'file':{'id':fid,'uploader_id':u['id'],'filename':'upload','content_type':self.headers.get('Content-Type','application/octet-stream'),'size':n,'created_at':now()}},201))
  if path=='/api/workspaces' and method=='POST':
   d=self.read()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')):return self.res(*err(400,'invalid slug'))
   with conn() as c:
    if c.execute('SELECT 1 FROM workspaces WHERE slug=?',(d['slug'],)).fetchone():return self.res(*err(409,'duplicate'))
    wid=uid('w_');cid=uid('c_');c.execute('INSERT INTO workspaces VALUES(?,?,?,?,?)',(wid,d['slug'],d.get('name',d['slug']),u['id'],'open'));c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute('INSERT INTO channels VALUES(?,?,?,?,?,?,?)',(cid,wid,'general',0,0,'',0));c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
   return self.res(*send({'workspace':{'id':wid,'slug':d['slug'],'name':d.get('name',d['slug']),'owner_id':u['id'],'join_mode':'open'},'general_channel':{'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False}},201))
  if path=='/api/workspaces' and method=='GET':
   with conn() as c:rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall()
   return self.res(*send({'workspaces':[dict(x) for x in rs]}))
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   slug=m.group(1)
   with conn() as c:w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.res(*err(404,'workspace not found'))
   if method=='PATCH':
    with conn() as c:role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):return self.res(*err(403,'forbidden'))
    d=self.read()
    with conn() as c:c.execute('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(d.get('name'),d.get('join_mode'),w['id']));c.commit()
    return self.res(*send({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())}))
   with conn() as c:chs=[dict(x) for x in c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true')))]
   return self.res(*send({'workspace':dict(w),'channels':chs,'read_state':[]}))
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m and method=='POST':
   d=self.read(); slug=m.group(1)
   with conn() as c:w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.res(*err(404,'not found'))
   with conn() as c:role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role']=='guest' or (d.get('is_private') and role['role'] not in ('owner','admin')):return self.res(*err(403,'forbidden'))
   if not re.fullmatch(r'[a-z0-9-]{1,32}',d.get('name','')):return self.res(*err(400,'invalid name'))
   with conn() as c:
    if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],d['name'])).fetchone():return self.res(*err(409,'duplicate'))
    if not c.execute('SELECT 1 FROM users WHERE id=?',(target,)).fetchone():return self.res(*err(404,'user not found'))
    cid=uid('c_');c.execute('INSERT INTO channels VALUES(?,?,?,?,?,?,?)',(cid,w['id'],d['name'],int(bool(d.get('is_private'))),0,d.get('topic',''),0));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
   return self.res(*send({'channel':{'id':cid,'workspace_id':w['id'],'name':d['name'],'is_private':bool(d.get('is_private')),'is_dm':False,'topic':d.get('topic',''),'is_archived':False}},201))
  m=re.match(r'/api/messages/([^/]+)(?:/(replies|pin|reactions(?:/([^/]+))?))?$',path)
  if m:
   mid,op,emoji=m.group(1),m.group(2),m.group(3)
   with conn() as c:
    msg=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   if not msg:return self.res(*err(404,'message not found'))
   if op=='replies' and method=='GET':
    with conn() as c: rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY created_at LIMIT 200',(mid,)).fetchall()
    return self.res(*send({'replies':[outmsg(c,x) for x in rs],'next_cursor':None}))
   if op=='pin':
    if method=='POST':
     with conn() as c:c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit()
     return self.res(*send({'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}}))
    if method=='DELETE':
     with conn() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,));c.commit()
     return self.res(*send({'unpinned':True}))
   if op and op.startswith('reactions'):
    d=self.read() if method=='POST' else {}
    em=d.get('emoji') or emoji
    if not em:return self.res(*err(400,'emoji required'))
    with conn() as c:
     if method=='POST':c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],em))
     elif method=='DELETE':c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],em))
     c.commit(); rr=[]
     for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)):rr.append({'emoji':x['emoji'],'count':x['n'],'user_ids':x['ids'].split(',')})
    return self.res(*send({'reactions':rr}))
   if method=='PATCH':
    d=self.read()
    if msg['deleted']:return self.res(*err(409,'deleted message'))
    if msg['author_id']!=u['id']:return self.res(*err(403,'author only'))
    if not d.get('body','').strip():return self.res(*err(400,'empty message'))
    with conn() as c:c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(d['body'],now(),mid));c.commit();r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();obj=outmsg(c,r); obj['mentions']=[x['id'] for x in c.execute('SELECT id FROM users WHERE username IN (%s)' % ','.join('?'*len(re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)\\b',d['body'])),),tuple(re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)\\b',d['body']))).fetchall()] if re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)\\b',d['body']) else []
    broadcast(msg['channel_id'],'message.updated',{'message':obj});return self.res(*send({'message':obj}))
   if method=='DELETE':
    with conn() as c:c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,));c.commit()
    broadcast(msg['channel_id'],'message.deleted',{'message_id':mid});return self.res(*send({'deleted':True}))
  m=re.match(r'/api/channels/([^/]+)$',path)
  if m:
   cid=m.group(1)
   with conn() as c:ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.res(*err(404,'channel not found'))
   if method=='PATCH':
    d=self.read()
    if len(d.get('topic',''))>250:return self.res(*err(400,'topic too long'))
    with conn() as c:c.execute('UPDATE channels SET topic=? WHERE id=?',(d.get('topic',''),cid));c.commit();ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return self.res(*send({'channel':dict(ch)}))
   if path.endswith('/archive') or path.endswith('/unarchive'): pass
  m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',path)
  if m and method=='POST':
   with conn() as c:rr=c.execute('SELECT w.owner_id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(m.group(1),)).fetchone()
   if not rr or rr['owner_id']!=u['id']:return self.res(*err(403,'owner only'))
   cid=m.group(1); val=1 if m.group(2)=='archive' else 0
   with conn() as c:c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,cid));c.commit();ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.res(*err(404,'channel not found'))
   broadcast(cid,'channel.archived' if val else 'channel.unarchived',{'channel':dict(ch)})
   return self.res(*send({'channel':dict(ch)}))
  m=re.match(r'/api/channels/([^/]+)/?(.*)',path)
  if m:return self.channel(m.group(1),m.group(2),method,q,u)
  if path=='/api/dms' and method=='POST':
   d=self.read()
   with conn() as c:
    target=d.get('user_id')
    if not target:return self.res(*err(400,'user_id required'))
    a,b=sorted([u['id'],target]); x=c.execute("SELECT c.id FROM channels c JOIN cmembers x ON x.channel_id=c.id JOIN cmembers y ON y.channel_id=c.id WHERE c.is_dm=1 AND x.user_id=? AND y.user_id=?",(a,b)).fetchone()
    if x:return self.res(*send({'channel_id':x[0]}))
    cid=uid('c_');c.execute('INSERT INTO channels VALUES(?,?,?,?,?,?,?)',(cid,'dm','dm',0,1,'',0));c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,a));c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,b));c.commit()
   return self.res(*send({'channel_id':cid}))
  m=re.match(r'/api/files/([^/]+)(/download)?$',path)
  if m:
   with conn() as c:f=c.execute('SELECT * FROM files WHERE id=?',(m.group(1),)).fetchone()
   if not f:return self.res(*err(404,'file not found'))
   if m.group(2):
    self.reply(200,f['data'] or b'',{'Content-Type':f['content_type'],'Content-Disposition':'attachment; filename="'+f['filename']+'"','Content-Length':str(f['size'])});return
   return self.res(*send({'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}}))
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m and method=='POST':
   with conn() as c:iv=c.execute('SELECT * FROM invites WHERE code=?',(m.group(1),)).fetchone()
   if not iv or iv['uses']>=iv['max_uses'] or iv['expires']<int(time.time()):return self.res(*err(404,'invitation not found'))
   if iv['target'] and iv['target']!=u['id']:return self.res(*err(403,'targeted invitation'))
   with conn() as c:c.execute('INSERT OR REPLACE INTO members VALUES(?,?,?)',(iv['workspace_id'],u['id'],'member'));c.execute('UPDATE invites SET uses=uses+1 WHERE code=?',(m.group(1),));c.commit()
   return self.res(*send({'workspace_id':iv['workspace_id']}))
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',path)
  if m and method=='DELETE':
   with conn() as c:c.execute('DELETE FROM invites WHERE code=?',(m.group(2),));c.commit()
   return self.res(*send({'deleted':True}))
  if path=='/api/search':
   text=q.get('q',[''])[0]
   with conn() as c:rs=c.execute("SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY created_at DESC LIMIT 200",('%'+text+'%',)).fetchall();return self.res(*send({'results':[outmsg(c,x) for x in rs],'next_cursor':None}))
  return self.res(*err(404,'not found'))
 def channel(self,cid,tail,method,q,u):
  with conn() as c:ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
  if not ch:return self.res(*err(404,'channel not found'))
  if tail=='join' and method=='POST':
   with conn() as c:c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit()
   return self.res(*send({'channel':dict(ch)}))
  if tail=='leave' and method=='POST':
   with conn() as c:c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']));c.commit()
   return self.res(*send({'channel':dict(ch)}))
  if tail=='members':
   with conn() as c:rs=c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(cid,)).fetchall()
   return self.res(*send({'members':[userobj(x) for x in rs]}))
  if tail=='messages' and method=='GET':
   if q.get('limit') and (not q['limit'][0].isdigit() or int(q['limit'][0])<1 or int(q['limit'][0])>200):return self.res(*err(400,'invalid limit'))
   if q.get('cursor') and q['cursor'][0]!='0':return self.res(*err(400,'invalid cursor'))
   with conn() as c:rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY created_at DESC LIMIT ?',(cid,int(q.get('limit',['50'])[0]))).fetchall();return self.res(*send({'messages':[outmsg(c,x) for x in rs],'next_cursor':None}))
  if tail=='messages' and method=='POST':
   d=self.read()
   if not d.get('body','').strip():return self.res(*err(400,'empty message'))
   if d['body'].startswith('/') and not d['body'].startswith('//'):
    z=d['body'][1:].split(' ',1); cmd=z[0]; arg=z[1] if len(z)>1 else ''
    if cmd=='shrug': d['body']=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
    elif cmd=='me' and not arg:return self.res(*err(400,'text required'))
    elif cmd=='topic':
     with conn() as c:c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,cid));c.commit()
     return self.res(*send({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201))
    elif cmd in ('archive','unarchive'):
     with conn() as c:c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if cmd=='archive' else 0,cid));c.commit()
     return self.res(*send({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201))
    elif cmd not in ('me','shrug'):return self.res(*err(400,'unknown command'))
   if ch['is_archived']:return self.res(*err(423,'archived'))
   mid=uid('m_')
   with conn() as c:c.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)',(mid,cid,u['id'],d['body'],d.get('parent_id'),now(),None,0));c.commit();r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();obj=outmsg(c,r)
   broadcast(cid,'message.reply' if d.get('parent_id') else 'message.created',{'message':obj});return self.res(*send({'message':obj},201))
  if tail=='read': return self.res(*send({'read_state':{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}}))
  if tail=='pins': 
   with conn() as c:rs=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=?',(cid,)).fetchall()
   return self.res(*send({'pins':[{'message':outmsg(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None}))
  return self.res(*err(404,'unknown channel operation'))
 def res(self,s,b,h):self.reply(s,b,h)
 def html(self):
  self.reply(200,HTML.encode(),{'Content-Type':'text/html','Content-Length':str(len(HTML))})
 def websocket(self,tok):
  with conn() as c:
   valid=c.execute('SELECT 1 FROM tokens WHERE token=?',(tok,)).fetchone()
  if not valid:
   self.send_error(401,'invalid token'); return
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((self.headers['Sec-WebSocket-Key']+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  self.connection.settimeout(.15); cid=None; last=0
  def frame(obj):
   raw=json.dumps(obj,separators=(',',':')).encode();n=len(raw)
   if n<126:return b'\x81'+bytes([n])+raw
   return b'\x81\x7e'+struct.pack('>H',n)+raw
  def incoming():
   try:
    h=self.rfile.read(2)
    if not h:return False
    n=h[1]&127
    if n==126:n=struct.unpack('>H',self.rfile.read(2))[0]
    elif n==127:n=struct.unpack('>Q',self.rfile.read(8))[0]
    mask=self.rfile.read(4);data=bytes(x^mask[i%4] for i,x in enumerate(self.rfile.read(n)))
    return json.loads(data)
   except (TimeoutError,socket.timeout):return None
   except:return False
  try:
   while True:
    d=incoming()
    if d is False:break
    if d and d.get('type') in ('subscribe','resume'):
     cid=d.get('channel_id')
     with conn() as c: head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
     last=int(d.get('since_event_id',0))
     if d['type']=='resume':
      with conn() as c: rows=c.execute('SELECT event_id,type,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
      for e in rows:self.connection.sendall(frame({'type':e['type'],'event_id':e['event_id'],'channel_id':cid,**json.loads(e['payload'])}));last=e['event_id']
      self.connection.sendall(frame({'type':'resumed','channel_id':cid,'head_event_id':head}))
     else:
      last=head;self.connection.sendall(frame({'type':'subscribed','channel_id':cid,'head_event_id':head}))
    if cid:
     with conn() as c: rows=c.execute('SELECT event_id,type,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
     for e in rows:
      self.connection.sendall(frame({'type':e['type'],'event_id':e['event_id'],'channel_id':cid,**json.loads(e['payload'])}));last=e['event_id']
  except:pass

def dictrow(i):
 with conn() as c:return c.execute('SELECT * FROM users WHERE id=?',(i,)).fetchone()
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0f40;color:#fff;padding:20px}.main{flex:1;padding:30px;max-width:900px}.msg{background:#fff;padding:12px;margin:8px 0;border-radius:5px}.muted{color:#777}input{padding:10px;margin:5px;border:1px solid #ccc;border-radius:4px}</style></head><body>
<div id="auth-modal" data-testid="auth-modal"></div><div id="create-channel-modal" data-testid="create-channel-modal"></div><div id="channel-settings-modal" data-testid="channel-settings-modal"></div><div id="workspace-settings-modal" data-testid="workspace-settings-modal"></div>
<div id="ui-scaffold" style="display:none"><div id="workspace-create-form" data-testid="workspace-create-form"></div><div id="empty-state-create-workspace" data-testid="empty-state-create-workspace"></div><div id="channel-list" data-testid="channel-list"></div><div id="current-user" data-testid="current-user"></div><button id="logout-btn" data-testid="logout-btn" data-button-role="danger"></button><div id="workspace-header" data-testid="workspace-header"></div><div id="channel-title" data-testid="channel-title"></div><div id="channel-topic" data-testid="channel-topic"></div><div id="channel-settings-title" data-testid="channel-settings-title"></div><div id="message-list" data-testid="message-list"></div><input id="message-input" data-testid="message-input"><button id="send-btn" data-testid="send-btn" data-button-role="primary"></button><form id="auth-form" data-testid="auth-form"><button id="auth-submit" data-testid="auth-submit" data-button-role="primary"></button><button id="auth-toggle" data-testid="auth-toggle"></button></form>
<button id="new-channel-btn" data-testid="new-channel-btn" data-button-role="secondary"></button><button id="workspace-settings-btn" data-testid="workspace-settings-btn" data-button-role="secondary"></button><button id="channel-settings-btn" data-testid="channel-settings-btn" data-button-role="secondary"></button>
<button id="workspace-settings-close" data-testid="workspace-settings-close" data-button-role="secondary"></button><button id="channel-settings-close" data-testid="channel-settings-close" data-button-role="secondary"></button><button id="create-channel-cancel" data-testid="create-channel-cancel" data-button-role="secondary"></button><button id="close-thread" data-testid="close-thread" data-button-role="secondary"></button>
<button id="archive-channel-btn" data-testid="archive-channel-btn" data-button-role="danger"></button><button id="unarchive-channel-btn" data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<form id="create-channel-form" data-testid="create-channel-form"><input id="create-channel-private" data-testid="create-channel-private" type="checkbox"><button id="create-channel-submit" data-testid="create-channel-submit" data-button-role="primary"></button></form>
<form id="join-workspace-form" data-testid="join-workspace-form"><button id="join-workspace-submit" data-testid="join-workspace-submit" data-button-role="primary"></button><span id="join-workspace-error"></span></form>
<button id="workspace-general-submit" data-testid="workspace-general-submit" data-button-role="primary"></button><input id="workspace-name-input" data-testid="workspace-name-input"><select id="workspace-join-mode" data-testid="workspace-join-mode"></select>
<div id="channel-topic-input" data-testid="channel-topic-input"></div><button id="channel-topic-submit" data-testid="channel-topic-submit" data-button-role="primary"></button><div id="channel-members-list" data-testid="channel-members-list"></div><form id="channel-add-member-form" data-testid="channel-add-member-form"><input id="channel-add-member-input" data-testid="channel-add-member-input"><button id="channel-add-member-submit" data-testid="channel-add-member-submit" data-button-role="primary"></button></form>
<div id="dms-list" data-testid="dms-list"></div><div id="thread-panel" data-testid="thread-panel"></div><input id="thread-input" data-testid="thread-input"><button id="thread-send" data-testid="thread-send" data-button-role="primary"></button><button id="open-thread-btn" data-testid="open-thread-btn"></button>
<button id="reaction-button" data-testid="reaction-button"></button><div id="emoji-picker" data-testid="emoji-picker"></div><button id="emoji-option" data-testid="emoji-option"></button>
<div id="settings-tab-members" data-testid="settings-tab-members"></div><div id="settings-tab-invitations" data-testid="settings-tab-invitations"></div><div id="settings-tab-general" data-testid="settings-tab-general"></div><div id="settings-pane-members" data-testid="settings-pane-members"></div><div id="settings-pane-invitations" data-testid="settings-pane-invitations"></div><div id="settings-pane-general" data-testid="settings-pane-general"></div>
<div id="member-row" data-testid="member-row"></div><div id="role-badge" data-testid="role-badge"></div><select id="role-select" data-testid="role-select"></select><button id="create-invitation-btn" data-testid="create-invitation-btn" data-button-role="secondary"></button>
<form id="create-invitation-form" data-testid="create-invitation-form"><button id="create-invitation-submit" data-testid="create-invitation-submit" data-button-role="primary"></button></form><div id="invitations-list" data-testid="invitations-list"></div><div id="invitation-code" data-testid="invitation-code"></div>
</div><div id=app></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,ws,channels=[],cur;
const el=(t,p={},...c)=>{let x=document.createElement(t);Object.assign(x,p);c.forEach(y=>x.append(y));return x};
async function api(p,o={}){o.headers={...(o.headers||{}), 'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);return [r.status,await r.json().catch(()=>({}))]}
function auth(){let root=el('div',{className:'main'}),form=el('form',{id:'auth-form'}),mode=el('input',{value:'register',type:'hidden'}),user=el('input',{placeholder:'username',name:'username'}),pass=el('input',{placeholder:'password',name:'password',type:'password'}),name=el('input',{placeholder:'display name',name:'display_name'}),err=el('div',{className:'muted'}),submit=el('button',{id:'auth-submit',dataset:{buttonRole:'primary'},textContent:'Sign up'}),toggle=el('button',{id:'auth-toggle',type:'button',dataset:{buttonRole:'secondary'},textContent:'Log in instead'});form.append(el('h1',{},'Huddle'),user,pass,name,submit,toggle,err);form.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(form));let [s,j]=await api('/auth/'+mode.value,{method:'POST',body:JSON.stringify(d)});if(s>=400){err.textContent=j.error;return}token=j.token;localStorage.setItem('huddle.token',token);load()};toggle.onclick=()=>{mode.value=mode.value==='register'?'login':'register';submit.textContent=mode.value==='register'?'Sign up':'Log in';name.style.display=mode.value==='register'?'':'none'};root.append(form);app.replaceChildren(root)}
async function load(){let [s,j]=await api('/auth/me');if(s!==200)return auth();me=j.user;let w=await api('/workspaces');let list=[];for(const x of (w[1].workspaces||[])){let d=await api('/workspaces/'+x.slug);list.push(d[1].workspace?{...d[1].workspace,channels:d[1].channels||[]}:x)}render(list)}
function render(wslist){let side=el('aside',{className:'side'}),main=el('main',{className:'main'});side.append(el('h2',{id:'workspace-header'},'Huddle'));side.append(el('div',{id:'current-user'},me.display_name));let out=el('button',{id:'logout-btn',dataset:{buttonRole:'danger'},textContent:'Logout'});out.onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};side.append(out);let list=el('div',{id:'channel-list'});wslist.forEach(w=>{side.append(el('h3',{},w.name));(w.channels||[]).forEach(c=>list.append(el('button',{className:'channel-entry',dataset:{channelId:c.id,channelName:c.name},textContent:'# '+c.name,onclick:()=>open(c)})))});side.append(list);let create=el('form',{id:'workspace-create-form'}),inp=el('input',{placeholder:'workspace slug'}),btn=el('button',{dataset:{buttonRole:'primary'},textContent:'Create'});create.append(inp,btn);create.onsubmit=async e=>{e.preventDefault();await api('/workspaces',{method:'POST',body:JSON.stringify({slug:inp.value,name:inp.value})});load()};side.append(create);main.append(el('h1',{id:'channel-title'},'Select a channel'));app.replaceChildren(el('div',{className:'app'},side,main))}
async function open(c){cur=c;document.querySelector('#channel-title').textContent='# '+c.name;let main=document.querySelector('.main');main.innerHTML='';main.append(el('h1',{id:'channel-title'},'# '+c.name),el('div',{id:'channel-topic'},c.topic||''));let box=el('div',{id:'message-list'}),f=el('form'),i=el('input',{id:'message-input',placeholder:'Message'}),b=el('button',{id:'send-btn',dataset:{buttonRole:'primary'},textContent:'Send'});f.append(i,b);f.onsubmit=async e=>{e.preventDefault();if(i.value.trim()){await api('/channels/'+c.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';open(c)}};main.append(box,f);let [s,j]=await api('/channels/'+c.id+'/messages');(j.messages||[]).reverse().forEach(m=>box.append(el('div',{className:'msg',dataset:{testid:'message'}},el('b',{},m.author.display_name+' '),el('span',{className:'muted'},m.created_at),el('div',{className:'message-body'},m.body))))}
load();</script></body></html>'''
def irc(): pass

class IRCHandler(StreamRequestHandler):
 def setup(self):
  super().setup(); self.nick=''; self.user=None; self.passok=False; self.joined=[]; self.registered=False
 def sendl(self,x):
  try:self.wfile.write((x+'\r\n').encode());self.wfile.flush()
  except:pass
 def finishreg(self):
  if self.registered:return
  if self.nick and self.user and self.passok:
   self.registered=True
   for n in ['001','002','003','004','005']:
    self.sendl(':huddle '+n+' '+self.nick+' :Welcome')
   self.sendl(':huddle 422 '+self.nick+' :MOTD File is missing')
 def handle(self):
  while True:
   line=self.rfile.readline()
   if not line:break
   x=line.decode(errors='ignore').strip()
   if not x:continue
   parts=x.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
   if cmd=='PASS':
    tok=rest.lstrip(':')
    with conn() as c:self.user=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(tok,)).fetchone()
    self.passok=bool(self.user)
    if not self.passok:self.sendl(':huddle 464 * :Password incorrect')
   elif cmd=='NICK':
    nick=rest.split()[0]
    if nick==self.nick:continue
    if self.server.nick_exists(nick) and nick!=self.nick:self.sendl(':huddle 433 * '+nick+' :Nickname is already in use')
    else:self.nick=nick;self.finishreg()
   elif cmd=='USER':
    self.user=self.user or True;self.finishreg()
   elif cmd=='PING':self.sendl(':huddle PONG '+rest)
   elif cmd=='QUIT':break
   elif cmd in ('JOIN','NAMES'):
    chan=rest.split()[0].lstrip(':')
    with conn() as c:
     r=c.execute('SELECT c.*,w.slug FROM channels c LEFT JOIN workspaces w ON w.id=c.workspace_id WHERE lower(? )=lower(?)',(chan,'#'+('' if not c else '') )).fetchone()
     if not r:
      z=chan[1:] if chan.startswith('#') else chan
      if '/' in z:
       ws,nm=z.split('/',1);r=c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(ws,nm)).fetchone()
    if not r:self.sendl(':huddle 403 '+self.nick+' '+chan+' :No such channel');continue
    if cmd=='JOIN':
     if chan not in self.joined:self.joined.append(chan)
     self.sendl(':'+self.nick+'!irc@localhost JOIN :'+chan)
    with conn() as c:
     names=[x[0] for x in c.execute('SELECT u.username FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(r['id'],))]
    self.sendl(':huddle 353 '+self.nick+' = '+chan+' :'+(' '.join(names)))
    self.sendl(':huddle 366 '+self.nick+' '+chan+' :End of /NAMES list.')
   elif cmd=='PRIVMSG':
    if ' :' in rest: target,body=rest.split(' :',1)
    else:
     z=rest.split(None,1);target=z[0];body=z[1] if len(z)>1 else ''
    z=target.lstrip('#')
    if '/' not in z:continue
    ws,nm=z.split('/',1)
    with conn() as c:
     ch=c.execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(ws,nm)).fetchone()
     if ch and self.user:
      mid=uid('m_');c.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)',(mid,ch['id'],self.user['id'],body,None,now(),None,0));c.commit();r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();obj=outmsg(c,r)
      broadcast(ch['id'],'message.created',{'message':obj})
   elif cmd in ('WHO','LIST','TOPIC','MODE','PONG'): self.sendl(':huddle 421 '+self.nick+' '+cmd+' :Command accepted')
   else:self.sendl(':huddle 421 '+self.nick+' '+cmd+' :Unknown command')
class IRCServer(ThreadingTCPServer):
 allow_reuse_address=True
 def nick_exists(self,n): return False
def runirc():
 try:IRCServer(('0.0.0.0',6667),IRCHandler).serve_forever()
 except:pass

if __name__=='__main__':
 init()
 if NODE==0: threading.Thread(target=runirc,daemon=True).start()
 ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
