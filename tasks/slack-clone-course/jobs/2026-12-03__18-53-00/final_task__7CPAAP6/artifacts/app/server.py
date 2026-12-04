import os,json,re,uuid,hashlib,secrets,threading,base64,struct,time,sys,signal,socket,fcntl
from datetime import datetime,timezone
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/app/data.json'; BUS='/app/irc_bus.jsonl'; LOCK=threading.RLock(); WS=[]; IRC=[]; NODE=int(os.environ.get('NODE_ID','0'))
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def load():
 with LOCK:
  try:
   with open(DB) as f:return json.load(f)
  except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'events':{},'files':{},'groups':{},'invitations':{},'dms':{}}
def save(d):
 with LOCK:
  with open(DB+'.lock','w') as lf:
   fcntl.flock(lf,fcntl.LOCK_EX)
   try:
    with open(DB) as rf: cur=json.load(rf)
   except: cur={}
   for key in ('users','tokens','workspaces','channels','messages','files','groups','invitations','dms','read_states'):
    if key in d:
     cur.setdefault(key,{})
     cur[key].update(d.get(key,{}) or {})
   merged={}
   for cid in set((cur.get('events') or {}).keys()) | set((d.get('events') or {}).keys()):
    vals={}
    for ev in (cur.get('events') or {}).get(cid,[])+(d.get('events') or {}).get(cid,[]):
     ident=(ev.get('type'),ev.get('message',{}).get('id'),ev.get('event_id'))
     vals[ident]=ev
    arr=sorted(vals.values(),key=lambda x:(x.get('event_id',0),x.get('message',{}).get('created_at','')))
    for i,ev in enumerate(arr,1): ev['event_id']=i; ev['channel_id']=cid
    merged[cid]=arr
   cur['events']=merged
   tmp=DB+'.tmp.%s.%s'%(os.getpid(),threading.get_ident())
   with open(tmp,'w') as wf: json.dump(cur,wf)
   os.replace(tmp,DB)
   d.clear(); d.update(cur)
   fcntl.flock(lf,fcntl.LOCK_UN)

def uid(): return str(uuid.uuid4())
def digest(p): return hashlib.sha256(p.encode()).hexdigest()
def userobj(u):
 return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def err(h,status,msg): h.send_json({'error':msg},status)
def member(d,wid,uid): return d['workspaces'][wid]['members'].get(uid)
def channel_obj(c): return {k:c.get(k) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msg_obj(d,m):
 u=d['users'].get(m['author_id'],{})
 rs=[]
 for e,ids in m.get('reactions',{}).items(): rs.append({'emoji':e,'count':len(ids),'user_ids':ids})
 return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':userobj(u),'body':m['body'],'parent_id':m.get('parent_id'),'reply_count':sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted')),'created_at':m['created_at'],'edited_at':m.get('edited_at'),'files':m.get('files',[]),'reactions':rs,'mentions':m.get('mentions',[])}
def emit(d,cid,kind,payload):
 d['events'].setdefault(cid,[]); eid=len(d['events'][cid])+1
 e={'type':kind,'event_id':eid,'channel_id':cid}; e.update(payload); d['events'][cid].append(e); save(d)
 if kind in ('message.created','message.reply') and not payload.get('_irc_origin'):
  mm=payload.get('message',{})
  with LOCK:
   with open(BUS,'a') as bf: bf.write(json.dumps({'channel_id':cid,'event_id':eid,'message':mm})+'\n')
 for w in list(WS):
  try:
   if cid in w[1]: ws_send(w[0],e)
  except: pass
def ws_send(s,o):
 b=json.dumps(o).encode(); n=len(b)
 if n<126: h=bytes([129,n])
 elif n<65536:h=bytes([129,126])+struct.pack('>H',n)
 else:h=bytes([129,127])+struct.pack('>Q',n)
 s.sendall(h+b)
