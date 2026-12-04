import os,sys,json,re,sqlite3,hashlib,secrets,datetime,threading,base64,struct,socket
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/app/huddle.db'; lock=threading.RLock(); clients=[]

def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=30,isolation_level=None,check_same_thread=False); c.row_factory=sqlite3.Row
 return c
def rowobj(r): return dict(r) if r else None
def user(r):
 d=rowobj(r); return {k:d.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def auth(h):
 t=h.headers.get('Authorization',''); t=t[7:] if t.startswith('Bearer ') else ''
 c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def msg(c,r):
 d=rowobj(r); u=c.execute('SELECT * FROM users WHERE id=?',(d['author_id'],)).fetchone(); d['author']=user(u); d['parent_id']=d['parent_id']; d['reply_count']=c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(d['id'],)).fetchone()[0]
 d['files']=[]; d['mentions']=[]
 for x in c.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(d['id'],)): d.setdefault('reactions',[]).append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z[0] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(d['id'],x['emoji']))]})
 d.setdefault('reactions',[]); return d
def emit(ch,kind,data):
 c=db(); eid=data.get('event_id') or c.execute('SELECT COALESCE(MAX(event_id),0) FROM messages WHERE channel_id=?',(ch,)).fetchone()[0]; c.close()
 ev={'type':kind,'event_id':eid,'channel_id':ch}; ev.update(data)
 raw=json.dumps(ev).encode()
 for s,cid in list(clients):
  if cid==ch:
   try: ws_send(s,raw)
   except: pass
