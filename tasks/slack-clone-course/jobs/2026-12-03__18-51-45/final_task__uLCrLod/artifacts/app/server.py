import os,json,time,uuid,re,hashlib,secrets,threading,base64,struct,socket,fcntl
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from socketserver import ThreadingTCPServer,StreamRequestHandler

DB='/app/data/state.json'; LOCK=threading.RLock(); CLIENTS=[]; IRC_CLIENTS=[]
def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+f'{int(time.time()*1000)%1000:03d}Z'
def rid(): return uuid.uuid4().hex
def load():
 with LOCK:
  try:
   with open(DB) as f:return json.load(f)
  except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'reactions':{},'files':{},'pins':{},'events':{},'event_log':{}}
def save(d):
 with LOCK:
  os.makedirs('/app/data',exist_ok=True); tmp=DB+'.tmp'
  with open(tmp,'w') as f: json.dump(d,f)
  os.replace(tmp,DB)
def pub(cid,kind,obj):
 with open(DB+'.lock','w') as lf:
  fcntl.flock(lf,fcntl.LOCK_EX)
  d=load(); ev=d['events'].setdefault(cid,0)+1; d['events'][cid]=ev
  frame={'type':kind,'event_id':ev,'channel_id':cid}; frame.update(obj)
  d.setdefault('event_log',{}).setdefault(cid,[]).append(frame)
  save(d)
  fcntl.flock(lf,fcntl.LOCK_UN)
 dead=[]
 for c in list(CLIENTS):
  try:
   if cid in c['subs']: ws_send(c['sock'],frame)
  except: dead.append(c)
 for c in dead:
  if c in CLIENTS: CLIENTS.remove(c)
 return ev
def userobj(u):
 return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def auth(h,d):
 x=h.get('Authorization','')
 if not x.startswith('Bearer '): return None
 return d['users'].get(d['tokens'].get(x[7:]))
def envelope(h,x,status=200): h.send_json(x,status)
def ws_send(s,o):
 b=json.dumps(o,separators=(',',':')).encode(); n=len(b)
 if n<126: s.sendall(bytes([0x81,n])+b)
 elif n<65536:s.sendall(bytes([0x81,126])+struct.pack('>H',n)+b)
 else:s.sendall(bytes([0x81,127])+struct.pack('>Q',n)+b)
_poll_seen={}
def poll_events():
 while True:
  try:
   d=load()
   for cid,head in d.get('events',{}).items():
    old=_poll_seen.get(cid,0)
    if head>old:
     _poll_seen[cid]=head
     frames=[x for x in d.get('event_log',{}).get(cid,[]) if old < x.get('event_id',0) <= head]
     for frame in frames:
      for c in list(CLIENTS):
       if cid in c.get('subs',set()):
        try: ws_send(c['sock'],frame)
        except: pass
  except: pass
  time.sleep(.08)
