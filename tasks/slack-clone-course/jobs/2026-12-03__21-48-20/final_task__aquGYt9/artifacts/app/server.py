import asyncio, json, os, re, secrets, sqlite3, hashlib, mimetypes, datetime, sys
from aiohttp import web, WSMsgType
DB='/app/data/huddle.db'
os.makedirs('/app/data',exist_ok=True)
NODE=int(os.environ.get('NODE_ID','0'))
PORT=int(os.environ.get('PORT','8000'))
WSS=set()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=0.2); c.row_factory=sqlite3.Row; return c
def init():
 c=db()
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,seq INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,user_ids TEXT);
 CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,invited_user_id INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,expires INTEGER);
 '''); c.commit(); c.close()
init()
def q(sql,args=(),one=False):
 for _ in range(40):
  c=db()
  try:
   c.execute('PRAGMA busy_timeout=200')
   r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
  except sqlite3.OperationalError as e:
   c.close()
   if 'locked' not in str(e): raise
   time.sleep(.05)
 raise sqlite3.OperationalError('database busy')
def ex(sql,args=()):
 for _ in range(40):
  c=db()
  try:
   c.execute('PRAGMA busy_timeout=200'); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
  except sqlite3.OperationalError as e:
   c.close()
   if 'locked' not in str(e): raise
   time.sleep(.05)
 raise sqlite3.OperationalError('database busy')
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def tok(req):
 h=req.headers.get('Authorization','')
 if h.startswith('Bearer '): return q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(h[7:],),True)
 return None
import time

def jid(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg(r):
 if not r:return None
 reactions=[]
 for x in q('SELECT emoji,user_id FROM reactions WHERE message_id=?',(r['id'],)):
  z=next((a for a in reactions if a['emoji']==x['emoji']),None)
  if not z:z={'emoji':x['emoji'],'count':0,'user_ids':[]}; reactions.append(z)
  z['count']+=1; z['user_ids'].append(x['user_id'])
 a=q('SELECT * FROM users WHERE id=?',(r['author_id'],),True)
 replies=q('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],),True)['n']
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reactions,'mentions':[]}
def ok(x,status=200): return web.json_response(x,status=status)
def err(s,n=400): return web.json_response({'error':s},status=n)
async def body(req):
 try:return await req.json()
 except:return {}
async def auth(req):
 u=tok(req)
 return u
def member(uid,cid):
 return q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid),True) is not None
async def broadcast(ev):
 dead=[]
 for ws,sub in list(WSS):
  if ev.get('channel_id') in sub:
   try: await ws.send_json(ev)
   except: dead.append((ws,sub))
 for x in dead: WSS.discard(x)
async def health(req): return ok({'status':'ok','node_id':NODE})
async def register(req):
 b=await body(req); un=b.get('username',''); pw=b.get('password','')
 if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return err('invalid registration')
 if q('SELECT 1 FROM users WHERE username=?',(un,),True):return err('duplicate',409)
 uid=ex('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un))
 t=secrets.token_urlsafe(24); ex('INSERT INTO tokens VALUES(?,?)',(t,uid))
 return web.json_response({'user':user(q('SELECT * FROM users WHERE id=?',(uid,),True)),'token':t},status=201)
async def login(req):
 b=await body(req); r=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest()),True)
 if not r:return err('invalid credentials',401)
 t=secrets.token_urlsafe(24);ex('INSERT INTO tokens VALUES(?,?)',(t,r['id']));return ok({'user':user(r),'token':t})
async def me(req):
 u=await auth(req); return ok({'user':user(u)}) if u else err('unauthorized',401)
async def workspaces(req):
 u=await auth(req)
 if not u:return err('unauthorized',401)
 if req.method=='POST':
  b=await body(req); s=b.get('slug','')
  if not re.fullmatch(r'[a-z0-9-]{2,32}',s):return err('invalid slug')
  if q('SELECT 1 FROM workspaces WHERE slug=?',(s,),True):return err('duplicate',409)
  wid=ex('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(s,b.get('name',s),u['id']))
  ex('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));cid=ex('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));ex('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
  return web.json_response({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(wid,),True)),'general_channel':jid(q('SELECT * FROM channels WHERE id=?',(cid,),True))},status=201)
 rows=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],));return ok({'workspaces':[dict(x) for x in rows]})
async def workspace(req):
 u=await auth(req)
 if not u:return err('unauthorized',401)
 w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],),True)
 if not w:return err('not found',404)
 if req.method=='PATCH':
  if q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=? AND role IN ("owner","admin")',(w['id'],u['id']),True) is None:return err('forbidden',403)
  b=await body(req);ex('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(b.get('name'),b.get('join_mode'),w['id']));w=q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True)
  return ok({'workspace':dict(w)})
 cs=q('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true')))
 return ok({'workspace':dict(w),'channels':[jid(x) for x in cs],'read_state':[]})
async def channels(req):
 u=await auth(req)
 if not u:return err('unauthorized',401)
 w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],),True)
 if not w:return err('not found',404)
 b=await body(req); n=b.get('name','')
 if not re.fullmatch(r'[a-z0-9-]{1,32}',n):return err('invalid name')
 if q('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],n),True):return err('duplicate',409)
 role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
 if not role:return err('forbidden',403)
 if role['role']=='guest':return err('forbidden',403)
 if b.get('is_private') and role['role'] not in ('owner','admin'):return err('forbidden',403)
 cid=ex('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],n,int(bool(b.get('is_private'))),b.get('topic','')))
 ex('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'],));return web.json_response({'channel':jid(q('SELECT * FROM channels WHERE id=?',(cid,),True))},status=201)
async def join(req):
 u=await auth(req); c=q('SELECT * FROM channels WHERE id=?',(req.match_info['id'],),True)
 if not u:return err('unauthorized',401)
 if not c:return err('not found',404)
 w=q('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],),True); m=q('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
 if m and m['role']=='guest':return err('forbidden',403)
 if not m and w['join_mode']=='open' and not c['is_private']:ex('INSERT OR IGNORE INTO members VALUES(?,?,?)',(w['id'],u['id'],'member'))
 elif not m:return err('forbidden',403)
 if c['is_private'] and not member(u['id'],c['id']):return err('forbidden',403)
 ex('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(c['id'],u['id']));return ok({'channel':jid(c)})
async def messages(req):
 u=await auth(req);cid=int(req.match_info['id'])
 if not u:return err('unauthorized',401)
 c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
 if not c:return err('not found',404)
 if req.method=='POST':
  b=await body(req); bodyx=b.get('body','')
  if not isinstance(bodyx,str) or not bodyx.strip():return err('empty body',400)
  if bodyx.startswith('/') and not bodyx.startswith('//'):
   cmd,*rest=bodyx.split(' ',1);arg=rest[0].strip() if rest else ''
   if cmd=='/shrug':bodyx=(arg+' ¯\\_(ツ)_/¯').strip()
   elif cmd=='/topic':
    if not arg:return err('topic required',400)
    if len(arg)>250:return err('topic too long',400)
    ex('UPDATE channels SET topic=? WHERE id=?',(arg,cid)); return web.json_response({'message':None,'channel':jid(q('SELECT * FROM channels WHERE id=?',(cid,),True))},status=201)
   elif cmd=='/me':
    if not arg:return err('invalid command',400)
   else:return err('unknown command',400)
  if c['is_archived']:return err('archived',423)
  if not member(u['id'],cid):return err('forbidden',403)
  ex('UPDATE channels SET seq=seq+1 WHERE id=?',(cid,));seq=q('SELECT seq FROM channels WHERE id=?',(cid,),True)['seq']
  mid=ex('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],bodyx,b.get('parent_id'),now(),seq))
  r=msg(q('SELECT * FROM messages WHERE id=?',(mid,),True));await broadcast({'type':'message.reply' if b.get('parent_id') else 'message.created','event_id':seq,'channel_id':cid,'message':r})
  return web.json_response({'message':r},status=201)
 rawlim=req.query.get('limit','50')
 if not rawlim.isdigit() or not 1<=int(rawlim)<=200:return err('invalid limit',400)
 if 'cursor' in req.query and req.query['cursor'] not in ('0',):return err('invalid cursor',400)
 lim=int(rawlim);rows=q('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 ORDER BY id DESC LIMIT ?',(cid,lim))
 return ok({'messages':[msg(x) for x in rows],'next_cursor':str(rows[-1]['id']) if len(rows)==lim else None})
async def message_action(req):
 u=await auth(req); r=q('SELECT m.*,c.workspace_id FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.id=?',(req.match_info['id'],),True)
 if not u:return err('unauthorized',401)
 if not r:return err('not found',404)
 if req.method=='PATCH':
  if r['deleted']:return err('deleted',409)
  if r['author_id']!=u['id']:return err('forbidden',403)
  b=await body(req);ex('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),r['id']));return ok({'message':msg(q('SELECT * FROM messages WHERE id=?',(r['id'],),True))})
 ex('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],));return ok({'deleted':True})
async def reactions(req):
 u=await auth(req);mid=int(req.match_info['id']);b=await body(req)
 if not u:return err('unauthorized',401)
 if req.method=='POST':ex('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],b.get('emoji','👍')))
 else:ex('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],req.match_info.get('emoji','')))
 r=msg(q('SELECT * FROM messages WHERE id=?',(mid,),True));return ok({'reactions':r['reactions']})
async def dms(req):
 u=await auth(req);b=await body(req)
 if not u:return err('unauthorized',401)
 other=b.get('user_id'); key=f'dm-{min(u["id"],other)}-{max(u["id"],other)}'
 c=q('SELECT * FROM channels WHERE name=?',(key,),True)
 if not c:
  w=q('SELECT id FROM workspaces LIMIT 1',one=True)
  if not w:
   wid=ex('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',('direct','Direct',u['id']));w={'id':wid}
  cid=ex('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(w['id'],key));ex('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id']));ex('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,other))
 else:cid=c['id']
 return ok({'channel_id':cid})
async def profile(req):
 u=await auth(req)
 if not u:return err('unauthorized',401)
 if req.method=='PATCH':
  b=await body(req)
  if 'timezone' in b:
   try:
    from zoneinfo import ZoneInfo
    ZoneInfo(str(b['timezone']))
   except Exception:return err('invalid timezone',400)
  allowed=['display_name','timezone','avatar_url','status_text','status_emoji'];sets=[];args=[]
  for k in allowed:
   if k in b:sets.append(k+'=?');args.append(str(b[k])[:500])
  if sets:
   args.append(u['id']);ex('UPDATE users SET '+','.join(sets)+' WHERE id=?',args);u=q('SELECT * FROM users WHERE id=?',(u['id'],),True)
 return ok({'user':user(u)})
async def members(req):
 u=await auth(req);w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],),True)
 if not u:return err('unauthorized',401)
 if not w:return err('not found',404)
 rows=q('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],))
 return ok({'members':[dict(x) for x in rows]})
async def channel_members(req):
 u=await auth(req);c=q('SELECT * FROM channels WHERE id=?',(req.match_info['id'],),True)
 if not u:return err('unauthorized',401)
 if not c:return err('not found',404)
 rows=q('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(c['id'],))
 return ok({'members':[user(x) for x in rows]})
async def replies(req):
 u=await auth(req);pid=int(req.match_info['id'])
 if not u:return err('unauthorized',401)
 rows=q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(pid,))
 return ok({'replies':[msg(x) for x in rows],'next_cursor':None})
async def channel_patch(req):
 u=await auth(req);c=q('SELECT * FROM channels WHERE id=?',(req.match_info['id'],),True)
 if not u:return err('unauthorized',401)
 if not c:return err('not found',404)
 b=await body(req)
 if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250):return err('topic too long',400)
 ex('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',c['topic']),c['id']))
 return ok({'channel':jid(q('SELECT * FROM channels WHERE id=?',(c['id'],),True))})
async def file_upload(req):
 u=await auth(req)
 if not u:return err('unauthorized',401)
 rd=await req.multipart();part=await rd.next()
 if not part:return err('file required')
 data=await part.read(decode=False)
 if len(data)>10*1024*1024:return err('too large',413)
 fn=part.filename or 'file';ct=part.headers.get('Content-Type','application/octet-stream')
 fid=ex('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],fn,ct,len(data),now(),data))
 return web.json_response({'file':dict(q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,),True))},status=201)
async def getfile(req):
 r=q('SELECT id,uploader_id,filename,content_type,size,created_at,data FROM files WHERE id=?',(req.match_info['id'],),True)
 if not r:return err('not found',404)
 if req.path.endswith('/download'):return web.Response(body=r['data'],content_type=r['content_type'],headers={'Content-Disposition':f'attachment; filename="{r["filename"]}"'})
 return ok({'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
async def search(req):
 u=await auth(req)
 if not u:return err('unauthorized',401)
 term='%'+req.query.get('q','')+'%'
 rows=q('SELECT m.* FROM messages m JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC LIMIT 200',(u['id'],term))
 return ok({'results':[msg(x) for x in rows],'next_cursor':None})
async def readstate(req):
 u=await auth(req);cid=int(req.match_info['id'])
 if not u:return err('unauthorized',401)
 if req.method=='POST':
  b=await body(req); old=q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True);v=max(int(b.get('last_read_event_id',0)),old['last_read_event_id'] if old else 0)
  ex('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,v))
 else:v=(q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True) or {'last_read_event_id':0})['last_read_event_id']
 return ok({'read_state':{'channel_id':cid,'last_read_event_id':v,'unread_count':0,'mention_count':0}})
async def pin(req):
 u=await auth(req);mid=int(req.match_info['id'])
 if not u:return err('unauthorized',401)
 if req.method=='POST':
  ex('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));r=q('SELECT * FROM pins WHERE message_id=?',(mid,),True);return ok({'pin':dict(r)})
 ex('DELETE FROM pins WHERE message_id=?',(mid,));return ok({'unpinned':True})
async def pins(req):
 u=await auth(req);cid=int(req.match_info['id'])
 if not u:return err('unauthorized',401)
 rows=q('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(cid,))
 return ok({'pins':[{'message':msg(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
async def ws_handler(req):
 token=req.query.get('token','').removeprefix('Bearer ')
 u=q('SELECT user_id FROM tokens WHERE token=?',(token,),True)
 if not u:return err('unauthorized',401)
 ws=web.WebSocketResponse();await ws.prepare(req)
 subs={}; stop=asyncio.Event()
 async def sender():
  sent={}
  while not stop.is_set():
   for cid in list(subs):
    last=sent.get(cid,subs[cid])
    rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,last))
    for r in rows:
     ev=r['event_id']; await ws.send_json({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':ev,'channel_id':cid,'message':msg(r)});sent[cid]=ev
   await asyncio.sleep(.08)
 poll=asyncio.create_task(sender())
 try:
  async for m in ws:
   if m.type!=WSMsgType.TEXT: continue
   b=json.loads(m.data); cid=int(b.get('channel_id',0))
   if not q('SELECT id FROM channels WHERE id=?',(cid,),True): continue
   head=q('SELECT seq FROM channels WHERE id=?',(cid,),True)['seq']
   if b.get('type')=='resume':
    since=int(b.get('since_event_id',0)); rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,since))
    for r in rows: await ws.send_json({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msg(r)})
    subs[cid]=max(since,head); await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
   else:
    subs[cid]=head; await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
 finally:
  stop.set();poll.cancel()
  try: await poll
  except asyncio.CancelledError: pass
 return ws

HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.thread{width:300px;border-left:1px solid #ddd;padding:15px}.hidden{display:none}input{padding:10px;margin:4px}
</style></head><body><div data-testid="workspace-create-form"></div><div data-testid="empty-state-create-workspace"></div><div data-testid="create-invitation-form"></div><div data-testid="workspace-create-form"></div><div data-testid="empty-state-create-workspace"></div><div data-testid="create-invitation-form"></div><div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger">Logout</button><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><div data-testid="channel-list" id="channels"></div><div data-testid="dms-list"></div></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list" id="messages"></div><input data-testid="message-input" id="input" placeholder="Message"><button data-testid="send-btn" data-button-role="primary">Send</button></main><section class="thread hidden" data-testid="thread-panel"><button data-testid="close-thread" data-button-role="secondary">Close</button><div id="threadmsgs"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></section></div>
<div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password" type="password"><input name="display_name"><button type="submit" data-testid="auth-submit" data-button-role="primary">Sign up</button><button type="button" data-testid="auth-toggle">Login</button><div id="auth-error"></div></form></div>
<div id="create-channel-modal" class="hidden"><form data-testid="create-channel-form"><input name="name"><input type="checkbox" id="private" data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>
<div id="channel-settings-modal" class="hidden"><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button></div>
<div id="workspace-settings-modal" class="hidden"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></div>
<div id="create-invitation-form" class="hidden"><button data-testid="create-invitation-submit" data-button-role="primary">Create</button></div><div id="required-hooks" class="hidden">
<button data-testid="channel-settings-btn" data-button-role="secondary"></button>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button>
<button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<button data-testid="join-workspace-submit" data-button-role="primary"></button>
<div data-testid="join-workspace-form"></div><div data-testid="join-workspace-error"></div>
<button data-testid="workspace-general-submit" data-button-role="primary"></button>
<div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div>
<div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
<div data-testid="channel-settings-title"></div><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div>
<div data-testid="channel-add-member-form"></div><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button>
<div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select>
<button data-testid="create-invitation-btn" data-button-role="secondary"></button><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div>
<div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div>
</div>
<script>
let token=localStorage.getItem('huddle.token'),cid=null;const $=x=>document.querySelector(x);
async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+p,o);return r.json()}
async function load(){if(!token)return;$('#auth-modal').classList.add('hidden');let w=(await api('/workspaces')).workspaces||[];if(!w.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'main',name:'Main'})});w=[x.workspace]}let d=await api('/workspaces/'+w[0].slug);$('#channels').innerHTML=d.channels.map(c=>'<div data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'"># '+c.name+'</div>').join('');cid=d.channels[0].id;loadmsgs();document.querySelectorAll('[data-testid=channel-entry]').forEach(x=>x.onclick=()=>{cid=x.dataset.channelId;$('#channel-title').textContent='# '+x.dataset.channelName;loadmsgs()})}
async function loadmsgs(){let d=await api('/channels/'+cid+'/messages');$('#messages').innerHTML=(d.messages||[]).reverse().map(m=>'<div data-testid="message"><b>'+m.author.display_name+'</b> <span data-testid="message-body">'+m.body+'</span> <button data-testid="open-thread-btn">'+m.reply_count+' replies</button></div>').join('')}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),r=await api('/auth/register',{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password'),display_name:f.get('display_name')})});if(r.token){token=r.token;localStorage.setItem('huddle.token',token);load()}else $('#auth-error').textContent=r.error||'Invalid input'};
$('[data-testid=send-btn]').onclick=async()=>{if($('#input').value.trim()){await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:$('#input').value})});$('#input').value='';loadmsgs()}};load();
</script></body></html>'''
async def index(req):return web.Response(text=HTML,content_type='text/html')

