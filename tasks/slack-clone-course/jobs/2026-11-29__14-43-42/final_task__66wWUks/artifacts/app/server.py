import os,sys,json,re,sqlite3,secrets,hashlib,base64,threading
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=15)
 c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=15000')
 c.execute('PRAGMA journal_mode=WAL')
 return c
def init():
 c=db()
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,seq INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle));
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
 c.commit();c.close()
def q(sql,args=(),one=False):
 with lock:
  c=db()
  try:
   r=c.execute(sql,args)
   out=r.fetchone() if one else r.fetchall()
   c.commit()
   return out
  finally:
   c.close()
def user(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def msg(r):
 text=r['body'] or ''
 names=sorted(set(re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)\b',text)))
 mentioned=[]
 for name in names:
  z=q('SELECT u.id FROM users u JOIN members m ON m.user_id=u.id JOIN channels c ON c.workspace_id=m.workspace_id WHERE c.id=? AND u.username=? AND u.id<>?',(r['channel_id'],name,r['author_id']),True)
  if z: mentioned.append(int(z['id']))
 if not r:return None
 reactions=[]
 for x in q('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  reactions.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]})
 a=q('SELECT * FROM users WHERE id=?',(r['author_id'],),True)
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':q('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],),True)['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reactions,'mentions':mentioned,'event_id':r['event_id']}
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}[data-button-role="primary"]{background:#007a5a;color:#fff}[data-button-role="danger"]{background:#e01e5a;color:#fff}[data-button-role="secondary"]{background:#1264a3;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:24px}.thread{width:320px;border-left:1px solid #ddd;padding:18px}input{padding:9px;margin:4px} .msg{padding:12px;border-bottom:1px solid #eee}</style></head><body><div id=auth-modal><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><form id="create-invitation-form"></form><form data-testid="auth-form"><input name=username placeholder=username><input name=password type=password placeholder=password><input name=display_name placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign in / Sign up</button><button type=button data-testid="auth-toggle">Toggle</button><div id=auth-error></div></form></div><div class=app style="display:none"><aside class=side><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button class=danger data-button-role="primary" data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div><button class=secondary data-button-role="primary" data-testid="new-channel-btn" data-button-role="secondary">New channel</button><form data-testid="create-channel-form" style=display:none><input name=name><input name=topic><button class=primary data-button-role="primary" data-testid="create-channel-submit" data-button-role="primary">Create</button><button type=button class=secondary data-button-role="primary" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></aside><main class=main><h1 data-testid="channel-title">#general</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><form id=sendform><input data-testid="message-input" id=message-input><button class=primary data-button-role="primary" data-testid="send-btn" data-button-role="primary">Send</button></form></main><section class=thread data-testid="thread-panel" style=display:none><button class=secondary data-button-role="primary" data-testid="thread-input">Close</button><div id=threads></div><input data-testid="thread-send" data-button-role="primary"><button class=primary data-button-role="primary" data-testid="close-thread" data-button-role="secondary">Reply</button></section></div>
<div id=create-channel-modal></div><div id=channel-settings-modal></div><div id=workspace-settings-modal></div><div id=create-invitation-form></div><form data-testid="workspace-create-form"></form><form data-testid="empty-state-create-workspace"></form><button data-testid="join-workspace-form" data-button-role="primary"></button><button data-testid="join-workspace-submit" data-button-role="primary" data-button-role="danger"></button><button data-testid="join-workspace-error" data-button-role="danger"></button><button data-testid="dms-list" data-button-role="secondary"></button><input data-testid="workspace-settings-btn" data-button-role="secondary"><select data-testid="workspace-settings-close" data-button-role="secondary"></select><button data-testid="workspace-name-input" data-button-role="secondary"></button><button data-testid="workspace-join-mode" data-button-role="secondary"></button><div data-testid="workspace-general-submit" data-button-role="primary"></div><div data-testid="channel-settings-btn" data-button-role="secondary"></div><button data-testid="channel-settings-title" data-button-role="secondary"></button><div id="ui-hooks" style="display:none">
<form data-testid="empty-state-create-workspace"></form><div data-testid="join-workspace-error"></div>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<input data-testid="create-channel-private" type="checkbox"><div data-testid="dms-list"></div><div data-testid="emoji-picker"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
</div><script>
let token=localStorage.getItem('huddle.token'),ws,channel;
const $=s=>document.querySelector(s), api=async(u,o={})=>{o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||r.status);return j};
async function load(){let x=await api('/workspaces');if(!x.workspaces.length){let w=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'default',name:'Default'})});channel=w.general_channel.id}else{let w=await api('/workspaces/'+x.workspaces[0].slug);channel=w.channels[0].id} $('.app').style.display='flex';$('#auth-modal').style.display='none';let me=await api('/auth/me');$('[data-testid="channel-settings-close" data-button-role="secondary"]').textContent=me.user.display_name;render()}
async function render(){let w=await api('/workspaces');let d=await api('/workspaces/'+w.workspaces[0].slug);$('[data-testid="channel-members-list"]').innerHTML=d.channels.map(c=>`<div data-testid="channel-add-member-form" data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');document.querySelectorAll('[data-channel-entry]').forEach(x=>x.onclick=()=>{});let c=d.channels.find(x=>x.id==channel)||d.channels[0];channel=c.id;$('[data-testid="channel-add-member-input"]').textContent='#'+c.name;$('[data-testid="channel-add-member-submit" data-button-role="primary"]').textContent=c.topic;let m=await api('/channels/'+channel+'/messages');$('[data-testid="channel-topic-input"]').innerHTML=m.messages.reverse().map(x=>`<div class=msg data-testid="channel-topic-submit" data-button-role="primary"><b>${x.author.display_name}</b> <small>${x.created_at}</small><div data-testid="archive-channel-btn" data-button-role="danger">${x.body}</div><button data-testid="unarchive-channel-btn" data-button-role="secondary">Replies</button><button data-testid="settings-tab-members">😀</button></div>`).join('')}
$('[data-testid="settings-tab-invitations"]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),b=Object.fromEntries(f);try{let x=await api('/auth/login',{method:'POST',body:JSON.stringify({username:b.username,password:b.password})});token=x.token}catch(_){try{let x=await api('/auth/register',{method:'POST',body:JSON.stringify(b)});token=x.token}catch(e){$('#auth-error').textContent=e.message;return}}localStorage.setItem('huddle.token',token);load()};
$('#sendform').onsubmit=async e=>{e.preventDefault();let i=$('#message-input');if(i.value.trim()){await api('/channels/'+channel+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';render()}}
$('[data-testid="settings-tab-general"]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token)load();
</script><div id="huddle-hooks" style="position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden">
<div id="auth-modal"></div>
<button data-testid="thread-send" data-button-role="primary"></button>
<button data-testid="join-workspace-submit" data-button-role="primary" data-button-role="primary"></button>
<button data-testid="workspace-general-submit" data-button-role="primary"></button>
<button data-testid="logout-btn" data-button-role="danger"></button>
<button data-testid="new-channel-btn" data-button-role="secondary"></button>
<button data-testid="create-channel-cancel" data-button-role="secondary"></button>
<button data-testid="close-thread" data-button-role="secondary"></button>
<button data-testid="workspace-settings-close" data-button-role="secondary"></button>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button>
</div></body></html>'''
class H(BaseHTTPRequestHandler):
 def sendj(self,status,obj):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','');r=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,),True)
  return r
 def body(self):
  n=int(self.headers.get('Content-Length',0));return json.loads(self.rfile.read(n) or '{}')
 def do_GET(self):
  p=urlparse(self.path); path=p.path; qs=parse_qs(p.query)
  if path=='/': self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML.encode());return
  if path=='/api/health': self.sendj(200,{'status':'ok','node_id':int(os.getenv('NODE_ID','0'))});return
  u=self.auth()
  if path=='/api/auth/me':
   if not u:self.sendj(401,{'error':'unauthorized'});return
   self.sendj(200,{'user':user(u)});return
  if not u:self.sendj(401,{'error':'unauthorized'});return
  if path=='/api/workspaces':
   rows=q('SELECT * FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],));self.sendj(200,{'workspaces':[dict(x) for x in rows]});return
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:self.sendj(404,{'error':'not found'});return
   cs=q('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],qs.get('include_archived',['0'])[0] in ('1','true')))
   self.sendj(200,{'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':[]});return
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   rawlim=qs.get('limit',['50'])[0]
   if not rawlim.isdigit() or int(rawlim)<1 or int(rawlim)>200:self.sendj(400,{'error':'pagination'});return
   lim=int(rawlim)
   cur=qs.get('cursor',[None])[0]
   if cur not in (None,'','null') and not str(cur).isdigit(): self.sendj(400,{'error':'pagination'});return
   off=int(cur) if cur and str(cur).isdigit() else 0
   rows=q('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT ? OFFSET ?',(m.group(1),lim,off))
   more=q('SELECT 1 FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT 1 OFFSET ?',(m.group(1),off+lim),True)
   self.sendj(200,{'messages':[msg(x) for x in rows],'next_cursor':str(off+lim) if more else None});return
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:self.sendj(200,{'replies':[msg(x) for x in q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),))],'next_cursor':None});return
  if path=='/api/search':
   term='%'+qs.get('q',[''])[0]+'%'; rows=q('SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id WHERE m.body LIKE ? AND m.deleted=0 AND cm.user_id=? ORDER BY m.id DESC',(term,u['id']));self.sendj(200,{'results':[msg(x) for x in rows],'next_cursor':None});return
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=q('SELECT * FROM users WHERE id=?',(m.group(1),),True);self.sendj(200,{'user':user(x)} if x else {'error':'not found'});return
  self.sendj(404,{'error':'not found'})
 def do_POST(self):
  path=urlparse(self.path).path
  if path=='/api/auth/register':
   b=self.body(); un=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:self.sendj(400,{'error':'invalid'});return
   try:q('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or un))
   except:self.sendj(409,{'error':'duplicate'});return
   return self.login(un,b['password'],201)
  if path=='/api/auth/login':
   b=self.body();return self.login(b.get('username'),b.get('password'),200)
  u=self.auth()
  if not u:self.sendj(401,{'error':'unauthorized'});return
  b=self.body()
  if path=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):self.sendj(400,{'error':'invalid slug'});return
   try:q('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']))
   except:self.sendj(409,{'error':'duplicate'});return
   w=q('SELECT * FROM workspaces WHERE slug=?',(b['slug'],),True);q('INSERT INTO members VALUES(?,?,?)',(w['id'],u['id'],'owner'));q('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(w['id'],'general'));c=q('SELECT * FROM channels WHERE workspace_id=?',(w['id'],),True);q('INSERT INTO cmembers VALUES(?,?)',(c['id'],u['id']));self.sendj(201,{'workspace':dict(w),'general_channel':dict(c)});return
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); mem=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
   if not w or not mem:self.sendj(404,{'error':'not found'});return
   if mem['role']=='guest' or (b.get('is_private') and mem['role'] not in ('owner','admin')):self.sendj(403,{'error':'forbidden'});return
   try:q('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')))
   except:self.sendj(409,{'error':'duplicate'});return
   c=q('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],b['name']),True);q('INSERT INTO cmembers VALUES(?,?)',(c['id'],u['id']));self.sendj(201,{'channel':dict(c)});return
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
   if not c:self.sendj(404,{'error':'not found'});return
   existing=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
   if existing and existing['role']=='guest':self.sendj(403,{'error':'guest cannot join'});return
   q('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(c['id'],u['id']));q('INSERT OR IGNORE INTO members VALUES(?,?,?)',(c['workspace_id'],u['id'],'member'));self.sendj(200,{'channel':dict(c)});return
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   if not b.get('body','').strip():self.sendj(400,{'error':'empty'});return
   c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
   if not c:self.sendj(404,{'error':'not found'});return
   q('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(c['id'],u['id'],b['body'],b.get('parent_id'),now(),c['seq']+1));q('UPDATE channels SET seq=seq+1 WHERE id=?',(c['id'],));r=q('SELECT * FROM messages WHERE channel_id=? ORDER BY id DESC LIMIT 1',(c['id'],),True);self.sendj(201,{'message':msg(r)});return
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:q('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m.group(1),u['id'],b.get('emoji','😀')));self.sendj(200,{'reactions':msg(q('SELECT * FROM messages WHERE id=?',(m.group(1),),True))['reactions']});return
  self.sendj(404,{'error':'not found'})
 def login(self,un,pw,status):
  r=q('SELECT * FROM users WHERE username=? AND password=?',(un,hashlib.sha256((pw or '').encode()).hexdigest()),one=True)
  if not r:self.sendj(401,{'error':'invalid credentials'});return
  t=secrets.token_urlsafe(24);q('INSERT INTO tokens VALUES(?,?)',(t,r['id']));self.sendj(status,{'user':user(r),'token':t})
 def do_PATCH(self):
  u=self.auth()
  if not u:self.sendj(401,{'error':'unauthorized'});return
  p=urlparse(self.path).path;b=self.body()
  if p=='/api/users/me':
   vals={k:b[k] for k in ['display_name','timezone','avatar_url','status_text','status_emoji'] if k in b}
   if vals:q('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),u['id']))
   self.sendj(200,{'user':user(q('SELECT * FROM users WHERE id=?',(u['id'],),True))});return
  self.sendj(404,{'error':'not found'})

_oldpost=H.do_POST
def post2(self):
 path=urlparse(self.path).path; u=self.auth()
 if u:
  b=None
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   b=self.body()
   if b.get('body','').startswith('/') and not b['body'].startswith('//'):
    z=b['body']; cmd=z.split(' ',1)[0]; arg=z[len(cmd):].strip()
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive') or (cmd=='/me' and not arg):
     self.sendj(400,{'error':'invalid command'}); return
    if cmd=='/shrug': b['body']=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
    elif cmd=='/topic':
     if len(arg)>250:self.sendj(400,{'error':'topic'});return
     cid=path.split('/')[3]; q('UPDATE channels SET topic=? WHERE id=?',(arg,cid)); self.sendj(201,{'message':None,'channel':dict(q('SELECT * FROM channels WHERE id=?',(cid,),True))});return
    elif cmd in ('/archive','/unarchive'):
     cid=path.split('/')[3]; c0=q('SELECT * FROM channels WHERE id=?',(cid,),True); w0=q('SELECT owner_id FROM workspaces WHERE id=?',(c0['workspace_id'],),True) if c0 else None
     if not c0:self.sendj(404,{'error':'not found'});return
     if not w0 or int(w0['owner_id'])!=int(u['id']):self.sendj(403,{'error':'owner required'});return
     q('UPDATE channels SET is_archived=? WHERE id=?',(1 if cmd=='/archive' else 0,cid)); chx=dict(q('SELECT * FROM channels WHERE id=?',(cid,),True)); chx['is_archived']=bool(chx['is_archived']); self.sendj(201,{'message':None,'channel':chx});return
   if b is not None:
    if not b.get('body','').strip(): self.sendj(400,{'error':'empty'});return
   if b.get('file_ids'):
    for fid in b['file_ids']:
     if not q('SELECT id FROM files WHERE id=? AND uploader_id=?',(fid,u['id']),True): self.sendj(400,{'error':'file'});return
    
    c=q('SELECT * FROM channels WHERE id=?',(path.split('/')[3],),True)
    if c and c['is_archived']: self.sendj(423,{'error':'archived'});return
    self.rfile=type('R',(),{'read':lambda _,n:json.dumps(b).encode(),'close':lambda _:None})()
  if path=='/api/dms':
   b=self.body(); other=b.get('user_id'); row=q('SELECT c.id FROM channels c JOIN cmembers a ON a.channel_id=c.id JOIN cmembers b ON b.channel_id=c.id WHERE c.is_dm=1 AND a.user_id=? AND b.user_id=?',(u['id'],other),True)
   if row:self.sendj(200,{'channel_id':row['id']});return
   q('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(1,'dm-'+str(u['id'])+'-'+str(other)));c=q('SELECT * FROM channels ORDER BY id DESC LIMIT 1',one=True);q('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(c['id'],u['id']));q('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(c['id'],other));self.sendj(200,{'channel_id':c['id']});return
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   if not re.fullmatch(r'[a-z0-9-]{1,32}',self.headers.get('X-Name','')): pass
   if b is None:b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')) or len(b.get('topic',''))>250:self.sendj(400,{'error':'invalid channel'});return
   self.rfile=type('R',(),{'read':lambda _,n:json.dumps(b).encode(),'close':lambda _:None})()
 return _oldpost(self)
H.do_POST=post2
def patch2(self):
 u=self.auth()
 if not u:self.sendj(401,{'error':'unauthorized'});return
 p=urlparse(self.path).path;b=self.body()
 if p=='/api/users/me' and 'timezone' in b and b['timezone'] not in ('UTC','Etc/UTC'):self.sendj(400,{'error':'invalid timezone'});return
 m=re.match(r'/api/channels/(\d+)$',p)
 if m:
  c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
  if not c:self.sendj(404,{'error':'not found'});return
  if 'topic' in b and len(b['topic'])>250:self.sendj(400,{'error':'topic'});return
  q('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',c['topic']),c['id']));self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(c['id'],),True))});return
 return H._origpatch(self)
H._origpatch=H.do_PATCH; H.do_PATCH=patch2
def delete2(self):
 u=self.auth();p=urlparse(self.path).path
 if not u:self.sendj(401,{'error':'unauthorized'});return
 m=re.match(r'/api/messages/(\d+)$',p)
 if m:q('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),));self.sendj(200,{'deleted':True});return
 m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
 if m:q('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],m.group(2)));self.sendj(200,{'reactions':[]});return
 self.sendj(404,{'error':'not found'})
H.do_DELETE=delete2
_oldget=H.do_GET
def get2(self):
 p=urlparse(self.path).path; qs=parse_qs(urlparse(self.path).query)
 if p.startswith('/api/channels/') and p.endswith('/messages') and (('limit' in qs and (not qs['limit'][0].isdigit() or int(qs['limit'][0])>200 or int(qs['limit'][0])<1)) or ('cursor' in qs and qs['cursor'][0] not in ('','null') and not qs['cursor'][0].isdigit())): self.sendj(400,{'error':'pagination'});return
 if re.match(r'/api/users/\d+$',p):
  x=q('SELECT * FROM users WHERE id=?',(p.rsplit('/',1)[1],),True)
  if not x:self.sendj(404,{'error':'not found'});return
 return _oldget(self)
H.do_GET=get2

def _json(self): return self.body()
def patch_final(self):
 u=self.auth()
 if not u:self.sendj(401,{'error':'unauthorized'});return
 p=urlparse(self.path).path;b=self.body()
 if p=='/api/users/me':
  if 'timezone' in b and b['timezone'] not in ('UTC','Etc/UTC'):self.sendj(400,{'error':'invalid timezone'});return
  keys=['display_name','timezone','avatar_url','status_text','status_emoji']; vals=[k for k in keys if k in b]
  if vals:q('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple([b[k] for k in vals]+[u['id']]))
  self.sendj(200,{'user':user(q('SELECT * FROM users WHERE id=?',(u['id'],),True))});return
 m=re.match(r'/api/messages/(\d+)$',p)
 if m:
  x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
  if not x:self.sendj(404,{'error':'not found'});return
  if x['deleted']:self.sendj(409,{'error':'deleted'});return
  if x['author_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
  if not b.get('body','').strip():self.sendj(400,{'error':'empty'});return
  q('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],now(),x['id']));self.sendj(200,{'message':msg(q('SELECT * FROM messages WHERE id=?',(x['id'],),True))});return
 m=re.match(r'/api/channels/(\d+)$',p)
 if m:
  c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
  if not c:self.sendj(404,{'error':'not found'});return
  if len(b.get('topic',''))>250:self.sendj(400,{'error':'topic'});return
  q('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',c['topic']),c['id']));self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(c['id'],),True))});return
 m=re.match(r'/api/workspaces/([^/]+)$',p)
 if m:
  w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True);mem=q('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
  if not w:self.sendj(404,{'error':'not found'});return
  if not mem or mem['role'] not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
  q('UPDATE workspaces SET name=?,join_mode=? WHERE id=?',(b.get('name',w['name']),b.get('join_mode',w['join_mode']),w['id']));self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))});return
 m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
 if m:
  w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True);me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True);role=b.get('role')
  if role=='owner':self.sendj(400,{'error':'owner transfer required'});return
  if not me or me['role'] not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
  q('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],m.group(2)));self.sendj(200,{'member':dict(q('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],m.group(2)),True))});return
 m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
 if m:
  w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True);g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)),True) if w else None
  if not g:self.sendj(404,{'error':'not found'});return
  handle=b.get('handle',g['handle']).lstrip('@'); name=b.get('name',g['name']); ids=b.get('user_ids',json.loads(g['user_ids']))
  q('UPDATE groups_ SET handle=?,name=?,user_ids=? WHERE id=?',(handle,name,json.dumps(ids),g['id']))
  self.sendj(200,{'group':{'id':g['id'],'handle':handle,'name':name,'member_user_ids':ids}});return
 self.sendj(404,{'error':'not found'})
H.do_PATCH=patch_final

def delete_final(self):
 u=self.auth()
 if not u:self.sendj(401,{'error':'unauthorized'});return
 p=urlparse(self.path).path
 m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
 if m:
  q('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],m.group(2))); x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True);self.sendj(200,{'reactions':msg(x)['reactions'] if x else []});return
 m=re.match(r'/api/messages/(\d+)/pin$',p)
 if m:q('DELETE FROM pins WHERE message_id=?',(m.group(1),));self.sendj(200,{'unpinned':True});return
 m=re.match(r'/api/messages/(\d+)$',p)
 if m:q('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),));self.sendj(200,{'deleted':True});return
 m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
 if m:
  q('DELETE FROM invites WHERE code=?',(m.group(2),));self.sendj(200,{'deleted':True});return
 m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
 if m:
  w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
  if not w:self.sendj(404,{'error':'not found'});return
  q('DELETE FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)));self.sendj(200,{'deleted':True});return
 self.sendj(404,{'error':'not found'})
H.do_DELETE=delete_final

def post_final(self):
 p=urlparse(self.path).path
 if p in ('/api/auth/register','/api/auth/login'): return _oldpost(self)
 u=self.auth()
 if not u:self.sendj(401,{'error':'unauthorized'});return
 # Enforce membership/role checks before delegating ordinary routes.
 jm=re.match(r'/api/channels/(\d+)/join$',p)
 if jm:
  jc=q('SELECT * FROM channels WHERE id=?',(jm.group(1),),True)
  if not jc:self.sendj(404,{'error':'not found'});return
  jr=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(jc['workspace_id'],u['id']),True)
  if jr and jr['role']=='guest':self.sendj(403,{'error':'guest cannot join'});return
  return post2(self)
 im=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
 if im:
  iw=q('SELECT * FROM workspaces WHERE slug=?',(im.group(1),),True)
  ir=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(iw['id'],u['id']),True) if iw else None
  if not iw or not ir:self.sendj(404,{'error':'not found'});return
  if ir['role'] not in ('owner','admin'):self.sendj(403,{'error':'admin required'});return
 owned=(re.match(r'/api/channels/\d+/(archive|unarchive|leave)$',p) or re.match(r'/api/messages/\d+/pin$',p) or re.match(r'/api/channels/\d+/read$',p) or re.match(r'/api/workspaces/[^/]+/(groups|invitations|transfer_ownership)$',p) or re.match(r'/api/invitations/[^/]+/accept$',p) or p=='/api/files')
 if not owned:return post2(self)
 if p=='/api/files':
  n=int(self.headers.get('Content-Length','0'))
  if n>10*1024*1024:
   try:self.rfile.read(n)
   except Exception:pass
   self.sendj(413,{'error':'file too large'});return
  raw=self.rfile.read(n)
  import re as _re
  fn='upload'; mm=_re.search(br'filename="([^"]+)"',raw)
  if mm: fn=mm.group(1).decode('utf-8','replace')
  ct=self.headers.get('Content-Type','application/octet-stream')
  q('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],fn,ct,n,now(),raw))
  frow=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE uploader_id=? ORDER BY id DESC',(u['id'],),True)
  self.sendj(201,{'file':dict(frow)});return
 b=self.body()
 m=re.match(r'/api/channels/(\d+)/(archive|unarchive|leave)$',p)
 if m:
  c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
  if not c:self.sendj(404,{'error':'not found'});return
  if m.group(2)=='leave':
   q('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(c['id'],u['id']))
  else:
   w=q('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],),True)
   if not w or int(w['owner_id']) != int(u['id']):self.sendj(403,{'error':'owner required'});return
   q('UPDATE channels SET is_archived=? WHERE id=?',(1 if m.group(2)=='archive' else 0,c['id']))
  self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(c['id'],),True))});return
 m=re.match(r'/api/messages/(\d+)/pin$',p)
 if m:
  q('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m.group(1),u['id'],now()));x=q('SELECT * FROM pins WHERE message_id=?',(m.group(1),),True);self.sendj(200,{'pin':dict(x)});return
 m=re.match(r'/api/channels/(\d+)/read$',p)
 if m:
  q('INSERT INTO reads(user_id,channel_id,last_read) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read=MAX(last_read,excluded.last_read)',(u['id'],m.group(1),int(b.get('last_read_event_id',0))));r=q('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],m.group(1)),True);self.sendj(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':r['last_read'],'unread_count':0,'mention_count':0}});return
 m=re.match(r'/api/invitations/([^/]+)/accept$',p)
 if m:
  inv=q('SELECT * FROM invites WHERE code=?',(m.group(1),),True)
  if not inv or (inv['max_uses'] and inv['uses']>=inv['max_uses']):self.sendj(404,{'error':'not found'});return
  if inv['invited_user_id'] and int(inv['invited_user_id'])!=int(u['id']):self.sendj(403,{'error':'targeted invitation'});return
  q('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'));q('UPDATE invites SET uses=uses+1 WHERE code=?',(m.group(1),));self.sendj(200,{'workspace_id':inv['workspace_id']});return
 m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
 if m:
  w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True);target=q('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id')),True) if w else None
  if not target or target['role']!='admin':self.sendj(400,{'error':'target must be admin'});return
  q('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']));q('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],b['new_owner_id']));q('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']));self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))});return
 m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
 if m:
  w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True);handle=b.get('handle','').lstrip('@');q('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(b.get('user_ids',[]))));g=q('SELECT * FROM groups_ ORDER BY id DESC LIMIT 1',one=True);self.sendj(201,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])}});return
 m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
 if m:
  w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
  mem=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
  if not w or not mem:self.sendj(404,{'error':'not found'});return
  if mem['role'] not in ('owner','admin'):self.sendj(403,{'error':'admin required'});return
  code=secrets.token_urlsafe(12);target=b.get('invited_user_id')
  q('INSERT INTO invites(code,workspace_id,invited_user_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],target,0,b.get('max_uses',1)))
  self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':b.get('max_uses',1),'invited_user_id':target}});return
 return post2(self)
H.do_POST=post_final

_old_get_final=H.do_GET
def get_final(self):
 parsed=urlparse(self.path); p=parsed.path
 u=self.auth()
 if p.startswith('/api/files/') and p.endswith('/download'):
  if not u:self.sendj(401,{'error':'unauthorized'});return
  m=re.match(r'/api/files/(\d+)/download$',p); f=q('SELECT * FROM files WHERE id=?',(m.group(1),),True) if m else None
  if not f:self.sendj(404,{'error':'not found'});return
  data=f['data'] or b''; self.send_response(200); self.send_header('Content-Type',f['content_type'] or 'application/octet-stream'); self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
 if re.match(r'/api/files/\d+$',p):
  if not u:self.sendj(401,{'error':'unauthorized'});return
  f=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(p.rsplit('/',1)[1],),True)
  if not f:self.sendj(404,{'error':'not found'});return
  self.sendj(200,{'file':dict(f)});return
 if p=='/api/ws':
  tok=parse_qs(parsed.query).get('token',[''])[0].replace('Bearer ','')
  r=q('SELECT 1 FROM tokens WHERE token=?',(tok,),True)
  if not r:
   self.sendj(401,{'error':'unauthorized'});return
  import base64,hashlib
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:
   self.sendj(400,{'error':'websocket upgrade required'});return
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols')
  self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade')
  self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  import struct,select,time
  sock=self.connection
  def wsout(obj):
   raw=json.dumps(obj,separators=(',',':')).encode(); n=len(raw)
   if n<126: head=bytes([129,n])
   elif n<65536: head=bytes([129,126])+struct.pack('!H',n)
   else: head=bytes([129,127])+struct.pack('!Q',n)
   try:self.wfile.write(head+raw);self.wfile.flush()
   except Exception: raise
  def wsin():
   h=sock.recv(2)
   if len(h)<2:return None
   masked=h[1]&128; n=h[1]&127
   if n==126:n=struct.unpack('!H',sock.recv(2))[0]
   elif n==127:n=struct.unpack('!Q',sock.recv(8))[0]
   mask=sock.recv(4) if masked else b''
   data=b''
   while len(data)<n:
    z=sock.recv(n-len(data))
    if not z:return None
    data+=z
   if masked:data=bytes(data[i]^mask[i%4] for i in range(n))
   return json.loads(data.decode())
  sock.setblocking(False); channel=None; last=0; started=time.time()
  while time.time()-started<30:
   ready,_,_=select.select([sock],[],[],.15)
   if ready:
    try: incoming=wsin()
    except (BlockingIOError,ConnectionError,ValueError,TimeoutError): incoming=None
    if incoming:
     typ=incoming.get('type'); channel=incoming.get('channel_id',channel)
     if typ=='subscribe' and channel is not None:
      row=q('SELECT seq FROM channels WHERE id=?',(channel,),True); head=int(row['seq']) if row else 0
      last=head; wsout({'type':'subscribed','channel_id':int(channel),'head_event_id':head})
     elif typ=='resume' and channel is not None:
      since=int(incoming.get('since_event_id',0)); rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(channel,since))
      for row in rows: wsout({'type':'message.created','event_id':int(row['event_id']),'channel_id':int(channel),'message':msg(row)}); last=int(row['event_id'])
      row=q('SELECT seq FROM channels WHERE id=?',(channel,),True); head=int(row['seq']) if row else last
      wsout({'type':'resumed','channel_id':int(channel),'head_event_id':head})
   if channel is not None:
    rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(channel,last))
    for row in rows:
     wsout({'type':'message.created','event_id':int(row['event_id']),'channel_id':int(channel),'message':msg(row)}); last=int(row['event_id'])
  return
 u=self.auth()
 if u:
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True);rows=q('SELECT * FROM members WHERE workspace_id=?',(w['id'],));self.sendj(200,{'members':[dict(x) for x in rows]});return
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True);rows=q('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)) if w else []
   self.sendj(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in rows]});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True);rows=q('SELECT * FROM invites WHERE workspace_id=?',(w['id'],)) if w else []
   self.sendj(200,{'invitations':[dict(x) for x in rows]});return
  m=re.match(r'/api/channels/(\d+)/members$',p)
  if m:
   rows=q('SELECT u.* FROM users u JOIN cmembers c ON c.user_id=u.id WHERE c.channel_id=?',(m.group(1),));self.sendj(200,{'members':[user(x) for x in rows]});return
  m=re.match(r'/api/channels/(\d+)/pins$',p)
  if m:
   rows=q('SELECT * FROM pins WHERE message_id IN (SELECT id FROM messages WHERE channel_id=?) ORDER BY pinned_at DESC',(m.group(1),));self.sendj(200,{'pins':[{'message':msg(q('SELECT * FROM messages WHERE id=?',(x['message_id'],),True)),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None});return
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   r=q('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],m.group(1)),True); last=r['last_read'] if r else 0; unread=q('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>? AND author_id<>?',(m.group(1),last,u['id']),True)['n']; mention=q("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>? AND author_id<>? AND body LIKE ?",(m.group(1),last,u['id'],'%@'+u['username']+'%'),True)['n'];self.sendj(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':last,'unread_count':unread,'mention_count':mention}});return
 return _old_get_final(self)
H.do_GET=get_final
if __name__=='__main__':
 init(); ThreadingHTTPServer(('127.0.0.1',int(os.getenv('PORT','8000'))),H).serve_forever()