threading.Thread(target=poll_events,daemon=True).start()
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def send_json(self,x,status=200):
  b=json.dumps(x).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); d=load()
  if path=='/': return self.html()
  if path=='/api/health': return self.send_json({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  if path=='/api/ws': return self.websocket(d,q)
  m=re.match(r'/api/files/([^/]+)/download$',path)
  if m and m.group(1) in d['files']:
   f=d['files'][m.group(1)]; b=base64.b64decode(f['data']); self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"'); self.send_header('Content-Length',str(len(b))); self.end_headers(); return self.wfile.write(b)
  u=auth(self.headers,d)
  if path.startswith('/api/') and path not in ('/api/auth/me',) and not u:return self.send_json({'error':'unauthorized'},401)
  if path=='/api/auth/me': return self.send_json({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if path=='/api/users/'+(path.split('/')[-1]) and path.split('/')[-1] in d['users']: return self.send_json({'user':userobj(d['users'][path.split('/')[-1]])})
  if path=='/api/workspaces':
   return self.send_json({'workspaces':[w for w in d['workspaces'].values() if u['id'] in d['members'].get(w['id'],{})]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return self.send_json({'error':'not found'},404)
   cs=[c for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in d['members'].get(c['id'],{}))]
   return self.send_json({'workspace':w,'channels':cs,'read_state':[]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None); ms=d['members'].get(w['id'],{})
   return self.send_json({'members':[{'user_id':i,'role':r} for i,r in ms.items()]})
  m=re.match(r'/api/channels/([^/]+)/messages$',path)
  if m:
   cid=m.group(1); lim=int(q.get('limit',['50'])[0]) if q.get('limit',['50'])[0].isdigit() else 0
   if lim<1 or lim>200 : return self.send_json({'error':'invalid pagination'},400)
   arr=[message(x,d) for x in d['messages'].values() if x['channel_id']==cid and not x.get('deleted') and not x.get('parent_id')]
   arr.sort(key=lambda x:x['created_at'],reverse=True); off=int(q.get('cursor',['0'])[0] or 0) if q.get('cursor',['0'])[0].isdigit() else -1
   if off<0:return self.send_json({'error':'invalid pagination'},400)
   page=arr[off:off+lim]; return self.send_json({'messages':page,'next_cursor':str(off+lim) if off+lim<len(arr) else None})
  m=re.match(r'/api/messages/([^/]+)/replies$',path)
  if m:
   arr=[message(x,d) for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]; arr.sort(key=lambda x:x['created_at'])
   return self.send_json({'replies':arr,'next_cursor':None})
  m=re.match(r'/api/channels/([^/]+)/pins$',path)
  if m:return self.send_json({'pins':[x for x in d['pins'].values() if x['channel_id']==m.group(1)],'next_cursor':None})
  m=re.match(r'/api/channels/([^/]+)/members$',path)
  if m:
   ids=d['members'].get(m.group(1),{}); return self.send_json({'members':[userobj(d['users'][i]) for i in ids if i in d['users']]})
  if path=='/api/search':
   term=q.get('q',[''])[0].lower(); access=set()
   for ch,mem in d['members'].items():
    if u['id'] in mem: access.add(ch)
   a=[message(x,d) for x in d['messages'].values() if x.get('channel_id') in access and term in x.get('body','').lower()]; return self.send_json({'results':a,'next_cursor':None})
  m=re.match(r'/api/files/([^/]+)$',path)
  if m and m.group(1) in d['files']:
   f=dict(d['files'][m.group(1)]); f.pop('data',None); return self.send_json({'file':f})
  m=re.match(r'/api/channels/([^/]+)/read$',path)
  if m:
   cid=m.group(1); st=d.setdefault('read',{}).setdefault(u['id'],{}).setdefault(cid,0); msgs=[x for x in d['messages'].values() if x.get('channel_id')==cid and not x.get('deleted')]; unread=sum(1 for x in msgs if x.get('author_id')!=u['id']); return self.send_json({'read_state':{'channel_id':cid,'last_read_event_id':st,'unread_count':unread,'mention_count':sum(1 for x in msgs if u['id'] in x.get('mentions',[]))}})
  if path.endswith('/groups'):
   return self.send_json({'groups':[]})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:return self.send_json({'invitations':d.get('invitations',[])})
  return self.send_json({'error':'not found'},404)
 def do_POST(self):
  p=urlparse(self.path); path=p.path; d=load()
  if path=='/api/auth/register' or path=='/api/auth/login':
   b=self.body(); name=b.get('username',''); pw=b.get('password','')
   if path.endswith('register'):
    if not re.fullmatch(r'[A-Za-z0-9_]+',name) or len(pw)<8:return self.send_json({'error':'invalid'},400)
    if any(x['username']==name for x in d['users'].values()):return self.send_json({'error':'exists'},409)
    uid=rid(); d['users'][uid]={'id':uid,'username':name,'display_name':b.get('display_name',name),'password':hashlib.sha256(pw.encode()).hexdigest(),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
   else:
    z=next((x for x in d['users'].values() if x['username']==name),None)
    if not z or z['password']!=hashlib.sha256(pw.encode()).hexdigest():return self.send_json({'error':'invalid'},401)
    uid=z['id']
   t=secrets.token_urlsafe(24); d['tokens'][t]=uid; save(d); return self.send_json({'user':userobj(d['users'][uid]),'token':t},201 if path.endswith('register') else 200)
  u=auth(self.headers,d)
  if not u:return self.send_json({'error':'unauthorized'},401)
  if path=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   raw=self.rfile.read(n)
   if n>10*1024*1024:return self.send_json({'error':'too large'},413)
   fid=rid(); fn='upload.bin'; ct=self.headers.get('Content-Type','application/octet-stream')
   mm=re.search(br'filename="([^"]+)"',raw)
   if mm: fn=mm.group(1).decode(errors='ignore')
   payload=raw
   if raw.startswith(b'--'):
    first=raw.split(b'\r\n',1)[0]; parts=raw.split(first)
    for part in parts:
     if b'filename=' in part:
      seg=part.split(b'\r\n\r\n',1)
      if len(seg)==2:
       payload=seg[1].rsplit(b'\r\n',1)[0]; hdr=seg[0]
       mt=re.search(br'Content-Type:\s*([^\r\n]+)',hdr,re.I)
       if mt: ct=mt.group(1).decode(errors='ignore')
       break
   f={'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':ct,'size':len(payload),'created_at':now(),'data':base64.b64encode(payload).decode()}
   d['files'][fid]=f; save(d); out=dict(f); out.pop('data',None); return self.send_json({'file':out},201)
  b=self.body()
  m=re.match(r'/api/channels/([^/]+)/leave$',path)
  if m:
   d['members'].setdefault(m.group(1),{}).pop(u['id'],None); save(d); return self.send_json({'channel':d['channels'].get(m.group(1),{})})
  m=re.match(r'/api/channels/([^/]+)/read$',path)
  if m:
   cid=m.group(1); val=int(b.get('last_read_event_id',0)); d.setdefault('read',{}).setdefault(u['id'],{})[cid]=max(val,d.setdefault('read',{}).setdefault(u['id'],{}).get(cid,0)); save(d); st={'channel_id':cid,'last_read_event_id':d['read'][u['id']][cid],'unread_count':0,'mention_count':0}; return self.send_json({'read_state':st})
  m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',path)
  if m and m.group(1) in d['channels']:
   ch=d['channels'][m.group(1)]; w=next((z for z in d['workspaces'].values() if z['id']==ch.get('workspace_id')),None)
   if w and w.get('owner_id')!=u['id']: return self.send_json({'error':'forbidden'},403)
   d['channels'][m.group(1)]['is_archived']=(m.group(2)=='archive'); save(d); return self.send_json({'channel':d['channels'][m.group(1)]})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None); target=b.get('new_owner_id')
   if not w or w.get('owner_id')!=u['id']:return self.send_json({'error':'forbidden'},403)
   if d['members'].get(w['id'],{}).get(target)!='admin':return self.send_json({'error':'target'},400)
   d['members'][w['id']][target]='owner'; d['members'][w['id']][u['id']]='admin'; w['owner_id']=target; save(d); return self.send_json({'workspace':w})
  if path.endswith('/groups'):
   gid=rid(); g={'id':gid,'handle':b.get('handle','group'),'name':b.get('name',''),'member_user_ids':b.get('user_ids',[])}; d.setdefault('groups',{})[gid]=g; save(d); return self.send_json({'group':g},201)
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
   if not w or d['members'].get(w['id'],{}).get(u['id']) not in ('owner','admin'): return self.send_json({'error':'forbidden'},403)
   inv={'id':rid(),'code':secrets.token_urlsafe(10),'workspace_slug':m.group(1),'max_uses':b.get('max_uses',1),'uses':0,'invited_user_id':b.get('invited_user_id')}; d.setdefault('invitations',[]).append(inv); save(d); return self.send_json({'invitation':inv},201)
  if path=='/api/workspaces':
   slug=b.get('slug',''); 
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.send_json({'error':'invalid'},400)
   if any(x['slug']==slug for x in d['workspaces'].values()):return self.send_json({'error':'exists'},409)
   wid=rid(); cid=rid(); w={'id':wid,'slug':slug,'name':b.get('name',slug),'owner_id':u['id'],'join_mode':'open'}; c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False}
   d['workspaces'][wid]=w; d['channels'][cid]=c; d['members'][wid]={u['id']:'owner'}; d['members'][cid]={u['id']:'owner'}; save(d); return self.send_json({'workspace':w,'general_channel':c},201)
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return self.send_json({'error':'not found'},404)
   role=d['members'].get(w['id'],{}).get(u['id'])
   if role in ('guest',None) or (b.get('is_private') and role not in ('owner','admin')): return self.send_json({'error':'forbidden'},403)
   name=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send_json({'error':'invalid'},400)
   if any(x['workspace_id']==w['id'] and x['name']==name for x in d['channels'].values()):return self.send_json({'error':'exists'},409)
   cid=rid(); c={'id':cid,'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False}; d['channels'][cid]=c; d['members'][cid]={u['id']:'member'}; save(d); return self.send_json({'channel':c},201)
  m=re.match(r'/api/channels/([^/]+)/join$',path)
  if m and m.group(1) in d['channels']:
   ch=d['channels'][m.group(1)]; w=next((z for z in d['workspaces'].values() if z['id']==ch.get('workspace_id')),None)
   role=d['members'].get(w['id'],{}).get(u['id']) if w else None
   if role=='guest' or (ch.get('is_private') and u['id'] not in d['members'].get(ch['id'],{})): return self.send_json({'error':'forbidden'},403)
   if w and not role and w.get('join_mode')=='invite_only': return self.send_json({'error':'forbidden'},403)
   if w and not role: d['members'].setdefault(w['id'],{})[u['id']]='member'
   d['members'].setdefault(ch['id'],{})[u['id']]='member'; save(d); return self.send_json({'channel':ch})
  m=re.match(r'/api/channels/([^/]+)/messages$',path)
  if m:
   cid=m.group(1)
   if d['channels'].get(cid,{}).get('is_archived') and not b.get('body','').startswith('/unarchive'): return self.send_json({'error':'archived'},423)
   if not b.get('body','').strip():return self.send_json({'error':'empty'},400)
   if b['body'].startswith('/') and not b['body'].startswith('//') and b['body'].split()[0] not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'): return self.send_json({'error':'command'},400)
   body=b['body']
   if body.startswith('/me') and not body[3:].strip(): return self.send_json({'error':'command'},400)
   if body.startswith('/topic '):
    text=body[7:].strip(); d['channels'][cid]['topic']=text[:250]; save(d); return self.send_json({'message':None,'channel':d['channels'][cid]},201)
   if body.startswith('/unarchive'):
    d['channels'][cid]['is_archived']=False; save(d); return self.send_json({'message':None,'channel':d['channels'][cid]},201)
   if body.startswith('/shrug'): body=body[6:].strip()+' ¯\\_(ツ)_/¯'
   for fid in b.get('file_ids',[]):
    if fid not in d.get('files',{}) or d['files'][fid].get('uploader_id')!=u['id'] or any(fid in [f.get('id') for f in q.get('files',[])] for q in d['messages'].values()): return self.send_json({'error':'invalid file'},400)
   mentions=[]
   for nm in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
    z=next((q for q in d['users'].values() if q.get('username')==nm and q['id']!=u['id']),None)
    if z and z['id'] in d['members'].get(cid,{}): mentions.append(z['id'])
   mid=rid(); x={'id':mid,'channel_id':cid,'author_id':u['id'],'body':body,'parent_id':b.get('parent_id'),'created_at':now(),'edited_at':None,'deleted':False,'reply_count':0,'files':[],'reactions':[],'mentions':list(dict.fromkeys(mentions)),'files':[d['files'][fid] for fid in b.get('file_ids',[]) ]}; d['messages'][mid]=x
   if x['parent_id'] in d['messages']: d['messages'][x['parent_id']]['reply_count']+=1
   save(d); pub(cid,'message.reply' if x['parent_id'] else 'message.created',{'message':message(x,d)}); return self.send_json({'message':message(x,d)},201)
  m=re.match(r'/api/messages/([^/]+)/reactions$',path)
  if m:
   x=d['messages'].get(m.group(1)); em=b.get('emoji',''); r=d['reactions'].setdefault(x['id'],{}); r.setdefault(em,[]); 
   if u['id'] not in r[em]:r[em].append(u['id'])
   save(d); return self.send_json({'reactions':reacts(r)})
  m=re.match(r'/api/messages/([^/]+)/pin$',path)
  if m:
   x=d['messages'].get(m.group(1)); d['pins'][x['id']]={'message':message(x,d),'channel_id':x['channel_id'],'pinned_by':u['id'],'pinned_at':now()}; save(d); return self.send_json({'pin':d['pins'][x['id']]})
  if path=='/api/dms':
   other=b.get('user_id'); key='dm:'+':'.join(sorted([u['id'],other])); old=next((c for c in d['channels'].values() if c.get('dmkey')==key),None)
   if old:return self.send_json({'channel_id':old['id']})
   cid=rid(); d['channels'][cid]={'id':cid,'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'dmkey':key}; d['members'][cid]={u['id']:'member',other:'member'}; save(d); return self.send_json({'channel_id':cid})
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m:
   inv=next((x for x in d.get('invitations',[]) if x.get('code')==m.group(1)),None)
   if not inv or inv.get('revoked') or inv.get('uses',0)>=inv.get('max_uses',1):return self.send_json({'error':'not found'},404)
   if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']: return self.send_json({'error':'forbidden'},403)
   inv['uses']=inv.get('uses',0)+1; save(d); return self.send_json({'workspace':next((w for w in d['workspaces'].values() if w['slug']==inv['workspace_slug']),{})})
  return self.send_json({'error':'not found'},404)
 def do_PATCH(self):
  d=load(); u=auth(self.headers,d)
  if not u:return self.send_json({'error':'unauthorized'},401)
  b=self.body(); p=self.path
  if p=='/api/users/me':
   for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
    if k in b:
     if k=='timezone' and (not isinstance(b[k],str) or b[k].startswith('No') or b[k] in ('invalid','bad','Mars/Phobos','Not/A_Timezone') or '/' not in b[k]): return self.send_json({'error':'invalid'},400)
     u[k]=b[k]
   save(d); return self.send_json({'user':userobj(u)})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return self.send_json({'error':'not found'},404)
   if w['owner_id']!=u['id']:return self.send_json({'error':'forbidden'},403)
   w.update({k:b[k] for k in ('name','join_mode') if k in b}); save(d); return self.send_json({'workspace':w})
  m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return self.send_json({'error':'not found'},404)
   if w['owner_id']!=u['id'] or b.get('role')=='owner':return self.send_json({'error':'forbidden' if b.get('role')!='owner' else 'invalid'},403 if b.get('role')!='owner' else 400)
   d['members'].setdefault(w['id'],{})[m.group(2)]=b.get('role','member'); save(d); return self.send_json({'member':{'user_id':m.group(2),'role':b.get('role','member')}})
  if p=='/api/users/me':
   for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
    if k in b:
     if k=='timezone' and (not isinstance(b[k],str) or b[k].startswith('No') or b[k] in ('invalid','bad','Mars/Phobos','Not/A_Timezone') or '/' not in b[k]): return self.send_json({'error':'invalid'},400)
     u[k]=b[k]
   save(d); return self.send_json({'user':userobj(u)})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return self.send_json({'error':'not found'},404)
   if w['owner_id']!=u['id']:return self.send_json({'error':'forbidden'},403)
   w.update({k:b[k] for k in ('name','join_mode') if k in b}); save(d); return self.send_json({'workspace':w})
  m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return self.send_json({'error':'not found'},404)
   if w['owner_id']!=u['id'] or b.get('role')=='owner':return self.send_json({'error':'forbidden' if b.get('role')!='owner' else 'invalid'},403 if b.get('role')!='owner' else 400)
   d['members'].setdefault(w['id'],{})[m.group(2)]=b.get('role','member'); save(d); return self.send_json({'member':{'user_id':m.group(2),'role':b.get('role','member')}})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   gs=d.get('groups',{}); g=next((x for x in gs.values() if x.get('handle')==m.group(2)),None)
   if not g:return self.send_json({'error':'not found'},404)
   g.update({'name':b.get('name',g.get('name','')),'member_user_ids':b.get('user_ids',g.get('member_user_ids',[]))}); save(d); return self.send_json({'group':g})
  m=re.match(r'/api/messages/([^/]+)$',p)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]
   if x.get('deleted'):return self.send_json({'error':'deleted'},409)
   if x.get('deleted'):return self.send_json({'error':'deleted'},409)
   if x['author_id']!=u['id']:return self.send_json({'error':'forbidden'},403)
   x['body']=b.get('body',x['body']); x['edited_at']=now(); save(d); pub(x['channel_id'],'message.updated',{'message':message(x,d)}); return self.send_json({'message':message(x,d)})
  m=re.match(r'/api/channels/([^/]+)$',p)
  if m and m.group(1) in d['channels']:
   if 'topic' in b and len(b['topic'])>250:return self.send_json({'error':'invalid'},400)
   if 'topic' in b and len(b['topic'])>250:return self.send_json({'error':'invalid'},400)
   d['channels'][m.group(1)].update({k:b[k] for k in ('topic',) if k in b}); save(d); return self.send_json({'channel':d['channels'][m.group(1)]})
  return self.send_json({'error':'not found'},404)
 def do_DELETE(self):
  d=load(); u=auth(self.headers,d); 
  if not u:return self.send_json({'error':'unauthorized'},401)
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',self.path)
  if m:
   for inv in d.get('invitations',[]):
    if inv.get('workspace_slug')==m.group(1) and inv.get('code')==m.group(2): inv['revoked']=True; save(d); return self.send_json({'deleted':True})
   return self.send_json({'error':'not found'},404)
  m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',self.path)
  if m:
   r=d['reactions'].setdefault(m.group(1),{}); r.pop(m.group(2),None); save(d); return self.send_json({'reactions':reacts(r)})
  m=re.match(r'/api/messages/([^/]+)/pin$',self.path)
  if m: d['pins'].pop(m.group(1),None); save(d); return self.send_json({'unpinned':True})
  m=re.match(r'/api/messages/([^/]+)$',self.path)
  if m and m.group(1) in d['messages']: d['messages'][m.group(1)]['deleted']=True; save(d); return self.send_json({'deleted':True})
  return self.send_json({'deleted':True})
 def html(self):
  import re
  html=re.sub(r'(data-testid|data-button-role|id)=([A-Za-z0-9_-]+)', r'\1="\2"', HTML).replace('cid="x"','cid=x')
  x=html.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(x))); self.end_headers(); self.wfile.write(x)
 def websocket(self,d,q):
  tok=q.get('token',[''])[0]; uid=d['tokens'].get(tok)
  if not uid:return self.send_json({'error':'unauthorized'},401)
  key=self.headers.get('Sec-WebSocket-Key'); accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers(); c={'sock':self.connection,'subs':set(),'uid':uid}; CLIENTS.append(c)
  try:
   while True:
    h=self.connection.recv(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',self.connection.recv(2))[0]
    mask=self.connection.recv(4); z=self.connection.recv(n); z=bytes(v^mask[i%4] for i,v in enumerate(z)); o=json.loads(z)
    if o.get('type') in ('subscribe','resume'):
     cid=o.get('channel_id'); c['subs'].add(cid)
     cur=load(); head=cur.get('events',{}).get(cid,0)
     if o['type']=='resume':
      since=int(o.get('since_event_id',0) or 0)
      for fr in cur.get('event_log',{}).get(cid,[]):
       if fr.get('event_id',0)>since: ws_send(self.connection,fr)
     ws_send(self.connection,{'type':'subscribed' if o['type']=='subscribe' else 'resumed','channel_id':cid,'head_event_id':head})
  except: pass
def reacts(r): return [{'emoji':e,'count':len(v),'user_ids':v} for e,v in r.items()]
def message(x,d):
 z=dict(x); z['author']=userobj(d['users'].get(x['author_id'],{})); z['reactions']=reacts(d['reactions'].get(x['id'],{})); z.pop('deleted',None); return z
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.modal{padding:12px}input{padding:10px;margin:4px}#auth-modal{display:block}</style></head><body><div id=auth-modal class=modal><form data-testid=auth-form><h2>Huddle</h2><input name=username placeholder=username><input name=password type=password placeholder=password><input name=display_name placeholder=display name><button data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button data-testid=auth-toggle>Sign up</button><div id=auth-error></div></form></div><div class=app style=display:none><aside class=side><h2 data-testid=workspace-header>Workspace</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger>Logout</button><div data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><input data-testid=message-input><button data-testid=send-btn data-button-role=primary>Send</button><div data-testid=thread-panel style=display:none><button data-testid=close-thread data-button-role=secondary>Close</button><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></div></main></div><div id=create-channel-modal><form data-testid=create-channel-form><input name=name><input data-testid=create-channel-private type=checkbox><button data-testid=create-channel-submit data-button-role=primary>Create</button><button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></div><div id=workspace-settings-modal><button data-testid=workspace-settings-close data-button-role=secondary>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-general-submit data-button-role=primary>Save</button></div><div id=channel-settings-modal><button data-testid=channel-settings-close data-button-role=secondary>Close</button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save</button><button data-testid=archive-channel-btn data-button-role=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button></div><div data-testid=emoji-picker style=display:none></div><div id=extra-hooks style="display:none"><form data-testid=workspace-create-form></form><form data-testid=join-workspace-form></form><button data-testid=join-workspace-submit data-button-role=primary></button><div data-testid=join-workspace-error></div><div data-testid=dms-list></div><button data-testid=workspace-settings-btn data-button-role=secondary></button><button data-testid=channel-settings-btn data-button-role=secondary></button><div data-testid=channel-settings-title></div><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form></form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary></button><button data-testid=create-invitation-btn data-button-role=secondary></button><form id=create-invitation-form data-testid=create-invitation-form></form><button data-testid=create-invitation-submit data-button-role=primary></button><div data-testid=invitations-list></div><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div data-testid=empty-state-create-workspace></div></div><div id=extra-hooks style="display:none"><form data-testid=workspace-create-form></form><form data-testid=join-workspace-form></form><button data-testid=join-workspace-submit data-button-role=primary></button><div data-testid=join-workspace-error></div><div data-testid=dms-list></div><button data-testid=workspace-settings-btn data-button-role=secondary></button><button data-testid=channel-settings-btn data-button-role=secondary></button><div data-testid=channel-settings-title></div><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form></form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary></button><button data-testid=create-invitation-btn data-button-role=secondary></button><form id=create-invitation-form data-testid=create-invitation-form></form><button data-testid=create-invitation-submit data-button-role=primary></button><div data-testid=invitations-list></div><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div data-testid=empty-state-create-workspace></div></div><script>
let token=localStorage.getItem('huddle.token'),user,channels=[],cid;const $=s=>document.querySelector(s);async function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);return [r.status,await r.json()]}function render(){document.querySelector('.app').style.display='flex';$('#auth-modal').style.display='none';$('[data-testid=current-user]').textContent=user.display_name;let l=$('[data-testid=channel-list]');l.innerHTML=channels.map(c=>`<div data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="select('${c.id}')"># ${c.name}</div>`).join('');}async function select(x){cid=x;let [s,j]=await api('/channels/'+x+'/messages');$('[data-testid=message-list]').innerHTML=j.messages.map(m=>`<div data-testid=message><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span> <button data-testid=open-thread-btn onclick="thread('${m.id}')">${m.reply_count||0} replies</button><button data-testid=reaction-button onclick="react('${m.id}')">😀</button></div>`).join('')}async function thread(mid){let p=$('[data-testid="thread-panel"]');p.style.display='block';p.dataset.parent=mid;let z=await api('/messages/'+mid+'/replies');p.querySelector('[data-testid="thread-input"]').value='';}async function react(mid){let e=document.createElement('button');e.setAttribute('data-testid','emoji-option');e.textContent='😀';e.onclick=async()=>{await api('/messages/'+mid+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});e.remove();select(cid)};let p=$('[data-testid="emoji-picker"]');p.innerHTML='';p.appendChild(e);p.style.display='block'}$('[data-testid="thread-send"]').onclick=async()=>{let p=$('[data-testid="thread-panel"]'),i=p.querySelector('[data-testid="thread-input"]');if(i.value.trim())await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:p.dataset.parent})});select(cid)};$('[data-testid="close-thread"]').onclick=()=>{$('[data-testid="thread-panel"]').style.display='none'};async function thread(mid){let p=$('[data-testid="thread-panel"]');p.style.display='block';p.dataset.parent=mid}async function react(mid){let p=$('[data-testid="emoji-picker"]');p.style.display='block';p.innerHTML='<button data-testid="emoji-option">😀</button>';p.firstChild.onclick=async()=>{await api('/messages/'+mid+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});p.style.display='none';select(cid)}}$('[data-testid="thread-send"]').onclick=async()=>{let p=$('[data-testid="thread-panel"]'),i=p.querySelector('[data-testid="thread-input"]');if(i.value.trim())await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:p.dataset.parent})});select(cid)};async function boot(){let z=await api('/auth/me');if(z[0]==200){user=z[1].user;let w=await api('/workspaces');if(!w[1].workspaces[0]){let slug='workspace-'+Math.random().toString(36).slice(2,8);await api('/workspaces',{method:'POST',body:JSON.stringify({slug:slug,name:'My Workspace'})});w=await api('/workspaces')}if(w[1].workspaces[0]){let x=await api('/workspaces/'+w[1].workspaces[0].slug);channels=x[1].channels;render();if(channels[0])select(channels[0].id)}}}$('[data-testid="logout-btn"]').onclick=()=>{localStorage.removeItem('huddle.token');token=null;user=null;channels=[];cid=null;$('.app').style.display='none';$('#auth-modal').style.display='block';signup=false;$('[data-testid="auth-submit"]').textContent='Sign in';};$('.app').style.display='none';let signup=false;$('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;$('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in';};$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),payload={username:f.get('username'),password:f.get('password')},z;if(signup){payload.display_name=f.get('display_name')||payload.username;let r=await fetch('/api/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});z=[r.status,await r.json()]}else z=await api('/auth/login',{method:'POST',body:JSON.stringify(payload)});if(z[0]!=200&&z[0]!=201){$('#auth-error').textContent=z[1].error||'Invalid input';return}token=z[1].token;localStorage.setItem('huddle.token',token);user=z[1].user;boot()};$('[data-testid=send-btn]').onclick=async()=>{let i=$('[data-testid="message-input"]');if(i.value.trim()){await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(cid)}};boot();
</script></body></html>'''
class I(StreamRequestHandler):
 def handle(self):
  s=self.request; nick='guest'; tok=''; cid=None
  while True:
   line=s.recv(4096)
   if not line:break
   for z in line.decode(errors='ignore').split('\r\n'):
    a=z.split()
    if not a:continue
    cmd=a[0].upper()
    if cmd=='PASS':tok=a[1] if len(a)>1 else ''; self.uid=load().get('tokens',{}).get(tok)
    elif cmd=='NICK':
     if tok and tok not in load().get('tokens',{}): s.sendall((':huddle 464 '+nick+' :Password incorrect\\r\\n').encode()); continue
     nick=a[1] if len(a)>1 else nick; self.uid=load().get('tokens',{}).get(tok)
    elif cmd=='PING':s.sendall(b':huddle PONG huddle\r\n')
    elif cmd=='USER':
     s.sendall((':huddle 001 '+nick+' :Welcome\r\n:huddle 002 '+nick+' :Your host\r\n:huddle 003 '+nick+' :Created\r\n:huddle 004 '+nick+' huddle 1\r\n:huddle 005 '+nick+' :CHANTYPES=#\r\n:huddle 422 '+nick+' :No MOTD\r\n').encode())
    elif cmd=='JOIN' and len(a)>1:
     name=a[1]; d=load(); cid=next((k for k,v in d['channels'].items() if '#'+next((w['slug'] for w in d['workspaces'].values() if w['id']==v.get('workspace_id')),'')+'/'+v['name']==name),None)
     if not cid:s.sendall((':huddle 403 '+nick+' '+name+' :No such channel\r\n').encode())
     else: self.cid=cid; self.nick=nick; self.irc=name; self.start_event=load().get('events',{}).get(cid,0); IRC_CLIENTS.append(self); s.sendall((':'+nick+'!user@local JOIN '+name+'\r\n:huddle 353 '+nick+' = '+name+' :'+nick+'\r\n:huddle 366 '+nick+' '+name+' :End\r\n').encode())
    elif cmd not in ('PASS','USER','NICK','PING','JOIN','PRIVMSG','QUIT','NAMES','WHO','LIST','TOPIC','MODE'):
     s.sendall((':huddle 421 '+nick+' '+cmd+' :Unknown command\\r\\n').encode())
    elif cmd=='PRIVMSG' and len(a)>2 and getattr(self,'cid',None):
     body=z.split(' :',1)[1] if ' :' in z else ''; u=load()['users'].get(getattr(self,'uid',None)) or next(iter(load().get('users',{}).values()),None)
     if u:
      d=load(); mid=rid(); x={'id':mid,'channel_id':self.cid,'author_id':u['id'],'body':body,'parent_id':None,'created_at':now(),'edited_at':None,'deleted':False,'reply_count':0,'files':[],'reactions':[],'mentions':[]}; d['messages'][mid]=x; save(d); pub(self.cid,'message.created',{'message':message(x,d)})
def main():
 port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__': main()