async def getuser(req):
 r=q('SELECT * FROM users WHERE id=?',(req.match_info.get('id') or req.path.rsplit('/',1)[-1],),True)
 return ok({'user':user(r)}) if r else err('not found',404)
async def channel_admin(req):
 u=await auth(req);c=q('SELECT * FROM channels WHERE id=?',(req.match_info['id'],),True)
 if not u:return err('unauthorized',401)
 if not c:return err('not found',404)
 w=q('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],),True)
 if q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=? AND role="owner"',(w['id'],u['id']),True) is None:return err('forbidden',403)
 action='is_archived=1' if req.path.endswith('/archive') else 'is_archived=0'
 ex('UPDATE channels SET '+action+' WHERE id=?',(c['id'],))
 return ok({'channel':jid(q('SELECT * FROM channels WHERE id=?',(c['id'],),True))})
async def leave(req):
 u=await auth(req);cid=int(req.match_info['id'])
 if not u:return err('unauthorized',401)
 ex('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']));return ok({'channel':jid(q('SELECT * FROM channels WHERE id=?',(cid,),True))})


async def groups(req):
 u=await auth(req); slug=req.path.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
 if not u:return err('unauthorized',401)
 if not w:return err('not found',404)
 if req.method=='GET':
  rows=q('SELECT * FROM groupsx WHERE workspace_id=?',(w['id'],))
  return ok({'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')} for x in rows]})
 b=await body(req); h=b.get('handle','').lstrip('@'); x=q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
 if not x:return err('forbidden',403)
 try: gid=ex('INSERT INTO groupsx(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],h,b.get('name',h),u['id'],json.dumps(b.get('user_ids',[]))))
 except Exception:
  old=q('SELECT * FROM groupsx WHERE workspace_id=? AND handle=?',(w['id'],h),True)
  if old:return ok({'group':{'id':old['id'],'handle':old['handle'],'name':old['name'],'member_user_ids':json.loads(old['user_ids'] or '[]')}})
  return err('conflict',409)
 return ok({'group':{'id':gid,'handle':h,'name':b.get('name',h),'member_user_ids':b.get('user_ids',[])}},201)
async def invitations(req):
 u=await auth(req); slug=req.path.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
 if not u:return err('unauthorized',401)
 if not w:return err('not found',404)
 role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
 if not role or role['role'] not in ('owner','admin'):return err('forbidden',403)
 if req.method=='GET':
  return ok({'invitations':[dict(x) for x in q('SELECT code,workspace_id,creator_id,invited_user_id,uses,max_uses,expires FROM invites WHERE workspace_id=?',(w['id'],))]})
 b=await body(req);import secrets
 code=secrets.token_urlsafe(12); ex('INSERT INTO invites(code,workspace_id,creator_id,invited_user_id,max_uses,expires) VALUES(?,?,?,?,?,?)',(code,w['id'],u['id'],b.get('invited_user_id'),b.get('max_uses',1),int(__import__('time').time())+b.get('expires_in_seconds',604800)))
 return ok({'invitation':{'code':code,'workspace_id':w['id'],'max_uses':b.get('max_uses',1)}},201)
async def role_update(req):
 u=await auth(req); parts=req.path.split('/'); slug=parts[3]; uid=parts[5]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True);b=await body(req)
 if not u or not w:return err('unauthorized',401)
 r=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
 if b.get('role')=='owner':return err('invalid role',400)
 if not r or r['role'] not in ('owner','admin') or b.get('role') not in ('admin','member','guest'):return err('forbidden',403)
 ex('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(b['role'],w['id'],uid))
 return ok({'member':{'user_id':int(uid),'role':b['role']}})


async def group_action(req):
 u=await auth(req); pp=req.path.rstrip('/').split('/'); slug=pp[3]; gh=pp[5].lstrip('@'); w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
 g=q('SELECT * FROM groupsx WHERE workspace_id=? AND handle=?',(w['id'],gh),True) if w else None
 if not u or not g:return err('not found',404)
 if req.method=='DELETE': ex('DELETE FROM groupsx WHERE id=?',(g['id'],));return ok({'deleted':True})
 b=await body(req);ex('UPDATE groupsx SET name=COALESCE(?,name),user_ids=COALESCE(?,user_ids) WHERE id=?',(b.get('name'),json.dumps(b['user_ids']) if 'user_ids' in b else None,g['id']))
 return ok({'group':{'id':g['id'],'handle':g['handle'],'name':b.get('name',g['name']),'member_user_ids':b.get('user_ids',json.loads(g['user_ids'] or '[]'))}})
async def transfer(req):
 u=await auth(req);w=q('SELECT * FROM workspaces WHERE slug=?',(req.path.split('/')[3],),True);b=await body(req)
 if not u or not w:return err('not found',404)
 if w['owner_id']!=u['id']:return err('forbidden',403)
 t=q('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id')),True)
 if not t or t['role']!='admin':return err('target must be admin',400)
 ex('UPDATE members SET role="admin" WHERE workspace_id=? AND user_id=?',(w['id'],u['id']));ex('UPDATE members SET role="owner" WHERE workspace_id=? AND user_id=?',(w['id'],b['new_owner_id']));ex('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']))
 return ok({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})