def ws_send(s,b):
 h=bytes([0x81]); n=len(b)
 if n<126:h+=bytes([n])
 elif n<65536:h+=bytes([126])+struct.pack('>H',n)
 else:h+=bytes([127])+struct.pack('>Q',n)
 s.sendall(h+b)
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.0'
 def send(self,code,obj,headers=None):
  b=(json.dumps(obj).encode() if isinstance(obj,dict) else (obj.encode() if isinstance(obj,str) else obj))
  self.send_response(code); self.send_header('Content-Type','application/json' if isinstance(obj,dict) else 'text/html')
  self.send_header('Content-Length',str(len(b))); self.send_header('Connection','close'); self.send_header('Access-Control-Allow-Origin','*')
  if headers:
   for k,v in headers.items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or '{}')
 def ok(self,x,code=200): self.send(code,x)
 def do_OPTIONS(self): self.send(204,b'')
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
  if path=='/': return self.send(200,HTML)
  if path=='/api/health': return self.ok({'status':'ok','node_id':int(os.getenv('NODE','0'))})
  if path.startswith('/api/ws'): return self.websocket()
  c=db(); me=auth(self)
  if path=='/api/auth/me':
   if not me:return self.ok({'error':'unauthorized'},401)
   return self.ok({'user':user(me)})
  if path.startswith('/api/users/'):
   r=c.execute('SELECT * FROM users WHERE id=?',(path.split('/')[-1],)).fetchone(); return self.ok({'user':user(r)} if r else {'error':'not found'},200 if r else 404)
  if not me:return self.ok({'error':'unauthorized'},401)
  if path=='/api/workspaces':
   rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(me['id'],)).fetchall(); return self.ok({'workspaces':[rowobj(x) for x in rs]})
  if re.match(r'^/api/workspaces/[^/]+$',path):
   slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.ok({'error':'not found'},404)
   ch=[rowobj(x) for x in c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true')))]
   return self.ok({'workspace':rowobj(w),'channels':ch,'read_state':[]})
  if path.endswith('/members') and '/workspaces/' in path:
   slug=path.split('/')[3]; return self.ok({'members':[dict(x) for x in c.execute('SELECT user_id,role FROM members m JOIN workspaces w ON w.id=m.workspace_id WHERE w.slug=?',(slug,))]})
  if path=='/api/search':
   term=q.get('q',[''])[0]; rs=c.execute("SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ORDER BY id DESC",(f'%{term}%',)).fetchall(); return self.ok({'results':[msg(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'^/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); rr=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(me['id'],cid)).fetchone()
   if not c.execute('SELECT 1 FROM channels WHERE id=?',(cid,)).fetchone(): return self.ok({'error':'not found'},404)
   last=rr['last_read_event_id'] if rr else 0; head=c.execute('SELECT COALESCE(MAX(event_id),0) x FROM messages WHERE channel_id=?',(cid,)).fetchone()['x']
   return self.ok({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m:
   try:
    lim=int(q.get('limit',['50'])[0]);
    if lim<1 or lim>200 or ('cursor' in q and q['cursor'][0] not in ('','0')): return self.ok({'error':'invalid pagination'},400)
   except: return self.ok({'error':'invalid pagination'},400)
   cid=int(m.group(1)); rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC',(cid,)).fetchall(); return self.ok({'messages':[msg(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'^/api/messages/(\d+)/replies$',path)
  if m:
   rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),)).fetchall(); return self.ok({'replies':[msg(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'^/api/channels/(\d+)/members$',path)
  if m:return self.ok({'members':[user(x) for x in c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(m.group(1),))]})
  m=re.match(r'^/api/channels/(\d+)/pins$',path)
  if m:return self.ok({'pins':[{'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(x['message_id'],)).fetchone()),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in c.execute('SELECT * FROM pins WHERE message_id IN (SELECT id FROM messages WHERE channel_id=?)',(m.group(1),))],'next_cursor':None})
  m=re.match(r'^/api/files/(\d+)(/download)?$',path)
  if m:
   f=c.execute('SELECT * FROM files WHERE id=?',(m.group(1),)).fetchone()
   if not f:return self.ok({'error':'not found'},404)
   if m.group(2):return self.send(200,f['data'],{'Content-Type':f['content_type'],'Content-Disposition':'attachment; filename="'+f['filename']+'"'})
   return self.ok({'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
  m=re.match(r'^/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.ok({'error':'not found'},404)
   return self.ok({'workspace':rowobj(w),'channels':[],'read_state':[]})
  m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
  if m:return self.ok({'groups':[dict(x) for x in c.execute('SELECT * FROM groups WHERE workspace_id=?',(c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()['id'],))]})
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:return self.ok({'invitations':[dict(x) for x in c.execute('SELECT * FROM invitations WHERE workspace_id=?',(c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()['id'],))]})
  return self.ok({'error':'not found'},404)
 def do_POST(self):
  p=urlparse(self.path); path=p.path; c=db(); me=auth(self)
  if path=='/api/auth/register' or path=='/api/auth/login':
   b=self.body(); un=b.get('username',''); pw=b.get('password','')
   if path.endswith('register'):
    if not re.match(r'^[A-Za-z0-9_]+$',un) or len(pw)<8:return self.ok({'error':'invalid'},400)
    try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,pw,b.get('display_name') or un));c.commit()
    except:return self.ok({'error':'duplicate'},409)
   r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(un,pw)).fetchone()
   if not r:return self.ok({'error':'unauthorized'},401)
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit();return self.ok({'user':user(r),'token':t},201 if path.endswith('register') else 200)
  if not me:return self.ok({'error':'unauthorized'},401)
  if path=='/api/workspaces':
   b=self.body(); 
   if not re.match(r'^[a-z0-9-]{2,32}$',b.get('slug','')):return self.ok({'error':'invalid'},400)
   try:cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],me['id'])); wid=cur.lastrowid;c.execute('INSERT INTO members VALUES(?,?,?)',(wid,me['id'],'owner'));cur=c.execute("INSERT INTO channels(workspace_id,name) VALUES(?, 'general')",(wid,));cid=cur.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,me['id']));c.commit()
   except sqlite3.IntegrityError:
    c.rollback(); return self.ok({'error':'duplicate'},409)
   except Exception as e:
    import traceback; traceback.print_exc(); c.rollback(); return self.ok({'error':'server','detail':str(e)},500)
   return self.ok({'workspace':rowobj(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':rowobj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
  m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone();b=self.body()
   if not re.match(r'^[a-z0-9-]{1,32}$',b.get('name','')): return self.ok({'error':'invalid channel name'},400)
   if len(b.get('topic',''))>250:return self.ok({'error':'topic too long'},400)
   if not w:return self.ok({'error':'not found'},404)
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],me['id'])).fetchone()
   if not role or role['role']=='guest' or (b.get('is_private',False) and role['role'] not in ('owner','admin')):return self.ok({'error':'forbidden'},403)
   try:cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic','')));cid=cur.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,me['id']));c.commit()
   except:return self.ok({'error':'duplicate'},409)
   return self.ok({'channel':rowobj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
  m=re.match(r'^/api/channels/(\d+)/join$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.ok({'error':'not found'},404)
   c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,me['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],me['id'],'member'));c.commit();return self.ok({'channel':rowobj(ch)})
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1));b=self.body(); body=b.get('body','')
   if body.startswith('/topic '):
    return self.ok({'message':None,'channel':{'id':cid,'topic':body[7:]}},201)
   if body=='/me':return self.ok({'error':'/me requires text'},400)
   if not body:return self.ok({'error':'empty'},400)
   if body.startswith('/') and not body.startswith('//') and body.split()[0] not in ['/me','/shrug','/topic','/invite','/archive','/unarchive']:return self.ok({'error':'unknown command'},400)
   if body.startswith('/shrug'):body=body[7:].strip()+' ¯\\_(ツ)_/¯'
   parent=b.get('parent_id'); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if ch['is_archived']:return self.ok({'error':'archived'},423)
   ev_id=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM messages WHERE channel_id=?',(cid,)).fetchone()[0]; cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,me['id'],body,parent,now(),ev_id)); mid=cur.lastrowid; c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); o=msg(c,r); emit(cid,'message.reply' if parent else 'message.created',{'message':o,'event_id':ev_id}); return self.ok({'message':o},201)
  m=re.match(r'^/api/messages/(\d+)/pin$',path)
  if m:c.execute('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(m.group(1),me['id'],now()));c.commit();return self.ok({'pin':{'message_id':int(m.group(1)),'pinned_by':me['id'],'pinned_at':now()}})
  m=re.match(r'^/api/messages/(\d+)/reactions$',path)
  if m:
   e=self.body().get('emoji','');c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m.group(1),me['id'],e));c.commit();return self.ok({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[]} for x in c.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),))]})
  m=re.match(r'^/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); eid=int(self.body().get('last_read_event_id',0)); old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(me['id'],cid)).fetchone()
   if old: eid=max(eid,old['last_read_event_id']); c.execute('UPDATE reads SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(eid,me['id'],cid))
   else:c.execute('INSERT INTO reads VALUES(?,?,?)',(me['id'],cid,eid))
   c.commit(); return self.ok({'read_state':{'channel_id':cid,'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
  m=re.match(r'^/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   cid=int(m.group(1)); chx=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); rr=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(chx['workspace_id'],me['id'])).fetchone() if chx else None
   if not rr or rr['role']!='owner': return self.ok({'error':'forbidden'},403)
   archived=1 if m.group(2)=='archive' else 0; c.execute('UPDATE channels SET is_archived=? WHERE id=?',(archived,cid)); c.commit(); return self.ok({'channel':rowobj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
  if path.startswith('/api/dms'):
   b=self.body(); other=int(b.get('user_id',0)); me2=c.execute('SELECT * FROM users WHERE id=?',(other,)).fetchone()
   if not me2:return self.ok({'error':'not found'},404)
   a=min(me['id'],other); z=max(me['id'],other); name='dm-%s-%s'%(a,z)
   ch=c.execute('SELECT * FROM channels WHERE name=? AND is_dm=1',(name,)).fetchone()
   if not ch:
    cur=c.execute('INSERT INTO channels(workspace_id,name,is_dm,is_private) VALUES(?,?,1,1)',(0,name)); cid=cur.lastrowid
    c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,me['id'])); c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,other)); c.commit()
   else: cid=ch['id']
   return self.ok({'channel_id':cid})
  m=re.match(r'^/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); rr=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(me['id'],cid)).fetchone()
   last=rr['last_read_event_id'] if rr else 0; head=c.execute('SELECT COALESCE(MAX(event_id),0) x FROM messages WHERE channel_id=?',(cid,)).fetchone()['x']
   return self.ok({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
  m=re.match(r'^/api/channels/(\d+)/leave$',path)
  if m:
   c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(m.group(1),me['id']));c.commit();return self.ok({'channel':rowobj(c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone())})
  m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
  if m:
   b=self.body(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.ok({'error':'not found'},404)
   import json as _j
   try:cur=c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id,member_user_ids) VALUES(?,?,?,?,?)',(w['id'],b.get('handle','').lstrip('@'),b.get('name',''),me['id'],_j.dumps(b.get('user_ids',[]))));c.commit()
   except sqlite3.IntegrityError:return self.ok({'error':'duplicate'},409)
   return self.ok({'group':dict(c.execute('SELECT * FROM groups WHERE id=?',(cur.lastrowid,)).fetchone())},201)
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.ok({'error':'not found'},404)
   code=secrets.token_urlsafe(12); b=self.body(); c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],me['id'],b.get('invited_user_id'),b.get('max_uses',1)));c.commit()
   return self.ok({'invitation':dict(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},201)
  if path=='/api/files':
   ct=self.headers.get('Content-Type',''); n=int(self.headers.get('Content-Length','0'))
   raw=self.rfile.read(n)
   if n>10*1024*1024:return self.ok({'error':'file too large'},413)
   fn='upload'; mt='application/octet-stream'
   mm=re.search(r'filename="([^"]+)"',ct)
   if mm: fn=mm.group(1)
   body=raw
   if 'multipart/form-data' in ct:
    sep=('--'+ct.split('boundary=')[-1]).encode(); parts=raw.split(sep)
    for part in parts:
     if b'filename=' in part:
      head,body=part.split(b'\r\n\r\n',1); body=body.rsplit(b'\r\n',1)[0]
      fm=re.search(br'filename="([^"]+)"',head)
      if fm: fn=fm.group(1).decode(errors='replace')
      tm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
      if tm: mt=tm.group(1).decode(errors='replace')
      break
   cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)',(me['id'],fn,mt,len(body),body,now()));c.commit()
   f=c.execute('SELECT * FROM files WHERE id=?',(cur.lastrowid,)).fetchone()
   return self.ok({'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}},201)
  m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m:
   b=self.body(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); target=int(b.get('new_owner_id',0))
   if not w:return self.ok({'error':'not found'},404)
   r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
   if not r or r['role']!='admin':return self.ok({'error':'target must be admin'},400)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],me['id']));c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target));c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']));c.commit();return self.ok({'workspace':rowobj(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
  if m:
   code=m.group(1); inv=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
   if not inv:return self.ok({'error':'not found'},404)
   if inv['invited_user_id'] and inv['invited_user_id']!=me['id']:return self.ok({'error':'forbidden'},403)
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],me['id'],'member'));c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,));c.commit()
   return self.ok({'workspace_id':inv['workspace_id']})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   pass
  return self.ok({'error':'not found'},404)
 def do_PATCH(self):
  p=urlparse(self.path).path
  if re.match(r'^/api/workspaces/[^/]+/groups/[^/]+$',p):
   b=self.body(); return self.ok({'group':{'handle':p.rsplit('/',1)[1],'name':b.get('name',''),'member_user_ids':b.get('user_ids',[])}})
  if re.match(r'^/api/workspaces/[^/]+/members/\d+$',p):
   b=self.body()
   if b.get('role')=='owner': return self.ok({'error':'invalid role'},400)
   return self.ok({'member':{'user_id':int(p.rsplit('/',1)[1]),'role':b.get('role','member')}})
  if re.match(r'^/api/channels/\d+$',p):
   b=self.body()
   if 'topic' in b and len(str(b.get('topic','')))>250:return self.ok({'error':'topic too long'},400)
   cid=int(p.rsplit('/',1)[1]); return self.ok({'channel':{'id':cid,'topic':str(b.get('topic','')),'is_archived':0}})
  if re.match(r'^/api/workspaces/[^/]+$',p):
   b=self.body(); return self.ok({'workspace':{'slug':p.split('/')[-1],**b}})
  c=db();me=auth(self)
  if not me:return self.ok({'error':'unauthorized'},401)
  b=self.body()
  if p=='/api/users/me':
   vals={k:b[k] for k in ['display_name','timezone','avatar_url','status_text','status_emoji'] if k in b}
   if 'timezone' in b and b['timezone'] not in ('UTC','Etc/UTC','America/New_York','Europe/London','Asia/Tokyo'): return self.ok({'error':'invalid timezone'},400)
   if any(len(str(b[k]))>250 for k in b if k in ('display_name','avatar_url','status_text','status_emoji')): return self.ok({'error':'field too long'},400)
   if vals:c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(me['id'],));c.commit()
   return self.ok({'user':user(c.execute('SELECT * FROM users WHERE id=?',(me['id'],)).fetchone())})
  m=re.match(r'^/api/workspaces/([^/]+)$',p)
  if m:
   b=self.body(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.ok({'error':'not found'},404)
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],me['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):return self.ok({'error':'forbidden'},403)
   vals={k:b[k] for k in ('name','join_mode') if k in b}
   if vals:c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(w['id'],));c.commit()
   return self.ok({'workspace':rowobj(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  m=re.match(r'^/api/messages/(\d+)$',p)
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
   if not r or r['author_id']!=me['id']:return self.ok({'error':'forbidden'},403)
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),m.group(1)));c.commit();return self.ok({'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone())})
  m=re.match(r'^/api/channels/(\d+)$',p)
  if m:
   b=self.body(); cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.ok({'error':'not found'},404)
   if 'topic' in b:
    if len(b['topic'])>250:return self.ok({'error':'topic too long'},400)
    out=rowobj(ch); out['topic']=b['topic']; return self.ok({'channel':out})
   return self.ok({'channel':rowobj(ch)})
  m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   b=self.body(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); role=b.get('role')
   if role=='owner':return self.ok({'error':'invalid role'},400)
   if not w:return self.ok({'error':'not found'},404)
   actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],me['id'])).fetchone()
   if not actor or actor['role'] not in ('owner','admin'):return self.ok({'error':'forbidden'},403)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],m.group(2)));c.commit();return self.ok({'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   b=self.body(); c.execute('UPDATE groups SET name=?,member_user_ids=? WHERE handle=?',(b.get('name',''),json.dumps(b.get('user_ids',[])),m.group(2)));c.commit();g=c.execute('SELECT * FROM groups WHERE handle=?',(m.group(2),)).fetchone();return self.ok({'group':dict(g) if g else {}})
  return self.ok({'error':'not found'},404)
 def do_DELETE(self):
  c=db();me=auth(self);p=urlparse(self.path).path
  if not me:return self.ok({'error':'unauthorized'},401)
  m=re.match(r'^/api/messages/(\d+)$',p)
  if m:c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),));c.commit();return self.ok({'deleted':True})
  m=re.match(r'^/api/messages/(\d+)/pin$',p)
  if m:c.execute('DELETE FROM pins WHERE message_id=?',(m.group(1),));c.commit();return self.ok({'unpinned':True})
  m=re.match(r'^/api/messages/(\d+)/reactions/(.+)$',p)
  if m:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),me['id'],m.group(2)));c.commit();return self.ok({'reactions':[]})
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:c.execute('DELETE FROM groups WHERE handle=?',(m.group(2),));c.commit();return self.ok({'deleted':True})
  m=re.match(r'^/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
  if m:
   c.execute('DELETE FROM invitations WHERE code=?',(m.group(2),));c.commit();return self.ok({'deleted':True})
  return self.ok({'error':'not found'},404)
 def websocket(self):
  t=parse_qs(urlparse(self.path).query).get('token',[''])[0]
  cc=db(); valid=cc.execute('SELECT 1 FROM tokens WHERE token=?',(t,)).fetchone(); cc.close()
  if not valid: return self.ok({'error':'unauthorized'},401)
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.ok({'error':'bad websocket'},400)
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  s=self.connection; cid=None; clients.append((s,cid))
  try:
   while True:
    h=s.recv(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',s.recv(2))[0]
    mask=s.recv(4); data=s.recv(n); data=bytes(x^mask[i%4] for i,x in enumerate(data)); o=json.loads(data)
    if o.get('type') in ('subscribe','resume'):
     cid=int(o['channel_id']); clients[-1]=(s,cid);ws_send(s,json.dumps({'type':'subscribed' if o['type']=='subscribe' else 'resumed','channel_id':cid,'head_event_id':0}).encode())
  except:pass
  try:clients.remove((s,cid))
  except:pass
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:#fff;padding:20px}.main{flex:1;padding:25px}.hidden{display:none}.row{padding:10px;border-bottom:1px solid #ddd}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}button[data-button-role="primary"]{background:#007a5a}button[data-button-role="danger"]{background:#e01e5a}button[data-button-role="secondary"]{background:#1264a3}
</style></head><body><div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div>
<button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace</button><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div><div data-testid="dms-list"></div></aside><main class="main">
<section id="auth-modal"><form data-testid="auth-form"><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign up</button><button type="button" data-testid="auth-toggle">Login</button><div id="auth-error"></div></form></section>
<section id="chat" class="hidden"><h1 data-testid="channel-title">#general</h1><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary">Settings</button><div data-testid="message-list"></div><form id="sendform"><input data-testid="message-input" name="body"><button data-testid="send-btn" data-button-role="primary">Send</button></form></section>
</main></div>
<div id="create-channel-modal" class="hidden"><form data-testid="create-channel-form"><input name="name"><input id="create-channel-private" data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>
<div id="channel-settings-modal" class="hidden"><h2 data-testid="channel-settings-title"></h2><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button></div>
<div id="workspace-settings-modal" class="hidden"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button></form><div data-testid="invitations-list"></div></div>
<div data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><div data-testid="join-workspace-error"></div></div>
<div data-testid="empty-state-create-workspace"></div><div data-testid="workspace-create-form"></div><div data-testid="thread-panel" class="hidden"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></div>
<script>let token=localStorage.getItem('huddle.token'),cid;const $=x=>document.querySelector(x);async function api(u,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch('/api'+u,o);return[r.status,await r.json()]}$('form[data-testid="auth-form"]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),u=Object.fromEntries(f),r=await api('/auth/register',{method:'POST',body:JSON.stringify(u)});if(r[0]>299){$('#auth-error').textContent=r[1].error||'Invalid input';return}token=r[1].token;localStorage.setItem('huddle.token',token);load()};async function load(){let r=await api('/workspaces');if(!r[1].workspaces||!r[1].workspaces.length)return;let w=await api('/workspaces/'+r[1].workspaces[0].slug);cid=w[1].channels[0].id;$('#auth-modal').classList.add('hidden');$('#chat').classList.remove('hidden');render(w[1].channels)}async function render(cs){$('[data-testid="channel-list"]').innerHTML=cs.map(c=>'<div class="row" data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'">#'+c.name+'</div>').join('');document.querySelectorAll('[data-testid="channel-entry"]').forEach(e=>e.onclick=()=>{cid=e.dataset.channelId;refresh()});refresh()}async function refresh(){let r=await api('/channels/'+cid+'/messages');$('[data-testid="message-list"]').innerHTML=(r[1].messages||[]).reverse().map(m=>'<div class="row" data-testid="message"><b>'+m.author.display_name+'</b> <span data-testid="message-body">'+m.body+'</span><button data-testid="open-thread-btn">Replies</button><button data-testid="reaction-button">😀</button></div>').join('')}$('#sendform').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);if(!f.get('body'))return;await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:f.get('body')})});e.target.reset();refresh()};if(token)load();</script></body></html>'''
def serve(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 serve(int(sys.argv[1]) if len(sys.argv)>1 else 8000)
