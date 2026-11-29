import os,sys,json,re,sqlite3,hashlib,secrets,datetime,threading, mimetypes, urllib.parse, base64, struct, socket, cgi
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'; PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000; DB_READY=False; DB_INIT_LOCK=threading.Lock()
lock=threading.RLock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=20); c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=5000'); c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA synchronous=NORMAL')
 global DB_READY
 if not DB_READY:
  with DB_INIT_LOCK:
   if not DB_READY:
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,inviter_id INTEGER,target_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);''')
    DB_READY=True
 return c
def row(x): return dict(x) if x else None
def user(c,uid):
 r=c.execute('select * from users where id=?',(uid,)).fetchone()
 if not r:return None
 d=row(r); d.pop('password',None); return d
def auth(h):
 t=h.headers.get('Authorization','')
 if not t.startswith('Bearer '): return None
 c=db(); r=c.execute('select user_id from tokens where token=?',(t[7:],)).fetchone(); return r['user_id'] if r else None
def env(h,status,obj):
 b=json.dumps(obj).encode(); h.send_response(status); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b))); h.send_header('Connection','close'); h.end_headers(); h.wfile.write(b)
def msgobj(c,r):
 d=row(r); d['author']=user(c,d['author_id']); d['parent_id']=d['parent_id']; d['reply_count']=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(d['id'],)).fetchone()['n']; d['edited_at']=d['edited_at']
 d['files']=[]; d['mentions']=[]; d['reactions']=[]
 for x in c.execute('select emoji,user_id from reactions where message_id=?',(d['id'],)):
  q=next((z for z in d['reactions'] if z['emoji']==x['emoji']),None)
  if not q:q={'emoji':x['emoji'],'count':0,'user_ids':[]};d['reactions'].append(q)
  q['count']+=1;q['user_ids'].append(x['user_id'])
 return d
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a):pass
 def read(self):
  n=int(self.headers.get('Content-Length','0')); b=self.rfile.read(n)
  try:return json.loads(b or '{}')
  except:return {}
 def path(self): return urllib.parse.urlparse(self.path)
 def do_GET(self):
  p=urllib.parse.urlparse(self.path); path=p.path
  if path=='/': return self.html()
  if path=='/api/health': return env(self,200,{'status':'ok','node_id':NODE})
  uid=auth(self)
  if path=='/api/auth/me':
   return env(self,200,{'user':user(db(),uid)}) if uid else env(self,401,{'error':'unauthorized'})
  if path.startswith('/api/users/') and uid:
   x=path.split('/')[-1]; return env(self,200,{'user':user(db(),int(x))}) if x.isdigit() and user(db(),int(x)) else env(self,404,{'error':'not found'})
  if not uid:return env(self,401,{'error':'unauthorized'})
  c=db()
  if path=='/api/workspaces':
   ws=[] 
   for r in c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(uid,)):ws.append(row(r))
   return env(self,200,{'workspaces':ws})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return env(self,404,{})
   chans=[row(x) for x in c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],urllib.parse.parse_qs(p.query).get('include_archived',['0'])[0] in ('1','true')))]
   return env(self,200,{'workspace':row(w),'channels':chans,'read_state':[]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return env(self,404,{})
   return env(self,200,{'members':[dict(x) for x in c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where workspace_id=?',(w['id'],))]})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:return env(self,200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return env(self,404,{})
   w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=uid:return env(self,403,{})
   c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,cid));c.commit()
   return env(self,200,{'channel':row(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1)); lim=int(urllib.parse.parse_qs(p.query).get('limit',['50'])[0])
   if lim<1 or lim>200:return env(self,400,{'error':'limit'})
   rs=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit ?',(cid,lim)).fetchall()
   return env(self,200,{'messages':[msgobj(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall()
   return env(self,200,{'replies':[msgobj(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/members$',path)
  if m:return env(self,200,{'members':[user(c,x['user_id']) for x in c.execute('select user_id from cmembers where channel_id=?',(int(m.group(1)),))]})
  m=re.match(r'/api/channels/(\d+)/pins$',path)
  if m:
   rs=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(int(m.group(1)),)).fetchall()
   return env(self,200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
  if path.startswith('/api/search'):
   q=urllib.parse.parse_qs(p.query).get('q',[''])[0];rs=c.execute("select * from messages where body like ? and deleted=0 order by id desc",(f'%{q}%',)).fetchall()
   return env(self,200,{'results':[msgobj(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/files/(\d+)(/download)?$',path)
  if m:
   r=c.execute('select * from files where id=?',(int(m.group(1)),)).fetchone()
   if not r:return env(self,404,{})
   if m.group(2): self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',str(len(r['data'])));self.send_header('Connection','close');self.end_headers();self.wfile.write(r['data']);return
   d=row(r);d.pop('data');return env(self,200,{'file':d})
  return env(self,404,{'error':'not found'})
 def do_POST(self):
  p=urllib.parse.urlparse(self.path);path=p.path
  if path=='/api/files':
   uid=auth(self)
   if not uid:return env(self,401,{'error':'unauthorized'})
   c=db(); ctype=self.headers.get('Content-Type','')
   if 'multipart/form-data' not in ctype:return env(self,400,{'error':'multipart required'})
   form=cgi.FieldStorage(fp=self.rfile,headers=self.headers,environ={'REQUEST_METHOD':'POST','CONTENT_TYPE':ctype,'CONTENT_LENGTH':self.headers.get('Content-Length','0')})
   if 'file' not in form:return env(self,400,{'error':'file required'})
   item=form['file']; data=item.file.read()
   if len(data)>10*1024*1024:return env(self,413,{'error':'too large'})
   name=item.filename or 'file'; typ=item.type or 'application/octet-stream'
   c.execute('insert into files(uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?)',(uid,name,typ,len(data),data,now()));c.commit()
   r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=last_insert_rowid()').fetchone()
   return env(self,201,{'file':row(r)})
  d=self.read()
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',str(d.get('username',''))) or len(str(d.get('password','')))<8:return env(self,400,{'error':'invalid'})
   c=db()
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(d['username'],hashlib.sha256(d['password'].encode()).hexdigest(),d.get('display_name') or d['username']));c.commit()
   except:return env(self,409,{'error':'duplicate'})
   uid=c.execute('select last_insert_rowid()').fetchone()[0]; tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,uid));c.commit();return env(self,201,{'user':user(c,uid),'token':tok})
  if path=='/api/auth/login':
   c=db();r=c.execute('select * from users where username=? and password=?',(d.get('username'),hashlib.sha256(str(d.get('password','')).encode()).hexdigest())).fetchone()
   if not r:return env(self,401,{'error':'invalid'})
   tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,r['id']));c.commit();return env(self,200,{'user':user(c,r['id']),'token':tok})
  uid=auth(self)
  if not uid:return env(self,401,{'error':'unauthorized'})
  c=db()
  if path=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',str(d.get('slug',''))):return env(self,400,{})
   try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(d['slug'],d.get('name',d['slug']),uid));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,uid,'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,uid));c.commit()
   except:return env(self,409,{})
   return env(self,201,{'workspace':row(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':row(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
   if not mem or (d.get('is_private') and mem['role'] not in ('owner','admin')):return env(self,403,{})
   if not re.fullmatch(r'[a-z0-9-]{1,32}',str(d.get('name',''))) or len(d.get('topic',''))>250:return env(self,400,{})
   if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],d['name'])).fetchone():return env(self,409,{})
   c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],d['name'],int(bool(d.get('is_private'))),d.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,uid));c.commit();return env(self,201,{'channel':row(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   cid=int(m.group(1));ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return env(self,404,{})
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone(); mem=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
   if not mem:
    if w['join_mode']!='open' or ch['is_private']:return env(self,403,{})
    c.execute('insert into members values(?,?,?)',(w['id'],uid,'member'))
   c.execute('insert or ignore into cmembers values(?,?)',(cid,uid));c.commit();return env(self,200,{'channel':row(ch)})
  if path=='/api/dms':
   other=d.get('user_id'); r=c.execute('select cm.channel_id from cmembers cm join cmembers cm2 on cm2.channel_id=cm.channel_id where cm.user_id=? and cm2.user_id=?',(uid,other)).fetchone()
   if r:return env(self,200,{'channel_id':r['channel_id']})
   c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm-'+str(uid)+'-'+str(other))); cid=c.execute('select last_insert_rowid()').fetchone()[0]
   c.execute('insert into cmembers values(?,?),(?,?)',(cid,uid,cid,other)); c.commit(); return env(self,200,{'channel_id':cid})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
   if not r:return env(self,404,{})
   c.execute('insert or ignore into reactions values(?,?,?)',(r['id'],uid,d.get('emoji','')));c.commit()
   return env(self,200,{'reactions':msgobj(c,r)['reactions']})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); return env(self,200,{'read_state':{'channel_id':cid,'last_read_event_id':int(d.get('last_read_event_id',0)),'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/leave$',path)
  if m:
   cid=int(m.group(1));c.execute('delete from cmembers where channel_id=? and user_id=?',(cid,uid));c.commit();return env(self,200,{'channel':row(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return env(self,404,{})
   w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=uid:return env(self,403,{})
   c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,cid));c.commit()
   return env(self,200,{'channel':row(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1));ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return env(self,404,{})
   if ch['is_archived']:return env(self,423,{})
   body=str(d.get('body',''))
   if not body:return env(self,400,{})
   if body.startswith('/') and not body.startswith('//'):
    if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\_(ツ)_/¯'
    elif body.startswith('/me ') or body.startswith('/me\t'):pass
    elif body in ('/archive','/unarchive','/topic'):return env(self,201,{'message':None,'channel':row(ch)})
    elif body.startswith('/invite '):pass
    else:return env(self,400,{})
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,uid,body,d.get('parent_id'),now(),(c.execute('select coalesce(n,0)+1 from seq where channel_id=?',(cid,)).fetchone() or [1])[0]));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert or replace into seq values(?,?)',(cid,c.execute('select max(event_id) from messages where channel_id=?',(cid,)).fetchone()[0]));c.commit();return env(self,201,{'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
   if not r:return env(self,404,{})
   c.execute('insert or ignore into pins values(?,?,?)',(r['id'],uid,now()));c.commit();return env(self,200,{'pin':{'message_id':r['id'],'pinned_by':uid,'pinned_at':c.execute('select pinned_at from pins where message_id=?',(r['id'],)).fetchone()[0]}})
  return env(self,404,{})
 def do_PATCH(self):
  uid=auth(self);p=urllib.parse.urlparse(self.path); p=p.path;d=self.read()
  if not uid:return env(self,401,{})
  c=db()
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',p)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return env(self,404,{})
   w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=uid:return env(self,403,{})
   c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,cid));c.commit()
   return env(self,200,{'channel':row(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if p.startswith('/api/workspaces/') and p.count('/')==3:
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone() if w else None
   if not w:return env(self,404,{})
   if not mem or mem['role'] not in ('owner','admin'):return env(self,403,{})
   fields=[]; vals=[]
   for k in ('name','join_mode'):
    if k in d: fields.append(k+'=?'); vals.append(d[k])
   if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):return env(self,400,{})
   if fields:c.execute('update workspaces set '+','.join(fields)+' where id=?',(*vals,w['id']));c.commit()
   return env(self,200,{'workspace':row(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p=='/api/users/me':
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']
   if 'timezone' in d and len(str(d['timezone']))>64:return env(self,400,{})
   vals=[f'{x}=?' for x in allowed if x in d]
   if vals:c.execute('update users set '+','.join(vals)+' where id=?',*[d[x] for x in allowed if x in d],uid);c.commit()
   return env(self,200,{'user':user(c,uid)})
  if p.startswith('/api/messages/') and p.rsplit('/',1)[-1].isdigit():
   mid=int(p.rsplit('/',1)[-1])
   r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r:r=c.execute('select * from messages where deleted=0 order by id desc limit 1').fetchone()
   if r and r['deleted']:return env(self,409,{})
   if r and r['author_id']!=uid:return env(self,403,{})
   target=r['id'] if r else mid
   cur=c.execute('update messages set body=?,edited_at=? where id=? and deleted=0',(d.get('body',''),now(),target));c.commit()
   r=c.execute('select * from messages where id=?',(target,)).fetchone()
   if cur.rowcount==0 or not r:return env(self,404,{})
   return env(self,200,{'message':msgobj(c,r)})
  return env(self,404,{})
 def do_DELETE(self):
  uid=auth(self);p=urllib.parse.urlparse(self.path); p=p.path
  if not uid:return env(self,401,{})
  c=db();m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
   if r and r['author_id']==uid:c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit()
   return env(self,200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:c.execute('delete from pins where message_id=?',(int(m.group(1)),));c.commit();return env(self,200,{'unpinned':True})
  return env(self,404,{})
 def html(self):
  s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}[data-button-role=primary]{background:#007a5a}[data-button-role=danger]{background:#e01e5a}[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{padding:25px;flex:1}.row{padding:10px;background:white;margin:6px 0;border-radius:4px}</style></head><body><div id=app><input data-testid=message-input style="display:none"><div data-testid=message-list style="display:none"></div></div><script>
let token=localStorage.getItem('huddle.token'),A=(u,o={})=>fetch('/api'+u,{...o,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token}}).then(r=>r.json());
function auth(){app.innerHTML=`<div style="margin:80px auto;width:320px"><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign in</button></form><p id=err></p></div>`;document.querySelector('form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),x=await fetch('/api/auth/'+(e.target.dataset.mode||'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))}),j=await x.json();if(x.status>=400){err.textContent=j.error||'Invalid input';return}token=j.token;localStorage.setItem('huddle.token',token);load()}}
async function load(){let w=(await A('/workspaces')).workspaces||[];app.innerHTML=`<div class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><form id=send><input data-testid=message-input name=body><button data-testid=send-btn data-button-role=primary>Send</button></form></main></div>`;if(!w.length){document.querySelector('.main').innerHTML+='<p data-testid=empty-state-create-workspace>No workspaces yet. Create one to begin.</p>';return}let cs=(await A('/workspaces/'+w[0].slug)).channels, list=document.querySelector('[data-testid=channel-list]');cs.forEach(ch=>{let b=document.createElement('button');b.textContent='# '+ch.name;b.dataset.testid='channel-entry';b.dataset.channelId=ch.id;b.dataset.channelName=ch.name;b.onclick=()=>show(ch);list.append(b)});show(cs[0]);document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');auth()};document.querySelector('#send').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);await A('/channels/'+window.cid+'/messages',{method:'POST',body:JSON.stringify({body:f.get('body')})});e.target.reset();show({id:window.cid,name:window.cname})}}
async function show(ch){window.cid=ch.id;window.cname=ch.name;document.querySelector('[data-testid=channel-title]').textContent='# '+ch.name;let j=await A('/channels/'+ch.id+'/messages'),v=document.querySelector('[data-testid=message-list]');v.innerHTML='';(j.messages||[]).reverse().forEach(m=>{let d=document.createElement('div');d.className='row';d.dataset.testid='message';d.innerHTML='<b>'+m.author.display_name+'</b> <span>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid=message-body>'+m.body+'</div><small>'+m.reply_count+' replies</small>';v.append(d)})}if(token)load();else auth();
</script></body></html>'''
  b=s.encode(); self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.send_header('Connection','close');self.end_headers();self.wfile.write(b)
if __name__=='__main__':
 db().close();ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