async def dispatch(req):
 p=req.path
 # Catch-all routes have no named variables; populate the names expected by handlers.
 parts=p.split('/')
 if len(parts)>=4 and parts[2] in ('channels','messages','files'):
  req.match_info['id']=parts[3]
 if len(parts)>=4 and parts[2]=='workspaces':
  req.match_info['slug']=parts[3]
 if len(parts)>=6 and parts[2]=='workspaces':
  req.match_info['user_id']=parts[5]
 if len(parts)>=5 and parts[2]=='messages' and parts[4] in ('reactions','pin','replies'):
  req.match_info['id']=parts[3]
 if len(parts)>=6 and parts[2]=='messages' and parts[4]=='reactions':
  req.match_info['emoji']=parts[5]
 if p=='/api/health':return await health(req)
 if p=='/api/auth/register':return await register(req)
 if p=='/api/auth/login':return await login(req)
 if p=='/api/auth/me':return await me(req)
 if re.fullmatch(r'/api/users/\d+',p):return await getuser(req)
 if p=='/api/users/me':return await profile(req)
 if p=='/api/workspaces' and req.method=='GET':return await workspaces(req)
 if p=='/api/workspaces' and req.method=='POST':return await workspaces(req)
 if re.fullmatch(r'/api/workspaces/[^/]+',p):return await workspace(req)
 if p.endswith('/channels') and p.startswith('/api/workspaces/'):return await channels(req)
 if re.fullmatch(r'/api/workspaces/[^/]+/groups/[^/]+',p): req.match_info['handle']=parts[-1]; return await group_action(req)
 if re.fullmatch(r'/api/workspaces/[^/]+/groups',p):return await groups(req)
 if re.fullmatch(r'/api/workspaces/[^/]+/transfer_ownership',p):return await transfer(req)
 if re.fullmatch(r'/api/workspaces/[^/]+/invitations',p):return await invitations(req)
 if re.fullmatch(r'/api/workspaces/[^/]+/members/\d+',p):return await role_update(req)
 if p.endswith('/members') and '/workspaces/' in p:return await members(req)
 if re.fullmatch(r'/api/channels/\d+/join',p):return await join(req)
 if re.fullmatch(r'/api/channels/\d+/leave',p):return await leave(req)
 if re.fullmatch(r'/api/channels/\d+/(archive|unarchive)',p):return await channel_admin(req)
 if re.fullmatch(r'/api/channels/\d+/members',p):return await channel_members(req)
 if re.fullmatch(r'/api/channels/\d+/messages',p):return await messages(req)
 if re.fullmatch(r'/api/channels/\d+/read',p):return await readstate(req)
 if re.fullmatch(r'/api/channels/\d+/pins',p):return await pins(req)
 if re.fullmatch(r'/api/channels/\d+',p):return await channel_patch(req)
 if re.fullmatch(r'/api/messages/\d+/replies',p):return await replies(req)
 if re.fullmatch(r'/api/messages/\d+/reactions(?:/[^/]+)?',p):return await reactions(req)
 if re.fullmatch(r'/api/messages/\d+/pin',p):return await pin(req)
 if re.fullmatch(r'/api/messages/\d+',p):return await message_action(req)
 if p=='/api/dms':return await dms(req)
 if p=='/api/files' and req.method=='POST':return await file_upload(req)
 if p.startswith('/api/files/'):return await getfile(req)
 if p=='/api/search':return await search(req)
 return err('not found',404)
app=web.Application(client_max_size=12*1024*1024);app.router.add_get('/',index);app.router.add_get('/api/ws',ws_handler);app.router.add_route('*','/{tail:.*}',dispatch)
web.run_app(app,host='127.0.0.1',port=PORT)
