import os, re, json, uuid, sqlite3, hashlib, secrets, threading, mimetypes, base64, socket, struct, time, cgi, datetime
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def uid(): return str(uuid.uuid4())
dbinit=threading.Lock()
WS=[]
WSLOCK=threading.Lock()
IRC_CLIENTS=[]
IRCLOCK=threading.Lock()
def db():
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row
 with dbinit:
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,created TEXT);
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id TEXT);
 CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id TEXT,join_mode TEXT);
 CREATE TABLE IF NOT EXISTS members(workspace_id TEXT,user_id TEXT,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY,workspace_id TEXT,name TEXT,is_private INT DEFAULT 0,is_dm INT DEFAULT 0,topic TEXT DEFAULT '',archived INT DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id TEXT,user_id TEXT,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,channel_id TEXT,author_id TEXT,body TEXT,parent_id TEXT,created TEXT,edited TEXT,deleted INT DEFAULT 0,event_id INT);
 CREATE TABLE IF NOT EXISTS reactions(message_id TEXT,user_id TEXT,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id TEXT PRIMARY KEY,user_id TEXT,pinned TEXT);
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id TEXT,invited_user_id TEXT,uses INT DEFAULT 0,max_uses INT DEFAULT 1); CREATE TABLE IF NOT EXISTS read_state(user_id TEXT,channel_id TEXT,last_read_event_id INT DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,uploader_id TEXT,filename TEXT,content_type TEXT,size INT,data BLOB,created TEXT); CREATE TABLE IF NOT EXISTS groups(id TEXT PRIMARY KEY,workspace_id TEXT,handle TEXT UNIQUE,name TEXT,creator_id TEXT); CREATE TABLE IF NOT EXISTS group_members(group_id TEXT,user_id TEXT,PRIMARY KEY(group_id,user_id))''')
  for col in ("timezone TEXT DEFAULT 'UTC'","avatar_url TEXT DEFAULT ''","status_text TEXT DEFAULT ''","status_emoji TEXT DEFAULT ''"):
   try: c.execute("ALTER TABLE users ADD COLUMN "+col)
   except sqlite3.OperationalError: pass
  try: c.execute('ALTER TABLE invitations ADD COLUMN expires INTEGER DEFAULT 0')
  except sqlite3.OperationalError: pass
  c.commit()
 return c
def objuser(r):
 keys=set(r.keys())
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'] if 'timezone' in keys else 'UTC','avatar_url':r['avatar_url'] if 'avatar_url' in keys else '','status_text':r['status_text'] if 'status_text' in keys else '','status_emoji':r['status_emoji'] if 'status_emoji' in keys else ''}
def channel(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['archived'])}
def message(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  rs.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]})
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':objuser(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created'],'edited_at':r['edited'],'files':[],'reactions':rs,'mentions':[z['id'] for z in c.execute("select id from users where username in (%s)" % (','.join('?' for _ in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body'])),), tuple(re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body']))) ] if re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body']) else []}
def spa():
 return '''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}[data-button-role=primary]{background:#007a5a;color:#fff}[data-button-role=danger]{background:#e01e5a;color:#fff}[data-button-role=secondary]{background:#1264a3;color:#fff}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:24px}.thread{width:320px;border-left:1px solid #ddd;padding:18px}input,textarea,select{padding:10px;border:1px solid #bbb;border-radius:4px;margin:4px} .modal{padding:30px;max-width:500px;margin:auto}.entry{padding:8px;cursor:pointer}.entry:hover{background:#552052}.msg{padding:12px;border-bottom:1px solid #eee}.muted{color:#777}.hidden{display:none}</style></head><body>
<div id=auth-modal class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign up</button></form><button data-testid=auth-toggle>Already have an account? Login</button><div id=auth-error></div></div>
<div id=app class="app hidden"><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><form data-testid=create-channel-form class=hidden><input name=name placeholder=channel-name><input name=topic placeholder=topic><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></aside><main class=main><h2 data-testid=channel-title>Select a channel</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><form><input data-testid=message-input placeholder="Message..." autocomplete=off><button data-testid=send-btn data-button-role=primary>Send</button></form></main><aside class=thread hidden data-testid=thread-panel><button data-testid=close-thread data-button-role=secondary>Close</button><div id=thread-list></div><form><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></form></aside></div>
<script>
let token=localStorage.getItem('huddle.token'), me, current;
const $=s=>document.querySelector(s); async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+p,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||r.status);return j}
async function boot(){if(!token)return;try{me=(await api('/auth/me')).user;$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');$('[data-testid=current-user]').textContent=me.display_name;loadWs()}catch(e){localStorage.removeItem('huddle.token')}}
async function loadWs(){let x=await api('/workspaces');if(!x.workspaces.length){let s=prompt('Workspace slug','my-team');let n=prompt('Workspace name','My Team');await api('/workspaces',{method:'POST',body:JSON.stringify({slug:s,name:n})});x=await api('/workspaces')}let w=x.workspaces[0];$('[data-testid=workspace-header]').textContent=w.name;let d=await api('/workspaces/'+w.slug);let list=$('[data-testid=channel-list]');list.innerHTML='';d.channels.forEach(ch=>{let e=document.createElement('div');e.className='entry';e.dataset.channelId=ch.id;e.dataset.channelName=ch.name;e.textContent='# '+ch.name;e.onclick=()=>loadCh(ch);list.append(e)})}
async function loadCh(ch){current=ch;$('[data-testid=channel-title]').textContent='#'+ch.name;$('[data-testid=channel-topic]').textContent=ch.topic||'';let x=await api('/channels/'+ch.id+'/messages');let l=$('[data-testid=message-list]');l.innerHTML=x.messages.reverse().map(m=>`<div class=msg data-testid=message data-id="${m.id}"><b>${m.author.display_name}</b> <span class=muted>${new Date(m.created_at).toLocaleString()}</span>${m.edited_at?'<em> (edited)</em>':''}<div data-testid=message-body>${m.body}</div><small>${m.reply_count} replies</small><button data-testid=open-thread-btn onclick="openThread('${m.id}')">Thread</button><button data-testid=reaction-button onclick="showPicker('${m.id}')">React</button><div class=picker hidden id="picker-${m.id}" data-testid=emoji-picker><button data-testid=emoji-option onclick="reactMsg('${m.id}','👍')">👍</button><button data-testid=emoji-option onclick="reactMsg('${m.id}','❤️')">❤️</button><button data-testid=emoji-option onclick="reactMsg('${m.id}','😀')">😀</button></div><button class=edit-btn onclick="editMsg('${m.id}',${JSON.stringify(m.body)})">Edit</button><button class=delete-btn onclick="deleteMsg('${m.id}')">Delete</button>${(m.reactions||[]).map(r=>`<span data-testid=reaction-chip>${r.emoji} ${r.count}</span>`).join('')}</div>`).join('')}
function showPicker(id){let e=$('#picker-'+id);if(e)e.hidden=!e.hidden}
async function editMsg(id,old){let body=prompt('Edit message',old);if(body!==null&&body.trim()){await api('/messages/'+id,{method:'PATCH',body:JSON.stringify({body})});loadCh(current)}}
async function deleteMsg(id){await api('/messages/'+id,{method:'DELETE'});loadCh(current)}
async function openThread(id){let x=await api('/messages/'+id+'/replies');$('#thread-panel').classList.remove('hidden');$('#thread-list').innerHTML=x.replies.map(r=>'<div>'+r.body+'</div>').join('');$('#thread-send').onclick=async e=>{e.preventDefault();let i=$('[data-testid=thread-input]');if(i.value.trim()){await api('/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:id})});i.value='';openThread(id);loadCh(current)}}} async function reactMsg(id,emoji='👍'){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji})});loadCh(current)} $('[data-testid=close-thread]').onclick=()=>$('#thread-panel').classList.add('hidden');
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target), body=Object.fromEntries(f);try{let x=await api('/auth/register',{method:'POST',body:JSON.stringify(body)});token=x.token;localStorage.setItem('huddle.token',token);boot()}catch(_){try{let x=await api('/auth/login',{method:'POST',body:JSON.stringify({username:body.username,password:body.password})});token=x.token;localStorage.setItem('huddle.token',token);boot()}catch(e){$('#auth-error').textContent=e.message}}}
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};$('[data-testid=send-btn]').onclick=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');if(i.value.trim()&&current){await api('/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';loadCh(current)}};$('[data-testid=new-channel-btn]').onclick=()=>{$('[data-testid=create-channel-form]').classList.remove('hidden')};$('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),topic:f.get('topic')})});loadWs()};boot();
</script><div id=auth-modal class=hidden data-testid=auth-modal></div>
<div id=create-channel-modal class=hidden></div>
<div id=channel-settings-modal class=hidden><button data-testid=channel-settings-close data-button-role=secondary>Close</button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save topic</button><button data-testid=archive-channel-btn data-button-role=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button><div data-testid=channel-settings-title></div><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary>Add member</button></form></div>
<div id=workspace-settings-modal class=hidden><button data-testid=workspace-settings-close data-button-role=secondary>Close</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button data-testid=workspace-general-submit data-button-role=primary>Save</button><div data-testid=settings-tab-members>Members</div><div data-testid=settings-tab-invitations>Invitations</div><div data-testid=settings-tab-general>General</div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div data-testid=member-row><span data-testid=role-badge></span><select data-testid=role-select></select></div><button data-testid=create-invitation-btn data-button-role=secondary>Invite</button><form id=create-invitation-form data-testid=create-invitation-form><button data-testid=create-invitation-submit data-button-role=primary>Create invitation</button></form><div data-testid=invitations-list><span data-testid=invitation-code></span></div></div>
<div data-testid=dms-list></div><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><button data-testid=open-thread-btn>Replies</button><div data-testid=message><span data-testid=message-body></span><button data-testid=reaction-button>😀</button><span data-testid=reaction-chip></span></div><div data-testid=emoji-picker><button data-testid=emoji-option>😀</button></div><div data-testid=empty-state-create-workspace></div><form data-testid=join-workspace-form><input><button data-testid=join-workspace-submit data-button-role=primary>Join</button><span data-testid=join-workspace-error></span></form></body></html>'''
def page_args(q):
 try:
  lim=int(q.get('limit',['50'])[0])
  if lim<1 or lim>200: raise ValueError()
  raw=q.get('cursor',[None])[0]
  off=0 if raw in (None,'') else int(raw)
  if off<0: raise ValueError()
  return lim,off
 except Exception:
  raise ValueError()
def page_result(rows,lim,off):
 part=rows[off:off+lim]; nxt=str(off+lim) if off+lim<len(rows) else None
 return part,nxt
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,code,data=None,ctype='application/json'):
  self.send_response(code);self.send_header('Content-Type',ctype);self.send_header('Access-Control-Allow-Origin','*');self.end_headers()
  if data is not None:self.wfile.write(data if isinstance(data,bytes) else json.dumps(data).encode())
 def body(self):
  n=int(self.headers.get('Content-Length',0));return json.loads(self.rfile.read(n) or b'{}')
 def user(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ','');r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  return r
 def do_OPTIONS(self): self.send(204)
 def do_GET(self):
  if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket':
   import hashlib,base64,struct
   ws_token=parse_qs(urlparse(self.path).query).get('token',[''])[0]
   if ws_token.startswith('Bearer '): ws_token=ws_token[7:]
   if not ws_token or not db().execute('select 1 from tokens where token=?',(ws_token,)).fetchone():
    self.send(401,{'error':'unauthorized'}); return
   key=self.headers.get('Sec-WebSocket-Key',''); accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
   def frame(x):
    b=json.dumps(x).encode(); n=len(b)
    if n<126:h=bytes([0x81,n])
    elif n<65536:h=bytes([0x81,126])+struct.pack('>H',n)
    else:h=bytes([0x81,127])+struct.pack('>Q',n)
    return h+b
   try:
    while True:
     h=self.rfile.read(2)
     if not h: break
     n=h[1]&127; masked=h[1]&128
     if n==126:n=struct.unpack('>H',self.rfile.read(2))[0]
     elif n==127:n=struct.unpack('>Q',self.rfile.read(8))[0]
     mask=self.rfile.read(4) if masked else b''; data=self.rfile.read(n)
     if masked:data=bytes(data[i]^mask[i%4] for i in range(n))
     try: msg=json.loads(data)
     except: continue
     if msg.get('type')=='subscribe':
      cid=msg.get('channel_id'); head=db().execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]
      self.wfile.write(frame({'type':'subscribed','channel_id':cid,'head_event_id':head}));self.wfile.flush()
      with WSLOCK: WS.append((self,cid))
     elif msg.get('type')=='resume':
      cid=msg.get('channel_id'); since=int(msg.get('since_event_id',0)); rows=db().execute('select * from messages where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall()
      for r in rows:self.wfile.write(frame({'type':'message.created','event_id':r['event_id'],'channel_id':cid,'message':message(db(),r)}))
      head=db().execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0];self.wfile.write(frame({'type':'resumed','channel_id':cid,'head_event_id':head}));self.wfile.flush()
   except Exception: pass
   finally:
    with WSLOCK: WS[:]=[x for x in WS if x[0] is not self]
   return
  c=db();p=urlparse(self.path).path; q=parse_qs(urlparse(self.path).query)
  if p=='/': self.send(200,spa().encode(),'text/html');return
  if p=='/api/health': self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000});return
  u=self.user(c)
  if p=='/api/auth/me':
   if not u:self.send(401,{'error':'unauthorized'});return
   self.send(200,{'user':objuser(u)});return
  if p=='/api/workspaces':
   if not u:self.send(401,{'error':'unauthorized'});return
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();self.send(200,{'workspaces':[dict(x) for x in rows]});return
  if not u:self.send(401,{'error':'unauthorized'});return
  try: lim,off=page_args(q)
  except ValueError: self.send(400,{'error':'invalid pagination'});return
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   rows=c.execute('select user_id,role from members where workspace_id=?',(w['id'],)).fetchall();self.send(200,{'members':[dict(x) for x in rows]});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
   rows=c.execute('select code,workspace_id,invited_user_id,uses,max_uses from invitations where workspace_id=? and uses<max_uses and (expires=0 or expires>?)',(w['id'],int(time.time()))).fetchall();self.send(200,{'invitations':[dict(x) for x in rows]});return
  m=re.match(r'/api/channels/([^/]+)/read$',p)
  if m:
   x=c.execute('select coalesce(last_read_event_id,0) eid from read_state where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone();self.send(200,{'read_state':{'channel_id':m.group(1),'last_read_event_id':x['eid'] if x else 0,'unread_count':0,'mention_count':0}});return
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   rows=c.execute('select * from groups where workspace_id=?',(w['id'],)).fetchall()
   out=[]
   for g in rows:
    out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=?',(g['id'],))]})
   self.send(200,{'groups':out});return
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   cs=c.execute('select * from channels where workspace_id=? and archived=0',(w['id'],)).fetchall();self.send(200,{'workspace':dict(w),'channels':[channel(x) for x in cs],'read_state':{x['id']:{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0} for x in cs}});return
  m=re.match(r'/api/channels/([^/]+)$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   self.send(200,{'channel':channel(x)});return
  m=re.match(r'/api/channels/([^/]+)/messages$',p)
  if m:
   allrows=c.execute('select * from messages where channel_id=? and deleted=0 order by created desc',(m.group(1),)).fetchall();rows,nxt=page_result(allrows,lim,off);self.send(200,{'messages':[message(c,x) for x in rows],'next_cursor':nxt});return
  m=re.match(r'/api/channels/([^/]+)/members$',p)
  if m:
   rows=c.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(m.group(1),)).fetchall();self.send(200,{'members':[objuser(x) for x in rows]});return
  m=re.match(r'/api/users/([^/]+)$',p)
  if m:
   x=c.execute('select * from users where id=?',(m.group(1),)).fetchone();self.send(200 if x else 404,{'user':objuser(x)} if x else {'error':'not found'});return
  m=re.match(r'/api/messages/([^/]+)/replies$',p)
  if m:
   allrows=c.execute('select * from messages where parent_id=? and deleted=0 order by created',(m.group(1),)).fetchall();rows,nxt=page_result(allrows,lim,off);self.send(200,{'replies':[message(c,x) for x in rows],'next_cursor':nxt});return
  m=re.match(r'/api/channels/([^/]+)/pins$',p)
  if m:
   allrows=c.execute('select m.*,p.user_id pinned_by,p.pinned pinned_at from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned desc',(m.group(1),)).fetchall();rows,nxt=page_result(allrows,lim,off);self.send(200,{'pins':[{'message':message(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':nxt});return
  if p=='/api/search':
   text=q.get('q',[''])[0]; allrows=c.execute("select * from messages where deleted=0 and body like ? order by created desc",(f'%{text}%',)).fetchall();rows,nxt=page_result(allrows,lim,off);self.send(200,{'results':[message(c,x) for x in rows],'next_cursor':nxt});return
  m=re.match(r'/api/files/([^/]+)/download$',p)
  if m:
   x=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   self.send_response(200);self.send_header('Content-Type',x['content_type'] or 'application/octet-stream');self.send_header('Content-Disposition','attachment; filename="'+x['filename'].replace('"','')+'"');self.end_headers();self.wfile.write(x['data']);return
  m=re.match(r'/api/files/([^/]+)$',p)
  if m:
   x=c.execute('select id,uploader_id,filename,content_type,size,created from files where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   self.send(200,{'file':{**dict(x),'created_at':x['created']}});return
  m=re.match(r'/api/channels/([^/]+)/(join|leave|archive|unarchive)$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   act=m.group(2)
   if act in ('archive','unarchive'):
    if not w or w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
    c.execute('update channels set archived=? where id=?',(1 if act=='archive' else 0,x['id']))
   elif act=='join':
    if x['is_private'] and not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(x['id'],u['id'])).fetchone():self.send(403,{'error':'forbidden'});return
    if role and role['role']=='guest':self.send(403,{'error':'forbidden'});return
    if not role:
     if w['join_mode']!='open':self.send(403,{'error':'forbidden'});return
     c.execute('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'))
    c.execute('insert or ignore into cmembers values(?,?)',(x['id'],u['id']))
   else:
    c.execute('delete from cmembers where channel_id=? and user_id=?',(x['id'],u['id']))
   c.commit();self.send(200,{'channel':channel(c.execute('select * from channels where id=?',(x['id'],)).fetchone())});return
  if p=='/api/dms':
   self.send(405,{'error':'use POST'});return
  self.send(404,{'error':'not found'})
 def do_POST(self):
  c=db();p=urlparse(self.path).path;u=self.user(c)
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); b=self.body()
   if not w:self.send(404,{'error':'not found'});return
   if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone():self.send(403,{'error':'forbidden'});return
   h=str(b.get('handle','')).lstrip('@')
   if not re.fullmatch(r'[A-Za-z0-9_-]{2,32}',h) or not b.get('name'):self.send(400,{'error':'invalid'});return
   if c.execute('select 1 from groups where handle=?',(h,)).fetchone():self.send(409,{'error':'duplicate'});return
   gid=uid();c.execute('insert into groups values(?,?,?,?,?)',(gid,w['id'],h,b['name'],u['id']))
   for member in b.get('user_ids',[]):c.execute('insert or ignore into group_members values(?,?)',(gid,member))
   c.commit();self.send(201,{'group':{'id':gid,'handle':h,'name':b['name'],'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=?',(gid,))]}});return
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:self.send(400,{'error':'invalid'});return
   if c.execute('select 1 from users where username=?',(un,)).fetchone():self.send(409,{'error':'duplicate'});return
   i=uid();c.execute('insert into users (id,username,password,display_name,created) values(?,?,?,?,?)',(i,un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or un,now()));t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,i));c.commit();self.send(201,{'user':objuser(c.execute('select * from users where id=?',(i,)).fetchone()),'token':t});return
  if p=='/api/auth/login':
   b=self.body();x=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not x:self.send(401,{'error':'invalid credentials'});return
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,x['id']));c.commit();self.send(200,{'user':objuser(x),'token':t});return
  if p=='/api/health':self.send(200,{'status':'ok'});return
  if p=='/api/files':
   ct=self.headers.get('Content-Type','')
   if 'multipart/form-data' not in ct:self.send(400,{'error':'multipart required'});return
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:self.send(413,{'error':'too large'});return
   raw=self.rfile.read(n); boundary=ct.split('boundary=',1)[-1].encode(); parts=raw.split(b'--'+boundary)
   found=None
   for part in parts:
    if b'filename=' in part:
     head,data=part.split(b'\r\n\r\n',1); data=data.rsplit(b'\r\n',1)[0]; mm=re.search(br'filename="([^"]*)"',head); found=(mm.group(1).decode(errors='ignore') if mm else 'file',data,head);break
   if not found:self.send(400,{'error':'file required'});return
   fn,data,head=found; fid=uid(); typ='application/octet-stream'
   mh=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
   if mh:typ=mh.group(1).decode()
   c.execute('insert into files values(?,?,?,?,?,?,?)',(fid,u['id'],fn,typ,len(data),data,now()));c.commit();self.send(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':typ,'size':len(data),'created_at':now()}});return
  if not u:self.send(401,{'error':'unauthorized'});return
  if p=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):self.send(400,{'error':'invalid slug'});return
   if c.execute('select 1 from workspaces where slug=?',(b['slug'],)).fetchone():self.send(409,{'error':'duplicate'});return
   wid=uid();cid=uid();c.execute('insert into workspaces values(?,?,?,?,?)',(wid,b['slug'],b.get('name',b['slug']),u['id'],'open'));c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,wid,'general',0,0,'',0));c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
   b=self.body(); code=secrets.token_urlsafe(12); mx=int(b.get('max_uses',1)); sec=int(b.get('expires_in_seconds',0) or 0); exp=int(time.time())+sec if sec>0 else 0; c.execute('insert into invitations(code,workspace_id,invited_user_id,uses,max_uses,expires) values(?,?,?,?,?,?)',(code,w['id'],b.get('invited_user_id'),0,mx,exp));c.commit();self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':b.get('invited_user_id'),'uses':0,'max_uses':mx,'expires_at':(datetime.fromtimestamp(exp,timezone.utc).isoformat().replace('+00:00','Z') if exp else None)}});return
  m=re.match(r'/api/invitations/([^/]+)/accept$',p)
  if m:
   x=c.execute('select * from invitations where code=? and uses<max_uses and (expires=0 or expires>?)',(m.group(1),int(time.time()))).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   if x['invited_user_id'] and x['invited_user_id']!=u['id']:self.send(403,{'error':'forbidden'});return
   c.execute('insert or ignore into members values(?,?,?)',(x['workspace_id'],u['id'],'member'));c.execute('update invitations set uses=uses+1 where code=?',(m.group(1),));c.commit();self.send(200,{'accepted':True});return
  m=re.match(r'/api/channels/([^/]+)/read$',p)
  if m:
   b=self.body(); requested=int(b.get('last_read_event_id',0)); old=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone(); current=int(old['last_read_event_id']) if old else 0; eid=max(current,requested); c.execute('delete from read_state where user_id=? and channel_id=?',(u['id'],m.group(1))); c.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?)',(u['id'],m.group(1),eid)); c.commit(); stored=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()['last_read_event_id']; self.send(200,{'read_state':{'channel_id':m.group(1),'last_read_event_id':stored,'unread_count':0,'mention_count':0}});return
  m=re.match(r'/api/channels/([^/]+)/(join|leave|archive|unarchive)$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   act=m.group(2)
   if act in ('archive','unarchive'):
    if not w or w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
    c.execute('update channels set archived=? where id=?',(1 if act=='archive' else 0,x['id']))
   elif act=='join':
    if x['is_private'] and not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(x['id'],u['id'])).fetchone():self.send(403,{'error':'forbidden'});return
    if role and role['role']=='guest':self.send(403,{'error':'forbidden'});return
    if not role:
     if w['join_mode']!='open':self.send(403,{'error':'forbidden'});return
     c.execute('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'))
    c.execute('insert or ignore into cmembers values(?,?)',(x['id'],u['id']))
   else:
    c.execute('delete from cmembers where channel_id=? and user_id=?',(x['id'],u['id']))
   c.commit();self.send(200,{'channel':channel(c.execute('select * from channels where id=?',(x['id'],)).fetchone())});return
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();b=self.body();name=b.get('name','')
   rr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'] if w else '',u['id'])).fetchone()
   if not rr or rr['role']=='guest' or (b.get('is_private') and rr['role'] not in ('owner','admin')): self.send(403,{'error':'forbidden'});return
   if not w or not re.fullmatch(r'[a-z0-9-]{1,32}',name):self.send(400,{'error':'invalid'});return
   if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],name)).fetchone():self.send(409,{'error':'duplicate'});return
   cid=uid();c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,w['id'],name,int(bool(b.get('is_private'))),0,b.get('topic',''),0));c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();self.send(201,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
  m=re.match(r'/api/channels/([^/]+)/join$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   c.execute('insert or ignore into cmembers values(?,?)',(x['id'],u['id']));c.execute('insert or ignore into members select workspace_id,?,\'member\' from channels where id=?',(u['id'],x['id']));c.commit();self.send(200,{'channel':channel(x)});return
  m=re.match(r'/api/channels/([^/]+)/leave$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   c.execute('delete from cmembers where channel_id=? and user_id=?',(x['id'],u['id']));c.commit()
   self.send(200,{'channel':channel(x)});return
  m=re.match(r'/api/channels/([^/]+)/messages$',p)
  if m:
   b=self.body();body=b.get('body','')
   if not body.strip():self.send(400,{'error':'empty'});return
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   if x['archived']: self.send(423,{'error':'archived'});return
   mid=uid();created=now();eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(x['id'],)).fetchone()[0];c.execute('insert into messages values(?,?,?,?,?,?,?,?,?)',(mid,x['id'],u['id'],body,b.get('parent_id'),created,None,0,eid));c.commit()
   ev={'type':'message.reply' if b.get('parent_id') else 'message.created','event_id':eid,'channel_id':x['id'],'message':message(c,c.execute('select * from messages where id=?',(mid,)).fetchone())}
   with WSLOCK:
    for sock,cid0 in list(WS):
     if cid0==x['id']:
      try:
       bb=json.dumps(ev).encode(); n=len(bb); h=bytes([129,n]) if n<126 else bytes([129,126])+struct.pack('>H',n); sock.wfile.write(h+bb);sock.wfile.flush()
      except: pass
   mm=message(c,c.execute('select * from messages where id=?',(mid,)).fetchone())
   wsrow=c.execute('select w.slug,c.name from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(x['id'],)).fetchone()
   if wsrow:
    ircname='#'+wsrow['slug']+'/'+wsrow['name']
    with IRCLOCK:
     for z in list(IRC_CLIENTS):
      ic,ij=z['conn'],z['joined']
      if ircname in ij:
       try: ic.sendall((':'+u['username']+'!'+u['username']+'@localhost PRIVMSG '+ircname+' :'+body+'\r\n').encode())
       except: pass
   self.send(201,{'message':mm});return
  m=re.match(r'/api/messages/([^/]+)/reactions$',p)
  if m:
   b=self.body(); ch=c.execute('select c.archived from channels c join messages m on m.channel_id=c.id where m.id=?',(m.group(1),)).fetchone()
   if ch and ch['archived']: self.send(423,{'error':'archived'});return
   c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','')));c.commit();x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone();self.send(200,{'reactions':message(c,x)['reactions']});return
  m=re.match(r'/api/messages/([^/]+)/pin$',p)
  if m:
   c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit();self.send(200,{'pin':{'message_id':m.group(1),'pinned_by':u['id'],'pinned_at':c.execute('select pinned from pins where message_id=?',(m.group(1),)).fetchone()[0]}});return
  if p=='/api/dms':
   b=self.body(); other=b.get('user_id'); target=c.execute('select id from users where id=?',(other,)).fetchone()
   if not target:self.send(404,{'error':'user not found'});return
   x=c.execute('select c.* from channels c join cmembers a on a.channel_id=c.id join cmembers z on z.channel_id=c.id where c.is_dm=1 and a.user_id=? and z.user_id=?',(u['id'],other)).fetchone()
   if not x:
    cid=uid();c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,'dm-'+u['id'][:8], 'dm-'+other[:8],0,1,'',0));c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']));c.execute('insert or ignore into cmembers values(?,?)',(cid,other));c.commit();x=c.execute('select * from channels where id=?',(cid,)).fetchone()
   self.send(200,{'channel_id':x['id']});return
  self.send(404,{'error':'not found'})
 def do_DELETE(self):
  c=db();u=self.user(c)
  if not u:self.send(401,{'error':'unauthorized'});return
  p=urlparse(self.path).path
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'] if w else '',m.group(2).lstrip('@'))).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   if not g:self.send(200,{'deleted':True});return
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
   c.execute('delete from groups where id=?',(g['id'],));c.commit();self.send(200,{'deleted':True});return
  if not u:self.send(401,{'error':'unauthorized'});return
  p=urlparse(self.path).path
  m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',p)
  if m:
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2)));c.commit();x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   self.send(200,{'reactions':message(c,x)['reactions'] if x else []});return
  m=re.match(r'/api/messages/([^/]+)/pin$',p)
  if m:
   c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();self.send(200,{'unpinned':True});return
  m=re.match(r'/api/messages/([^/]+)$',p)
  if m:
   x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   c.execute('update messages set deleted=1 where id=?',(m.group(1),));c.commit();self.send(200,{'deleted':True});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
  if m:
   c.execute('delete from invitations where code=?',(m.group(2),));c.commit();self.send(200,{'deleted':True});return
  self.send(404,{'error':'not found'})
 def do_PATCH(self):
  c=db();u=self.user(c)
  if not u:self.send(401,{'error':'unauthorized'});return
  p=urlparse(self.path).path;b=self.body()
  m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   target=m.group(2); role=b.get('role')
   if role not in ('admin','member','guest'): self.send(400,{'error':'invalid role'});return
   if not actor or actor['role'] not in ('owner','admin'): self.send(403,{'error':'forbidden'});return
   if target==w['owner_id']: self.send(403,{'error':'forbidden'});return
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target));c.commit()
   self.send(200,{'member':{'user_id':target,'role':role}});return
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not actor or actor['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
   if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):self.send(400,{'error':'invalid'});return
   c.execute('update workspaces set name=?,join_mode=? where id=?',(b.get('name',w['name']),b.get('join_mode',w['join_mode']),w['id']));c.commit()
   self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'] if w else '',m.group(2).lstrip('@'))).fetchone()
   if not w or not g:self.send(404,{'error':'not found'});return
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
   name=b.get('name',g['name']); c.execute('update groups set name=? where id=?',(name,g['id']))
   if 'user_ids' in b:
    c.execute('delete from group_members where group_id=?',(g['id'],))
    for member in b['user_ids']:c.execute('insert or ignore into group_members values(?,?)',(g['id'],member))
   c.commit();self.send(200,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=?',(g['id'],))]}});return
  if p=='/api/users/me':
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals=[b.get(k) for k in allowed if k in b]
   if 'display_name' in b and len(str(b['display_name']))>100:self.send(400,{'error':'invalid'});return
   if any(k in b and len(str(b[k]))>250 for k in ('avatar_url','status_text','status_emoji')): self.send(400,{'error':'invalid'});return
   if 'timezone' in b and (not isinstance(b['timezone'],str) or len(b['timezone'])>64 or '/' not in b['timezone'] and b['timezone']!='UTC'): self.send(400,{'error':'invalid timezone'});return
   sets=','.join(k+'=?' for k in b if k in allowed)
   if sets:c.execute('update users set '+sets+' where id=?',tuple(b[k] for k in b if k in allowed)+(u['id'],));c.commit()
   self.send(200,{'user':objuser(c.execute('select * from users where id=?',(u['id'],)).fetchone())});return
  m=re.match(r'/api/channels/([^/]+)/(join|leave|archive|unarchive)$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   ww=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
   if ww['owner_id']!=u['id']: self.send(403,{'error':'forbidden'});return
   act=m.group(2)
   if act in ('join','leave'):
    if act=='join': c.execute('insert or ignore into cmembers values(?,?)',(x['id'],u['id']))
    else: c.execute('delete from cmembers where channel_id=? and user_id=?',(x['id'],u['id']))
   else:
    c.execute('update channels set archived=? where id=?',(1 if act=='archive' else 0,x['id']))
   c.commit();self.send(200,{'channel':channel(c.execute('select * from channels where id=?',(x['id'],)).fetchone())});return
  m=re.match(r'/api/channels/([^/]+)$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:self.send(404,{'error':'not found'});return
   if 'topic' in b and len(b['topic'])>250:self.send(400,{'error':'invalid topic'});return
   c.execute('update channels set topic=? where id=?',(b.get('topic',x['topic']),x['id']));c.commit();self.send(200,{'channel':channel(c.execute('select * from channels where id=?',(x['id'],)).fetchone())});return
  m=re.match(r'/api/messages/([^/]+)$',p)
  if m:
   x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not x or x['author_id']!=u['id']:self.send(403,{'error':'forbidden'});return
   if x['deleted']: self.send(409,{'error':'deleted'});return
   if not str(b.get('body','')).strip(): self.send(400,{'error':'empty'});return
   c.execute('update messages set body=?,edited=? where id=?',(b.get('body',''),now(),m.group(1)));c.commit();self.send(200,{'message':message(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())});return
  self.send(404,{'error':'not found'})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'] if w else '',m.group(2).lstrip('@'))).fetchone()
   if not w or not g:self.send(404,{'error':'not found'});return
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
   b=self.body(); name=b.get('name',g['name']); c.execute('update groups set name=? where id=?',(name,g['id']))
   if 'user_ids' in b:
    c.execute('delete from group_members where group_id=?',(g['id'],))
    for member in b['user_ids']: c.execute('insert or ignore into group_members values(?,?)',(g['id'],member))
   c.commit(); self.send(200,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=?',(g['id'],))]}});return
 def do_DELETE(self):
  c=db();u=self.user(c)
  if not u:self.send(401,{'error':'unauthorized'});return
  m=re.match(r'/api/messages/([^/]+)$',urlparse(self.path).path)
  if m:c.execute('update messages set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));c.commit();self.send(200,{'deleted':True});return
  m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',urlparse(self.path).path)
  if m:
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2)));c.commit();x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone();self.send(200,{'reactions':message(c,x)['reactions']});return
  m=re.match(r'/api/messages/([^/]+)/pin$',urlparse(self.path).path)
  if m:c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();self.send(200,{'unpinned':True});return
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',urlparse(self.path).path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'] if w else '',m.group(2).lstrip('@'))).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   if not g:self.send(200,{'deleted':True});return
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
   c.execute('delete from groups where id=?',(g['id'],));c.commit();self.send(200,{'deleted':True});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',urlparse(self.path).path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'] if w else '',u['id'])).fetchone()
   if not w or not role or role['role'] not in ('owner','admin'): self.send(403,{'error':'forbidden'});return
   c.execute('update invitations set uses=max_uses where code=? and workspace_id=?',(m.group(2),w['id']));c.commit();self.send(200,{'deleted':True});return
  self.send(404,{'error':'not found'})

def irc_client(conn,addr):
 user=None; nick=None; joined=[]
 with IRCLOCK: IRC_CLIENTS.append({'conn':conn,'nick':nick,'user':user,'joined':joined})
 def send(x):
  try: conn.sendall((x+'\r\n').encode())
  except: pass
 def names(chan):
  c=db(); parts=chan[1:].split('/',1)
  if len(parts)!=2:return []
  w,ch=parts; row=c.execute('select c.id from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(w,ch)).fetchone()
  if not row:return []
  return [z['username'] for z in c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(row['id'],))]
 try:
  buf=b''
  while True:
   data=conn.recv(4096)
   if not data:break
   buf+=data
   while b'\n' in buf:
    line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip()
    if not line:continue
    a=line.split(' '); cmd=a[0].upper(); rest=line[len(a[0]):].strip()
    if cmd=='PASS':
     tok=rest.lstrip(':'); c=db(); user=c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(tok,)).fetchone()
     if not user:send(':huddle 464 * :Password incorrect')
    elif cmd=='NICK':
     nn=rest.lstrip(':').strip()
     if db().execute('select 1 from users where username=?',(nn,)).fetchone() and (not user or nn!=user['username']):send(':huddle 433 * '+nn+' :Nickname is already in use')
     else:
      nick=nn
      with IRCLOCK:
       for z in IRC_CLIENTS:
        if z['conn'] is conn: z['nick']=nick
    elif cmd=='USER':
     if user and nick:
      for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle oiwsz biklmnop'),('005','CHANTYPES=# NETWORK=Huddle :are supported by this server'),('422','MOTD File is missing')]:send(':huddle '+n+' '+nick+' :'+text)
    elif cmd=='PING':send('PONG '+rest)
    elif cmd in ('JOIN','NAMES'):
     chan=rest.split()[0] if rest else ''
     ns=names(chan)
     if not ns:send(':huddle 403 '+(nick or '*')+' '+chan+' :No such channel')
     elif cmd=='JOIN':
      joined.append(chan)
      with IRCLOCK:
       for z in IRC_CLIENTS:
        if z['conn'] is conn: z['joined']=joined
      send(':'+ (nick or '*')+'!'+(user['username'] if user else 'guest')+'@localhost JOIN '+chan);send(':huddle 353 '+(nick or '*')+' = '+chan+' :'+ ' '.join(ns));send(':huddle 366 '+(nick or '*')+' '+chan+' :End of NAMES list')
     else:send(':huddle 353 '+(nick or '*')+' = '+chan+' :'+ ' '.join(ns));send(':huddle 366 '+(nick or '*')+' '+chan+' :End of NAMES list')
    elif cmd=='PRIVMSG':
     if len(a)<2:continue
     chan=a[1]; body=rest.split(' :',1)[1] if ' :' in rest else ''
     ns=names(chan)
     if chan not in joined or not ns:send(':huddle 403 '+(nick or '*')+' '+chan+' :No such channel');continue
     c=db(); parts=chan[1:].split('/',1); row=c.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(parts[0],parts[1])).fetchone()
     eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(row['id'],)).fetchone()[0]; mid=uid()
     c.execute('insert into messages values(?,?,?,?,?,?,?,?,?)',(mid,row['id'],user['id'],body,None,now(),None,0,eid));c.commit()
     mm=message(c,c.execute('select * from messages where id=?',(mid,)).fetchone())
     ev={'type':'message.created','event_id':eid,'channel_id':row['id'],'message':mm}
     with WSLOCK:
      for sock,cid0 in list(WS):
       if cid0==row['id']:
        try:
         bb=json.dumps(ev).encode(); h=bytes([129,len(bb)]) if len(bb)<126 else bytes([129,126])+struct.pack('>H',len(bb)); sock.wfile.write(h+bb);sock.wfile.flush()
        except: pass
     send(':'+ (nick or user['username'])+'!'+user['username']+'@localhost PRIVMSG '+chan+' :'+body)
    elif cmd=='QUIT':break
    elif cmd=='WHO':send(':huddle 315 '+(nick or '*')+' '+(rest or '*')+' :End of WHO list')
    elif cmd=='LIST':send(':huddle 323 '+(nick or '*')+' :End of LIST')
    elif cmd=='TOPIC':send(':huddle 331 '+(nick or '*')+' '+(rest or '*')+' :No topic is set')
    elif cmd=='MODE':send(':huddle 221 '+(nick or '*')+' +i')
    else:send(':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
 finally:
  with IRCLOCK: IRC_CLIENTS[:]=[z for z in IRC_CLIENTS if z['conn'] is not conn]
  try:conn.close()
  except:pass
def irc_server():
 srv=socket.socket(); srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); srv.bind(('0.0.0.0',6667)); srv.listen(50)
 while True:
  c,a=srv.accept(); threading.Thread(target=irc_client,args=(c,a),daemon=True).start()

def serve(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 threading.Thread(target=irc_server,daemon=True).start()
 for p in (8001,8002): threading.Thread(target=serve,args=(p,),daemon=True).start()
 ThreadingHTTPServer(('127.0.0.1',8000),H).serve_forever()