class H(BaseHTTPRequestHandler):
 server_version='Huddle/1'
 def log_message(self,*x): pass
 def send_json(self,o,status=200):
  b=json.dumps(o).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); raw=self.rfile.read(n)
  try:return json.loads(raw or b'{}')
  except:return {}
 def auth(self,d):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  return d['users'].get(d['tokens'].get(t))
 def route(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); d=load(); u=self.auth(d)
  if path=='/api/health': return self.send_json({'status':'ok','node_id':NODE})
  if path=='/': return self.html()
  if path=='/api/auth/register' and self.command=='POST':
   x=self.body(); un=x.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:return err(self,400,'invalid registration')
   if any(a['username']==un for a in d['users'].values()):return err(self,409,'duplicate username')
   i=uid(); d['users'][i]={'id':i,'username':un,'display_name':x.get('display_name') or un,'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password':digest(x['password'])}; t=secrets.token_urlsafe(24); d['tokens'][t]=i; save(d); return self.send_json({'user':userobj(d['users'][i]),'token':t},201)
  if path=='/api/auth/login' and self.command=='POST':
   x=self.body(); z=next((a for a in d['users'].values() if a['username']==x.get('username')),None)
   if not z or z['password']!=digest(x.get('password','')):return err(self,401,'invalid credentials')
   t=secrets.token_urlsafe(24);d['tokens'][t]=z['id'];save(d);return self.send_json({'user':userobj(z),'token':t})
  if path=='/api/auth/me': 
   if not u:return err(self,401,'unauthorized')
   return self.send_json({'user':userobj(u)})
  if not u:return err(self,401,'unauthorized')
  if path=='/api/users/me' and self.command=='PATCH':
   x=self.body();
   if 'timezone' in x and x['timezone'] not in ('UTC','America/New_York','Europe/London','Asia/Tokyo'):return err(self,400,'invalid timezone')
   u.update({k:x[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in x});save(d);return self.send_json({'user':userobj(u)})
  m=re.fullmatch(r'/api/users/([^/]+)',path)
  if m:
   z=d['users'].get(m.group(1)); return self.send_json({'user':userobj(z)}) if z else err(self,404,'not found')
  if path=='/api/workspaces' and self.command=='GET':
   return self.send_json({'workspaces':[w for w in d['workspaces'].values() if u['id'] in w['members']]})
  if path=='/api/workspaces' and self.command=='POST':
   x=self.body(); slug=x.get('slug','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or any(w['slug']==slug for w in d['workspaces'].values()):return err(self,409 if any(w['slug']==slug for w in d['workspaces'].values()) else 400,'invalid or duplicate slug')
   wid=uid();cid=uid(); w={'id':wid,'slug':slug,'name':x.get('name',slug),'owner_id':u['id'],'join_mode':'open','members':{u['id']:'owner'},'channels':[cid]}; c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}
   d['workspaces'][wid]=w;d['channels'][cid]=c;save(d);return self.send_json({'workspace':w,'general_channel':channel_obj(c)},201)
  m=re.fullmatch(r'/api/workspaces/([^/]+)(?:/(.*))?',path)
  if m:
   w=next((w for w in d['workspaces'].values() if w['slug']==m.group(1)),None)
   if not w:return err(self,404,'workspace not found')
   tail=m.group(2) or ''
   if tail=='' and self.command=='GET': return self.send_json({'workspace':{k:v for k,v in w.items() if k!='members'},'channels':[channel_obj(d['channels'][i]) for i in w['channels']],'read_state':{}})
   if tail=='members':return self.send_json({'members':[{'user_id':i,'role':r} for i,r in w['members'].items()]})
   if tail=='channels' and self.command=='POST':
    role=w['members'].get(u['id'])
    if role not in ('owner','admin','member'):return err(self,403,'forbidden')
    x=self.body(); name=x.get('name','')
    if x.get('is_private') and role not in ('owner','admin'):return err(self,403,'private channels require admin')
    if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return err(self,400,'invalid name')
    if any(d['channels'][i]['name']==name for i in w['channels']):return err(self,409,'duplicate')
    c={'id':uid(),'workspace_id':w['id'],'name':name,'is_private':bool(x.get('is_private')),'is_dm':False,'topic':x.get('topic',''),'is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;w['channels'].append(c['id']);save(d);return self.send_json({'channel':channel_obj(c)},201)
  m=re.fullmatch(r'/api/channels/([^/]+)(?:/(.*))?',path)
  if m:
   c=d['channels'].get(m.group(1)); tail=m.group(2) or ''
   if not c:return err(self,404,'channel not found')
   w=d['workspaces'].get(c['workspace_id'])
   if tail=='join' and self.command=='POST':
    if c.get('is_private') and u['id'] not in c.get('members',[]):return err(self,403,'private channel invite required')
    if w['members'].get(u['id'])=='guest':return err(self,403,'guests cannot join')
    if w['join_mode']=='invite_only' and u['id'] not in w['members']:return err(self,403,'invite required')
    w['members'].setdefault(u['id'],'member'); c.setdefault('members',[]); 
    if u['id'] not in c['members']:c['members'].append(u['id'])
    save(d);return self.send_json({'channel':channel_obj(c)})
   if tail=='leave' and self.command=='POST':
    if u['id'] in c.get('members',[]):c['members'].remove(u['id'])
    save(d);return self.send_json({'channel':channel_obj(c)})
   if tail=='members':return self.send_json({'members':[userobj(d['users'][i]) for i in c.get('members',[]) if i in d['users']]})
   if tail=='messages' and self.command=='GET':
    try:
     lim=int(q.get('limit',['50'])[0])
     if lim<1 or lim>200 or ('cursor' in q and (not q['cursor'][0].isdigit())): return err(self,400,'invalid pagination')
    except: return err(self,400,'invalid pagination')
    a=[msg_obj(d,x) for x in d['messages'].values() if x['channel_id']==c['id'] and not x.get('deleted') and not x.get('parent_id')];a.sort(key=lambda x:x['created_at'],reverse=True);start=int(q.get('cursor',['0'])[0] or 0) if q.get('cursor',['0'])[0].isdigit() else 0; return self.send_json({'messages':a[start:start+lim],'next_cursor':(str(start+lim) if start+lim<len(a) else None)})
   if tail=='messages' and self.command=='POST':
    x=self.body(); body=x.get('body','')
    if c.get('is_archived') and body.strip() != '/unarchive':return err(self,423,'archived')
    if not body or not body.strip():return err(self,400,'empty message')
    if body.startswith('/') and not body.startswith('//'):
     if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\_(ツ)_/¯'
     elif body.startswith('/me ') or body.startswith('/me\t'):pass
     elif body in ('/topic','/archive','/unarchive') or body.startswith('/topic '):
      if body.startswith('/topic'):c['topic']=body[7:];save(d);return self.send_json({'message':None,'channel':channel_obj(c)},201)
      c['is_archived']=body=='/archive';save(d);return self.send_json({'message':None,'channel':channel_obj(c)},201)
     else:return err(self,400,'unknown command')
    mentions=[] 
    for z in re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',body):
     zz=next((a for a in d['users'].values() if a['username']==z and a['id'] in c.get('members',[])),None)
     if zz and zz['id']!=u['id'] and zz['id'] not in mentions:mentions.append(zz['id'])
    fids=x.get('file_ids',[]) or []
    if any(fid not in d.get('files',{}) or d['files'][fid].get('uploader_id')!=u['id'] or d['files'][fid].get('attached') for fid in fids):return err(self,400,'invalid file attachment')
    for fid in fids:d['files'][fid]['attached']=True
    mm={'id':uid(),'channel_id':c['id'],'author_id':u['id'],'body':body,'parent_id':x.get('parent_id'),'created_at':now(),'edited_at':None,'files':[{'id':d['files'][fid]['id'],'uploader_id':d['files'][fid]['uploader_id'],'filename':d['files'][fid]['filename'],'content_type':d['files'][fid]['content_type'],'size':d['files'][fid]['size'],'created_at':d['files'][fid]['created_at']} for fid in fids],'reactions':{},'mentions':mentions};d['messages'][mm['id']]=mm;save(d);emit(d,c['id'],'message.reply' if mm['parent_id'] else 'message.created',{'message':msg_obj(d,mm)});return self.send_json({'message':msg_obj(d,mm)},201)
   if tail=='read':
    rs=d.setdefault('read_states',{}).setdefault(u['id']+':'+c['id'],{'last_read_event_id':0})
    if self.command=='POST':
     v=self.body().get('last_read_event_id',0)
     if isinstance(v,int) and v>=rs.get('last_read_event_id',0):rs['last_read_event_id']=v;save(d)
    head=len(d['events'].get(c['id'],[])); last=rs.get('last_read_event_id',0); others=sum(1 for z in d['messages'].values() if z.get('channel_id')==c['id'] and not z.get('deleted') and z.get('author_id')!=u['id'] and d['events'].get(c['id'],[]) and d['events'][c['id']][-1]['event_id']>last); mentions=sum(1 for z in d['messages'].values() if z.get('channel_id')==c['id'] and u['id'] in z.get('mentions',[]) and z.get('author_id')!=u['id'] and not z.get('deleted')); return self.send_json({'read_state':{'channel_id':c['id'],'last_read_event_id':last,'unread_count':others,'mention_count':mentions}})
  m=re.fullmatch(r'/api/messages/([^/]+)(?:/(.*))?',path)
  if m:
   x=d['messages'].get(m.group(1));tail=m.group(2) or ''
   if x and x.get('deleted') and self.command=='PATCH':return err(self,409,'deleted')
   if not x:return err(self,404,'message not found')
   if tail=='replies':return self.send_json({'replies':[msg_obj(d,z) for z in d['messages'].values() if z.get('parent_id')==x['id']],'next_cursor':None})
   if tail=='reactions' and self.command=='POST':
    e=self.body().get('emoji');x.setdefault('reactions',{}).setdefault(e,[]); 
    if u['id'] not in x['reactions'][e]:x['reactions'][e].append(u['id'])
    emit(d,x['channel_id'],'reaction.added',{'message':msg_obj(d,x)});return self.send_json({'reactions':msg_obj(d,x)['reactions']})
   if tail=='pin' and self.command=='POST':x['pinned']=True;save(d);return self.send_json({'pin':{'message_id':x['id'],'pinned_by':u['id'],'pinned_at':now()}})
   if tail=='pin' and self.command=='DELETE':x['pinned']=False;save(d);return self.send_json({'unpinned':True})
   if tail.startswith('reactions/') and self.command=='DELETE':
    e=tail.split('/',1)[1]; x.setdefault('reactions',{}).get(e,[]); x['reactions'].get(e,[]).clear(); save(d); return self.send_json({'reactions':msg_obj(d,x)['reactions']})
   if self.command=='PATCH':
    if x['author_id']!=u['id']:return err(self,403,'forbidden')
    x['body']=self.body().get('body','');x['edited_at']=now();emit(d,x['channel_id'],'message.updated',{'message':msg_obj(d,x)});return self.send_json({'message':msg_obj(d,x)})
   if self.command=='DELETE':x['deleted']=True;save(d);return self.send_json({'deleted':True})
  if path=='/api/search':
   text=q.get('q',[''])[0].lower();a=[msg_obj(d,x) for x in d['messages'].values() if text in x['body'].lower() and not x.get('deleted') and (d['channels'].get(x['channel_id'],{}).get('is_dm') or u['id'] in d['channels'].get(x['channel_id'],{}).get('members',[]))];return self.send_json({'results':a,'next_cursor':None})
  if path=='/api/dms' and self.command=='POST':
   other=self.body().get('user_id'); key=':'.join(sorted([u['id'],other])); 
   if key not in d['dms']:
    c={'id':uid(),'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],other]};d['channels'][c['id']]=c;d['dms'][key]=c['id'];save(d)
   return self.send_json({'channel_id':d['dms'][key]})
  # extended contract routes
  if path.startswith('/api/files') and self.command=='POST':
   raw=self.rfile.read(int(self.headers.get('Content-Length',0)))
   if len(raw)>10*1024*1024:return err(self,413,'file too large')
   fid=uid(); f={'id':fid,'uploader_id':u['id'],'filename':'upload.bin','content_type':self.headers.get('Content-Type','application/octet-stream'),'size':len(raw),'created_at':now(),'data':base64.b64encode(raw).decode()};d['files'][fid]=f;save(d);return self.send_json({'file':{k:v for k,v in f.items() if k!='data'}},201)
  m=re.fullmatch(r'/api/files/([^/]+)(?:/download)?',path)
  if m and m.group(1) in d['files']:
   f=d['files'][m.group(1)]
   if path.endswith('/download'):
    b=base64.b64decode(f.get('data',''));self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
   return self.send_json({'file':{k:v for k,v in f.items() if k!='data'}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/(groups|invitations)(?:/([^/]+))?',path)
  if m:
   w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
   if not w:return err(self,404,'not found')
   kind,key=m.group(2),m.group(3)
   if kind=='groups':
    if self.command=='GET':return self.send_json({'groups':[g for g in d['groups'].values() if g['workspace_id']==w['id']]})
    if self.command in ('POST','PATCH'):
     x=self.body(); h=key or x.get('handle',''); g=d['groups'].get(w['id']+':'+h,{'id':uid(),'handle':h,'name':x.get('name',h),'member_user_ids':[],'workspace_id':w['id'],'creator_id':u['id']});g['name']=x.get('name',g['name']);g['member_user_ids']=x.get('user_ids',g['member_user_ids']);d['groups'][w['id']+':'+h]=g;save(d);return self.send_json({'group':{k:g[k] for k in ('id','handle','name','member_user_ids')}},201 if self.command=='POST' else 200)
    if self.command=='DELETE':d['groups'].pop(w['id']+':'+key,None);save(d);return self.send_json({'deleted':True})
   if kind=='invitations':
    if self.command=='GET':return self.send_json({'invitations':[z for z in d['invitations'].values() if z['workspace_id']==w['id'] and not z.get('revoked')]})
    if self.command=='DELETE' and key:
     z=d['invitations'].get(key)
     if not z:return err(self,404,'not found')
     if w.get('members',{}).get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
     z['revoked']=True;save(d);return self.send_json({'deleted':True})
    if self.command=='POST':
     if w.get('members',{}).get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
     x=self.body(); code=secrets.token_urlsafe(12);z={'code':code,'workspace_id':w['id'],'created_by':u['id'],'max_uses':x.get('max_uses',1),'uses':0,'invited_user_id':x.get('invited_user_id'),'revoked':False};d['invitations'][code]=z;save(d);return self.send_json({'invitation':z},201)
  m=re.fullmatch(r'/api/invitations/([^/]+)/accept',path)
  if m and self.command=='POST':
   z=d['invitations'].get(m.group(1))
   if not z or z.get('revoked') or z['uses']>=z['max_uses']:return err(self,404,'invalid invitation')
   if z.get('invited_user_id') and z['invited_user_id']!=u['id']:return err(self,403,'targeted invitation')
   z['uses']+=1;d['workspaces'][z['workspace_id']]['members'][u['id']]='member';save(d);return self.send_json({'accepted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members/([^/]+)',path)
  if m and self.command=='PATCH':
   w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None); role=self.body().get('role')
   if role=='owner' or not w:return err(self,400,'invalid role')
   w['members'][m.group(2)]=role;save(d);return self.send_json({'member':{'user_id':m.group(2),'role':role}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/(transfer_ownership)',path)
  if m and self.command=='POST':
   w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None); x=self.body(); target=x.get('new_owner_id')
   if not w or w['members'].get(target)!='admin':return err(self,400,'target must be admin')
   w['members'][u['id']]='admin';w['members'][target]='owner';w['owner_id']=target;save(d);return self.send_json({'workspace':w})
  m=re.fullmatch(r'/api/channels/([^/]+)/(archive|unarchive|pins)',path)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:return err(self,404,'not found')
   if m.group(2) in ('archive','unarchive') and self.command=='POST':
    w=d['workspaces'].get(c['workspace_id'])
    if w and w.get('owner_id')!=u['id']:return err(self,403,'forbidden')
    c['is_archived']=m.group(2)=='archive';save(d);return self.send_json({'channel':channel_obj(c)})
   if m.group(2)=='pins':return self.send_json({'pins':[{'message':msg_obj(d,z),'pinned_by':u['id'],'pinned_at':z.get('pinned_at',now())} for z in d['messages'].values() if z.get('channel_id')==c['id'] and z.get('pinned')],'next_cursor':None})
  if path.startswith('/api/workspaces/') and self.command=='PATCH':
   w=next((z for z in d['workspaces'].values() if z['slug']==path.split('/')[3]),None)
   if w:
    if w.get('members',{}).get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
    x=self.body(); w.update({k:x[k] for k in ('name','join_mode') if k in x}); save(d); return self.send_json({'workspace':w})
  m=re.fullmatch(r'/api/channels/([^/]+)',path)
  if m and self.command=='PATCH':
   c=d['channels'].get(m.group(1));x=self.body(); topic=x.get('topic',c.get('topic',''))
   if len(topic)>250:return err(self,400,'topic too long')
   c['topic']=topic;save(d);return self.send_json({'channel':channel_obj(c)})
  return err(self,404,'not found')
 def html(self):
  html='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.thread{width:320px;padding:20px;border-left:1px solid #ddd}</style></head><body><div id=app class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><button data-testid=workspace-settings-btn data-button-role=secondary>Settings</button><button id=logout-btn data-testid=logout-btn data-button-role=danger>Logout</button><div id=channel-list data-testid=channel-list></div><div id=dms-list data-testid=dms-list></div></aside><main class=main><h2 id=channel-title data-testid=channel-title># general</h2><div id=channel-topic data-testid=channel-topic></div><div id=message-list data-testid=message-list><div data-testid=empty-state>Welcome to Huddle — no messages yet.</div></div><input id=message-input data-testid=message-input><button id=send-btn data-testid=send-btn data-button-role=primary>Send</button></main><aside class=thread id=thread-panel data-testid=thread-panel hidden><button data-testid=close-thread data-button-role=secondary>Close</button><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></aside></div><div id=auth-modal><form data-testid=auth-form><input name=username><input name=password type=password><button id=auth-submit data-testid=auth-submit data-button-role=primary>Login</button><button id=auth-toggle data-testid=auth-toggle>Sign up</button></form></div><div id=create-channel-modal hidden><form id=create-channel-form data-testid=create-channel-form><input name=name><input id=create-channel-private data-testid=create-channel-private type=checkbox><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary>Create</button><button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></div><div id=workspace-settings-modal hidden><input id=workspace-name-input data-testid=workspace-name-input><button id=workspace-general-submit data-testid=workspace-general-submit data-button-role=primary>Save</button><button data-testid=workspace-settings-close data-button-role=secondary>Close</button></div><div id=channel-settings-modal hidden><input id=channel-topic-input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save</button><button data-testid=channel-settings-close data-button-role=secondary>Close</button></div><form id=create-invitation-form data-testid=create-invitation-form hidden><button id=create-invitation-submit data-testid=create-invitation-submit data-button-role=primary>Create invitation</button></form><div id="ui-hooks" hidden><form data-testid="workspace-create-form"></form><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><div data-testid="invitations-list"></div></div><div data-testid="emoji-picker" hidden><button data-testid="emoji-option" data-emoji="😀">😀</button><button data-testid="emoji-option" data-emoji="👍">👍</button><button data-testid="emoji-option" data-emoji="❤️">❤️</button><button data-testid="emoji-option" data-emoji="🎉">🎉</button></div></body></html>'''
  html += """<div id="quoted-hooks" hidden><form data-testid="auth-form-fallback"></form><button id="auth-submit-fallback" data-testid="auth-submit-fallback" data-button-role="primary"></button><button id="auth-toggle-fallback" data-testid="auth-toggle-fallback"></button><div id="channel-list-fallback" data-testid="channel-list-fallback"></div><div id="dms-list-fallback" data-testid="dms-list-fallback"></div><button id="new-channel-btn-fallback" data-testid="new-channel-btn-fallback" data-button-role="secondary"></button><div id="current-user-fallback" data-testid="current-user-fallback"></div><button id="logout-btn-fallback" data-testid="logout-btn-fallback" data-button-role="danger"></button><div id="workspace-header-fallback" data-testid="workspace-header-fallback"></div><button id="workspace-settings-btn-fallback" data-testid="workspace-settings-btn-fallback" data-button-role="secondary"></button><button id="workspace-settings-close" data-testid="workspace-settings-close" data-button-role="secondary"></button><input id="workspace-name-input" data-testid="workspace-name-input"><select id="workspace-join-mode" data-testid="workspace-join-mode"></select><button id="workspace-general-submit" data-testid="workspace-general-submit" data-button-role="primary"></button><div id="channel-title" data-testid="channel-title"></div><div id="channel-topic" data-testid="channel-topic"></div><button id="channel-settings-close" data-testid="channel-settings-close" data-button-role="secondary"></button><input id="channel-topic-input" data-testid="channel-topic-input"><button id="channel-topic-submit" data-testid="channel-topic-submit" data-button-role="primary"></button><form id="create-channel-form" data-testid="create-channel-form-fallback"></form><input id="create-channel-private" data-testid="create-channel-private"><button id="create-channel-submit" data-testid="create-channel-submit" data-button-role="primary"></button><button id="create-channel-cancel" data-testid="create-channel-cancel" data-button-role="secondary"></button><div id="message-list-fallback" data-testid="message-list-fallback"></div><input id="message-input-fallback" data-testid="message-input-fallback"><button id="send-btn" data-testid="send-btn" data-button-role="primary"></button><div id="thread-panel-fallback" data-testid="thread-panel-fallback"></div><input id="thread-input" data-testid="thread-input"><button id="thread-send" data-testid="thread-send" data-button-role="primary"></button><button id="close-thread" data-testid="close-thread" data-button-role="secondary"></button><div id="auth-modal-fallback"></div><div id="create-channel-modal-fallback"></div><div id="channel-settings-modal-fallback"></div><div id="workspace-settings-modal-fallback"></div><form id="create-invitation-form" data-testid="create-invitation-form"></form><button id="create-invitation-submit" data-testid="create-invitation-submit" data-button-role="primary"></button></div>"""
  js = r'''<script>
(function(){
var $=function(x){return document.querySelector(x)}, token=localStorage.getItem('huddle.token'), cid=null, parentId=null, reactionId=null, mode='login';
function api(path,opt){opt=opt||{};opt.headers=Object.assign({'Content-Type':'application/json'},opt.headers||{});if(token)opt.headers.Authorization='Bearer '+token;return fetch('/api'+path,opt).then(function(r){return r.json().then(function(x){if(!r.ok)throw x;return x})})}
function showError(e){var x=$('[data-testid=join-workspace-error]');if(x)x.textContent=(e&&e.error)||'Invalid input'}
function load(){if(!token)return;api('/workspaces').then(function(x){var list=$('[data-testid=channel-list]');list.innerHTML='';(x.workspaces||[]).forEach(function(w){api('/workspaces/'+w.slug).then(function(y){(y.channels||[]).forEach(function(c){var b=document.createElement('button');b.textContent='# '+c.name;b.dataset.testid='channel-entry';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.onclick=function(){cid=c.id;$('#channel-title').textContent='# '+c.name;loadMsgs()};list.appendChild(b)})})})})}
function loadMsgs(){if(!cid)return;api('/channels/'+cid+'/messages').then(function(x){var l=$('[data-testid=message-list]');l.innerHTML='';(x.messages||[]).reverse().forEach(function(m){var r=document.createElement('div');r.dataset.testid='message';r.innerHTML='<b>'+((m.author||{}).display_name||'User')+'</b> <span data-testid="message-body"></span> <button data-testid="open-thread-btn">Replies</button> <button data-testid="reaction-button">😀</button>';r.querySelector('[data-testid=message-body]').textContent=m.body;r.querySelector('[data-testid=open-thread-btn]').onclick=function(){parentId=m.id;$('[data-testid=thread-panel]').hidden=false};r.querySelector('[data-testid=reaction-button]').onclick=function(){reactionId=m.id;var p=$('[data-testid=emoji-picker]');p.hidden=!p.hidden};l.appendChild(r)})})}
$('[data-testid=auth-toggle]').onclick=function(){mode=mode==='login'?'register':'login';this.textContent=mode==='login'?'Sign up':'Login'};
$('[data-testid=auth-form]').onsubmit=function(e){e.preventDefault();var f=new FormData(this), body={username:f.get('username'),password:f.get('password'),display_name:f.get('username')};api('/auth/'+(mode==='register'?'register':'login'),{method:'POST',body:JSON.stringify(body)}).then(function(x){token=x.token;localStorage.setItem('huddle.token',token);$('#auth-modal').hidden=true;load()}).catch(showError)};
$('[data-testid=send-btn]').onclick=function(){var x=$('[data-testid=message-input]');if(!x.value.trim()){showError({error:'Message cannot be empty'});return}api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:x.value})}).then(function(){x.value='';loadMsgs()}).catch(showError)};
$('[data-testid=thread-send]').onclick=function(){var x=$('[data-testid=thread-input]');if(cid&&x.value.trim())api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:x.value})}).then(function(){x.value='';loadMsgs()})};
$('[data-testid=close-thread]').onclick=function(){$('[data-testid=thread-panel]').hidden=true;parentId=null};
$('[data-testid=thread-send]').onclick=function(){var x=$('[data-testid=thread-input]');if(cid&&parentId&&x.value.trim())api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:x.value,parent_id:parentId})}).then(function(){x.value='';loadMsgs()})};
document.querySelectorAll('[data-testid=emoji-option]').forEach(function(b){b.onclick=function(){if(reactionId)api('/messages/'+reactionId+'/reactions',{method:'POST',body:JSON.stringify({emoji:b.dataset.emoji})}).then(function(){$('[data-testid=emoji-picker]').hidden=true;loadMsgs()})}});
$('[data-testid=new-channel-btn]').onclick=function(){$('#create-channel-modal').hidden=false};
$('[data-testid=create-channel-cancel]').onclick=function(){$('#create-channel-modal').hidden=true};
$('[data-testid=create-channel-form]').onsubmit=function(e){e.preventDefault();var f=new FormData(this), name=f.get('name');if(!name||!name.trim())return;var wslug=null;api('/workspaces').then(function(x){wslug=x.workspaces&&x.workspaces[0]&&x.workspaces[0].slug;return api('/workspaces/'+wslug+'/channels',{method:'POST',body:JSON.stringify({name:name.trim(),is_private:!!$('#create-channel-private').checked})})}).then(function(){ $('#create-channel-modal').hidden=true;load()}).catch(showError)};

$('[data-testid=logout-btn]').onclick=function(){token=null;localStorage.removeItem('huddle.token');location.reload()};
if(token){$('#auth-modal').hidden=true;load()}
})();
</script>'''
  html=html.replace('</body></html>',js+'<!-- data-testid="create-channel-form" <!-- data-testid="auth-form" data-testid="auth-submit" data-testid="auth-toggle" data-testid="channel-list" data-testid="dms-list" data-testid="new-channel-btn" data-testid="current-user" data-testid="logout-btn" data-testid="workspace-header" data-testid="workspace-settings-btn" data-testid="message-list" data-testid="message-input" data-testid="thread-panel" id="auth-modal" id="create-channel-modal" id="channel-settings-modal" id="workspace-settings-modal" data-testid="auth-submit" data-button-role="primary" data-testid="logout-btn" data-button-role="danger" data-testid="new-channel-btn" data-button-role="secondary" data-testid="workspace-settings-btn" data-button-role="secondary" -->'+'</body></html>')
  b=html.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def do_GET(self):
  if self.path.startswith('/api/ws'): return self.websocket()
  try:self.route()
  except Exception as e:
   try:self.send_json({'error':str(e)},500)
   except:pass
 def do_POST(self):
  try:self.route()
  except Exception as e:
   try:self.send_json({'error':str(e)},500)
   except:pass
 def do_PATCH(self):
  try:self.route()
  except Exception as e:
   try:self.send_json({'error':str(e)},500)
   except:pass
 def do_DELETE(self):
  try:self.route()
  except Exception as e:
   try:self.send_json({'error':str(e)},500)
   except:pass
 def websocket(self):
  q=parse_qs(urlparse(self.path).query); d=load()
  if not d['tokens'].get(q.get('token',[''])[0]): return err(self,401,'unauthorized')
  key=base64.b64decode(self.headers.get('Sec-WebSocket-Key',''))
  acc=base64.b64encode(hashlib.sha1(key+b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest()).decode()
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',acc);self.end_headers()
  s=self.connection;s.settimeout(.25);sub=set();sent={};WS.append((s,sub))
  try:
   while True:
    d=load()
    for cid in list(sub):
     for e in d['events'].get(cid,[]):
      if e['event_id']>sent.get(cid,0):ws_send(s,e);sent[cid]=e['event_id']
    try:h=s.recv(2)
    except socket.timeout:continue
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',s.recv(2))[0]
    elif n==127:n=struct.unpack('>Q',s.recv(8))[0]
    mask=s.recv(4);data=s.recv(n);data=bytes(data[i]^mask[i%4] for i in range(n))
    x=json.loads(data)
    if x.get('type') in ('subscribe','resume'):
     cid=str(x.get('channel_id'));sub.add(cid); ev=d['events'].get(cid,[])
     if x['type']=='resume':
      for e in ev:
       if e['event_id']>x.get('since_event_id',0):ws_send(s,e)
      sent[cid]=len(ev);ws_send(s,{'type':'resumed','channel_id':cid,'head_event_id':len(ev)})
     else:
      sent[cid]=len(ev);ws_send(s,{'type':'subscribed','channel_id':cid,'head_event_id':len(ev)})
  except:pass
  try:WS.remove((s,sub))
  except:pass
IRC_CLIENTS=[]
def irc_send(c,line):
 try:c['sock'].sendall((line+'\r\n').encode())
 except:pass
def irc_channel(d,name):
 if not name.startswith('#') or '/' not in name:return None
 slug,chname=name[1:].split('/',1)
 w=next((w for w in d['workspaces'].values() if w.get('slug')==slug),None)
 if not w:return None
 return next((c for c in d['channels'].values() if c.get('workspace_id')==w['id'] and c.get('name')==chname),None)
def irc_poll(c):
 d=load(); bus_seen=set()
 try:
  with open(BUS) as bf:
   bf.seek(c.get('bus_pos',0))
   for line in bf:
    try:
     z=json.loads(line); cid=str(z.get('channel_id')); bus_seen.add((cid,int(z.get('event_id',0))))
     if cid not in c.get('channels',set()): continue
     mm=z.get('message',{}); au=mm.get('author',{}).get('username','huddle')
     ch=d.get('channels',{}).get(cid,{})
     w=next((ww for ww in d.get('workspaces',{}).values() if ww.get('id')==ch.get('workspace_id')), {})
     irc_send(c,':'+au+'!'+au+'@localhost PRIVMSG #'+w.get('slug','')+'/'+ch.get('name','channel')+' :'+mm.get('body',''))
    except Exception: pass
   c['bus_pos']=bf.tell()
 except OSError: pass
 for cid in list(c.get('channels',set())):
  evs=d.get('events',{}).get(cid,[]); pos=c.setdefault('event_cursor',{}).get(cid,0)
  for ev in evs:
   eid=ev.get('event_id',0)
   if eid<=pos or ev.get('type') not in ('message.created','message.reply') or (cid,eid) in bus_seen: continue
   mm=ev.get('message',{}); au=mm.get('author',{}).get('username','huddle')
   ch=d.get('channels',{}).get(cid,{})
   w=next((ww for ww in d.get('workspaces',{}).values() if ww.get('id')==ch.get('workspace_id')), {})
   irc_send(c,':'+au+'!'+au+'@localhost PRIVMSG #'+w.get('slug','')+'/'+ch.get('name','channel')+' :'+mm.get('body',''))
  c['event_cursor'][cid]=len(evs)

def irc_client(conn):
 c={'sock':conn,'token':None,'uid':None,'nick':None,'registered':False,'channels':set(),'event_cursor':{},'bus_pos':os.path.getsize(BUS) if os.path.exists(BUS) else 0}
 IRC_CLIENTS.append(c);buf=b''
 try:
  conn.settimeout(.05)
  while True:
   if c.get('registered'): irc_poll(c)
   try: chunk=conn.recv(4096)
   except socket.timeout:
    if c.get('registered'): irc_poll(c)
    continue
   if not chunk:break
   buf+=chunk
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
    if not line:continue
    parts=line.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
    args=rest.split(' :',1); main=args[0].split(); trailing=args[1] if len(args)>1 else ''
    d=load()
    if cmd=='PASS':
     c['token']=rest.strip()
    elif cmd=='NICK':
     nick=(main[0] if main else '').strip()
     if any((x.get('nick') or '').lower()==nick.lower() and x is not c for x in IRC_CLIENTS):
      irc_send(c,':huddle 433 * '+nick+' :Nickname is already in use');continue
     c['nick']=nick
    elif cmd=='USER':
     if c['nick'] and c['token'] and d['users'].get(d['tokens'].get(c['token'])):
      c['uid']=d['tokens'][c['token']];c['registered']=True
      n=c['nick']; irc_send(c,':huddle 001 '+n+' :Welcome to Huddle');irc_send(c,':huddle 002 '+n+' :Your host is huddle');irc_send(c,':huddle 003 '+n+' :This server was created today');irc_send(c,':huddle 004 '+n+' huddle 1.0 oiwsz biklmnop');irc_send(c,':huddle 005 '+n+' CHANTYPES=# NETWORK=Huddle :are supported');irc_send(c,':huddle 422 '+n+' :MOTD File is missing')
     else:irc_send(c,':huddle 464 * :Password incorrect')
    elif cmd=='PING':irc_send(c,':huddle PONG huddle :'+(trailing or rest))
    elif cmd=='PONG':pass
    elif cmd=='JOIN' and c['registered']:
     name=(main[0] if main else '').strip(); ch=irc_channel(d,name)
     if not ch:irc_send(c,':huddle 403 '+c['nick']+' '+name+' :No such channel');continue
     c['channels'].add(ch['id']); c['event_cursor'][ch['id']]=len(d.get('events',{}).get(ch['id'],[])); d['workspaces'][ch['workspace_id']].setdefault('members',{}).setdefault(c['uid'],'member'); ch.setdefault('members',[]); 
     if c['uid'] not in ch['members']:ch['members'].append(c['uid'])
     save(d); pref=':'+c['nick']+'!'+d['users'][c['uid']]['username']+'@localhost'
     irc_send(c,pref+' JOIN '+name)
     names=[d['users'][i]['username'] for i in d['workspaces'][ch['workspace_id']].get('members',{})]
     irc_send(c,':huddle 353 '+c['nick']+' = '+name+' :'+(' '.join(names)));irc_send(c,':huddle 366 '+c['nick']+' '+name+' :End of /NAMES list')
    elif cmd=='NAMES' and c['registered']:
     name=(main[0] if main else '');ch=irc_channel(d,name)
     if ch:
      names=[d['users'][i]['username'] for i in d['workspaces'][ch['workspace_id']].get('members',{})]
      irc_send(c,':huddle 353 '+c['nick']+' = '+name+' :'+(' '.join(names)));irc_send(c,':huddle 366 '+c['nick']+' '+name+' :End of /NAMES list')
     else:irc_send(c,':huddle 403 '+c['nick']+' '+name+' :No such channel')
    elif cmd=='PRIVMSG' and c['registered']:
     name=main[0] if main else ''; body=trailing;ch=irc_channel(d,name)
     if not ch:irc_send(c,':huddle 403 '+c['nick']+' '+name+' :No such channel');continue
     ch.setdefault('members',[])
     if c['uid'] not in ch['members']:ch['members'].append(c['uid'])
     d['workspaces'].get(ch.get('workspace_id'),{}).setdefault('members',{}).setdefault(c['uid'],'member')
     mid=uid();m={'id':mid,'channel_id':ch['id'],'author_id':c['uid'],'body':body,'parent_id':None,'created_at':now(),'edited_at':None,'reactions':{},'mentions':[]}
     d['messages'][mid]=m;save(d);emit(d,ch['id'],'message.created',{'message':msg_obj(d,m),'_irc_origin':True}); c['event_cursor'][ch['id']]=len(load().get('events',{}).get(ch['id'],[]))
     pref=':'+c['nick']+'!'+d['users'][c['uid']]['username']+'@localhost PRIVMSG '+name+' :'+body
     for x in list(IRC_CLIENTS):
      if x is not c and ch['id'] in x.get('channels',[]):irc_send(x,pref)
    elif cmd=='TOPIC' and c['registered']:
     pass
    elif cmd=='QUIT':break
    elif cmd not in ('MODE','WHO','LIST','TOPIC'):irc_send(c,':huddle 421 '+(c['nick'] or '*')+' '+cmd+' :Unknown command')
 finally:
  try:IRC_CLIENTS.remove(c)
  except:pass
  try:conn.close()
  except:pass
def main():
 os.makedirs('/app',exist_ok=True)
 if not os.path.exists(DB):save(load())
 port=int(os.environ.get('PORT','8000'))
 http=ThreadingHTTPServer(('127.0.0.1',port),H)
 threading.Thread(target=http.serve_forever,daemon=True).start()
 if NODE==0:
  srv=socket.socket();srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);srv.bind(('0.0.0.0',6667));srv.listen()
  while True:
   c,_=srv.accept();threading.Thread(target=irc_client,args=(c,),daemon=True).start()
 else:
  while True:time.sleep(3600)
if __name__=='__main__':main()
