import os,json,time,uuid,re,hashlib,base64,threading, mimetypes, socket, struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DATA='/app/data.json'; LOCK='/app/data.lock'
os.makedirs('/app',exist_ok=True)
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    if not os.path.exists(DATA): return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'files':{},'groups':{},'invites':{},'events':{},'dms':{}}
    try:
        with open(DATA) as f:return json.load(f)
    except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'files':{},'groups':{},'invites':{},'events':{},'dms':{}}
def save(d):
    with open(LOCK,'a') as f:
        import fcntl; fcntl.flock(f,fcntl.LOCK_EX)
        with open(DATA+'.tmp','w') as x: json.dump(d,x)
        os.replace(DATA+'.tmp',DATA); fcntl.flock(f,fcntl.LOCK_UN)
def uid(): return uuid.uuid4().hex[:16]
def userobj(u): return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def ok_name(s): return isinstance(s,str) and re.fullmatch(r'[A-Za-z0-9_]+',s or '') is not None
def cursor(i): return base64.urlsafe_b64encode(str(i).encode()).decode()
def decursor(s,n):
    if not s:return 0
    try:
        i=int(base64.urlsafe_b64decode(s.encode()).decode())
        if i<0 or i>n:return None
        return i
    except:return None
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def sendj(self,x,code=200,extra=None):
        b=json.dumps(x).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
        if extra:
            for k,v in extra.items():self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def err(self,c,msg): self.sendj({'error':msg},c)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n)
        try:return json.loads(raw or b'{}')
        except:return {}
    def auth(self,d):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        return d['users'].get(d['tokens'].get(t)),t
    def path(self): return urlparse(self.path)
    def route(self,method,p,q,d,u):
        seg=p.strip('/').split('/')
        if p=='/api/health': return self.sendj({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
        if p=='/api/auth/register' and method=='POST':
            b=self.body(); name=b.get('username',''); pw=b.get('password','')
            if not ok_name(name) or len(pw)<8:return self.err(400,'invalid registration')
            if any(x['username']==name for x in d['users'].values()):return self.err(409,'duplicate username')
            z={'id':uid(),'username':name,'display_name':b.get('display_name') or name,'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password':hashlib.sha256(pw.encode()).hexdigest()}
            d['users'][z['id']]=z; t=uid()+uid();d['tokens'][t]=z['id'];save(d);return self.sendj({'user':userobj(z),'token':t},201)
        if p=='/api/auth/login' and method=='POST':
            b=self.body(); z=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
            if not z or z['password']!=hashlib.sha256(str(b.get('password','')).encode()).hexdigest():return self.err(401,'invalid credentials')
            t=uid()+uid();d['tokens'][t]=z['id'];save(d);return self.sendj({'user':userobj(z),'token':t})
        if p=='/api/auth/me' and method=='GET':
            if not u:return self.err(401,'unauthorized')
            return self.sendj({'user':userobj(u)})
        if not u and p.startswith('/api/'): return self.err(401,'unauthorized')
        if len(seg)>=3 and seg[1]=='users' and seg[2]=='me':
            if method=='PATCH':
                b=self.body()
                if 'timezone' in b and b['timezone'] not in ('UTC','America/New_York','Europe/London'):return self.err(400,'timezone')
                for k in ['display_name','timezone','avatar_url','status_text','status_emoji']:
                    if k in b and len(str(b[k]))>500:return self.err(400,'field too long')
                    if k in b:u[k]=b[k]
                save(d);return self.sendj({'user':userobj(u)})
        if len(seg)==3 and seg[1]=='users' and method=='GET':
            z=d['users'].get(seg[2]); return self.sendj({'user':userobj(z)}) if z else self.err(404,'not found')
        if p=='/api/workspaces' and method=='GET':
            a=[w for w in d['workspaces'].values() if u['id'] in w['members']];return self.sendj({'workspaces':a})
        if p=='/api/workspaces' and method=='POST':
            b=self.body(); slug=b.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.err(400,'slug')
            if any(w['slug']==slug for w in d['workspaces'].values()):return self.err(409,'duplicate')
            wid=uid(); cid=uid(); w={'id':wid,'slug':slug,'name':b.get('name',slug),'owner_id':u['id'],'join_mode':'open','members':[u['id']],'roles':{u['id']:'owner'}}
            c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}
            d['workspaces'][wid]=w;d['channels'][cid]=c;save(d);return self.sendj({'workspace':w,'general_channel':c},201)
        if len(seg)>=3 and seg[1]=='workspaces':
            slug=seg[2]; w=next((x for x in d['workspaces'].values() if x['slug']==slug),None)
            if not w:return self.err(404,'workspace')
            role=w['roles'].get(u['id'])
            if len(seg)==3 and method=='GET':
                cs=[c for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in c['members'])]
                return self.sendj({'workspace':w,'channels':cs,'read_state':[]})
            if len(seg)==3 and method=='PATCH':
                if role not in ('owner','admin'):return self.err(403,'forbidden')
                b=self.body();w.update({k:b[k] for k in ('name','join_mode') if k in b});save(d);return self.sendj({'workspace':w})
            if len(seg)==4 and seg[3]=='members' and method=='GET':return self.sendj({'members':[{'user_id':x,'role':w['roles'].get(x,'member')} for x in w['members']]})
            if len(seg)==4 and seg[3]=='channels' and method=='POST':
                b=self.body()
                if role=='guest' or (b.get('is_private') and role not in ('owner','admin')):return self.err(403,'forbidden')
                name=b.get('name','')
                if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.err(400,'name')
                if any(c['workspace_id']==w['id'] and c['name']==name for c in d['channels'].values()):return self.err(409,'duplicate')
                if len(b.get('topic',''))>250:return self.err(400,'topic')
                c={'id':uid(),'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;save(d);return self.sendj({'channel':c},201)
        if len(seg)>=3 and seg[1]=='channels':
            cid=seg[2];c=d['channels'].get(cid)
            if not c:return self.err(404,'channel')
            w=next((x for x in d['workspaces'].values() if x['id']==c['workspace_id']),None); role=w['roles'].get(u['id'],'')
            if len(seg)==4 and seg[3]=='join' and method=='POST':
                if c['is_private'] or role=='guest':return self.err(403,'forbidden')
                if u['id'] not in w['members']:
                    if w['join_mode']!='open':return self.err(403,'invite required')
                    w['members'].append(u['id']);w['roles'][u['id']]='member'
                if u['id'] not in c['members']:c['members'].append(u['id'])
                save(d);return self.sendj({'channel':c})
            if len(seg)==4 and seg[3]=='leave' and method=='POST':
                if u['id'] in c['members']:c['members'].remove(u['id'])
                save(d);return self.sendj({'channel':c})
            if len(seg)==4 and seg[3]=='members' and method=='GET':return self.sendj({'members':[userobj(d['users'][x]) for x in c['members']]})
            if len(seg)==3 and method=='PATCH':
                if u['id'] not in c['members'] and role!='owner':return self.err(403,'forbidden')
                b=self.body()
                if len(b.get('topic',''))>250:return self.err(400,'topic')
                c['topic']=b.get('topic',c['topic']);save(d);return self.sendj({'channel':c})
            if len(seg)==4 and seg[3] in ('archive','unarchive') and method=='POST':
                if role!='owner':return self.err(403,'forbidden')
                c['is_archived']=seg[3]=='archive';save(d);return self.sendj({'channel':c})
            if len(seg)==4 and seg[3]=='messages':
                if u['id'] not in c['members'] and not c['is_dm']:return self.err(403,'join required')
                if method=='GET':
                    arr=[m for m in d['messages'].values() if m['channel_id']==cid and not m.get('deleted') and not m.get('parent_id')]
                    arr.sort(key=lambda x:x['created_at'],reverse=True); lim=int(q.get('limit',['50'])[0]);start=decursor(q.get('cursor',[''])[0],len(arr))
                    if start is None or lim<1 or lim>200:return self.err(400,'pagination')
                    out=arr[start:start+lim];return self.sendj({'messages':out,'next_cursor':cursor(start+lim) if start+lim<len(arr) else None})
                if method=='POST':
                    b=self.body(); text=b.get('body','')
                    if c['is_archived'] and text!='/unarchive':return self.err(423,'archived')
                    if not text:return self.err(400,'empty')
                    if text.startswith('/') and not text.startswith('//'):
                        if text=='/shrug':text='¯\\_(ツ)_/¯'
                        elif text.startswith('/shrug '):text=text[7:]+' ¯\\_(ツ)_/¯'
                        elif text=='/me' or text.startswith('/me '): 
                            if text=='/me': return self.err(400,'/me requires text')
                        elif text.startswith('/topic '):
                            if u['id'] not in c.get('members',[]): return self.err(403,'forbidden')
                            topic=text[7:]
                            if len(topic)>250:return self.err(400,'topic')
                            c['topic']=topic;save(d);return self.sendj({'message':None,'channel':c},201)
                        elif text=='/archive':
                            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
                            c['is_archived']=True;save(d);return self.sendj({'message':None,'channel':c},201)
                        elif text=='/unarchive':
                            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
                            c['is_archived']=False;save(d);return self.sendj({'message':None,'channel':c},201)
                        elif text.startswith('/invite '):
                            name=text[8:].strip().lstrip('@'); z=next((x for x in d['users'].values() if x['username']==name),None)
                            if not z:return self.err(404,'user')
                            if z['id'] not in w['members']:w['members'].append(z['id']);w['roles'][z['id']]='member'
                            if z['id'] not in c['members']:c['members'].append(z['id'])
                            save(d);return self.sendj({'message':None,'invited_user':userobj(z)},201)
                        elif text.startswith('/') and not text.startswith('//'):return self.err(400,'unknown command')
                    mid=uid();m={'id':mid,'channel_id':cid,'author_id':u['id'],'author':userobj(u),'body':text,'parent_id':b.get('parent_id'),'reply_count':0,'created_at':now(),'edited_at':None,'files':[],'reactions':[],'mentions':[]}
                    mentioned=[]
                    for token in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)', text):
                        if token=='channel':
                            mentioned += [x for x in c.get('members',[]) if x!=u['id']]
                        elif token=='here':
                            mentioned += [x for x in c.get('members',[]) if x!=u['id']]
                        else:
                            z=next((x for x in d['users'].values() if x['username']==token and x['id'] in c.get('members',[])),None)
                            if z and z['id']!=u['id']: mentioned.append(z['id'])
                    m['mentions']=list(dict.fromkeys(mentioned))
                    d['messages'][mid]=m
                    if m['parent_id'] in d['messages']:d['messages'][m['parent_id']]['reply_count']+=1
                    ev=d['events'].setdefault(cid,[]);m['event_id']=len(ev)+1;ev.append({'type':'message.reply' if m['parent_id'] else 'message.created','event_id':m['event_id'],'channel_id':cid,'message':m});save(d);broadcast(cid,ev[-1]);return self.sendj({'message':m},201)
        if len(seg)>=3 and seg[1]=='messages':
            mid=seg[2];m=d['messages'].get(mid)
            if not m:return self.err(404,'message')
            c=d['channels'][m['channel_id']];w=next(x for x in d['workspaces'].values() if x['id']==c['workspace_id'])
            if len(seg)==3 and method=='PATCH':
                if m['author_id']!=u['id']:return self.err(403,'forbidden')
                if m.get('deleted'):return self.err(409,'deleted')
                m['body']=self.body().get('body','');m['edited_at']=now();save(d);return self.sendj({'message':m})
            if len(seg)==3 and method=='DELETE':
                if m['author_id']!=u['id'] and w['owner_id']!=u['id']:return self.err(403,'forbidden')
                m['deleted']=True;save(d);return self.sendj({'deleted':True})
            if len(seg)==4 and seg[3]=='replies' and method=='GET':
                a=[x for x in d['messages'].values() if x.get('parent_id')==mid and not x.get('deleted')];a.sort(key=lambda x:x['created_at']);return self.sendj({'replies':a,'next_cursor':None})
            if len(seg)==4 and seg[3]=='reactions' and method=='POST':
                if c['is_archived']:return self.err(423,'archived')
                e=self.body().get('emoji','');r=next((x for x in m['reactions'] if x['emoji']==e),None)
                if not r:r={'emoji':e,'count':0,'user_ids':[]};m['reactions'].append(r)
                if u['id'] not in r['user_ids']:r['user_ids'].append(u['id']);r['count']+=1
                save(d);return self.sendj({'reactions':m['reactions']})
            if len(seg)==5 and seg[3]=='reactions' and method=='DELETE':
                e=seg[4]
                for r in m['reactions']:
                    if r['emoji']==e and u['id'] in r['user_ids']:r['user_ids'].remove(u['id']);r['count']-=1
                save(d);return self.sendj({'reactions':m['reactions']})
        if p=='/api/dms' and method=='POST':
            x=d['users'].get(self.body().get('user_id'))
            if not x:return self.err(404,'user')
            key=':'.join(sorted([u['id'],x['id']]))
            if key in d['dms']:return self.sendj({'channel_id':d['dms'][key]})
            cid=uid();d['dms'][key]=cid;d['channels'][cid]={'id':cid,'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],x['id']]};save(d);return self.sendj({'channel_id':cid})
        if len(seg)>=4 and seg[1]=='channels' and seg[3]=='read':
            c=d['channels'].get(seg[2])
            if not c:return self.err(404,'channel')
            if u['id'] not in c.get('members',[]):return self.err(403,'forbidden')
            states=d.setdefault('read_states',{}); key=u['id']+':'+c['id']
            st=states.setdefault(key,{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
            if method=='POST':
                try: v=int(self.body().get('last_read_event_id',0))
                except: return self.err(400,'event id')
                if v>st['last_read_event_id']:st['last_read_event_id']=v
                save(d)
            return self.sendj({'read_state':st})
        if len(seg)>=4 and seg[1]=='channels' and seg[3]=='pins' and method=='GET':
            c=d['channels'].get(seg[2])
            if not c:return self.err(404,'channel')
            if u['id'] not in c.get('members',[]):return self.err(403,'forbidden')
            pins=d.setdefault('pins',{}).get(c['id'],[]); pins=list(reversed(pins))
            try: lim=int(q.get('limit',['50'])[0])
            except: return self.err(400,'pagination')
            start=decursor(q.get('cursor',[''])[0],len(pins))
            if start is None or lim<1 or lim>200:return self.err(400,'pagination')
            out=pins[start:start+lim];return self.sendj({'pins':out,'next_cursor':cursor(start+lim) if start+lim<len(pins) else None})
        if len(seg)>=4 and seg[1]=='workspaces' and seg[3]=='groups':
            w=next((x for x in d['workspaces'].values() if x['slug']==seg[2]),None)
            if not w:return self.err(404,'workspace')
            if u['id'] not in w.get('members',[]):return self.err(403,'forbidden')
            groups=d.setdefault('groups',{})
            if len(seg)==4 and method=='GET':return self.sendj({'groups':[g for g in groups.values() if g['workspace_id']==w['id']]})
            if len(seg)==4 and method=='POST':
                b=self.body(); h=b.get('handle','')
                if not re.fullmatch(r'[a-z0-9_-]{2,32}',h):return self.err(400,'handle')
                if any(g['workspace_id']==w['id'] and g['handle']==h for g in groups.values()):return self.err(409,'duplicate')
                g={'id':uid(),'workspace_id':w['id'],'handle':h,'name':b.get('name',h),'member_user_ids':[x for x in b.get('user_ids',[]) if x in w['members']],'creator_id':u['id']}
                groups[g['id']]=g;save(d);return self.sendj({'group':g},201)
            if len(seg)==5:
                g=next((x for x in groups.values() if x['workspace_id']==w['id'] and x['handle']==seg[4]),None)
                if not g:return self.err(404,'group')
                if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return self.err(403,'forbidden')
                if method=='PATCH':
                    b=self.body();g['name']=b.get('name',g['name']);g['member_user_ids']=[x for x in b.get('user_ids',g['member_user_ids']) if x in w['members']];save(d);return self.sendj({'group':g})
                if method=='DELETE':del groups[g['id']];save(d);return self.sendj({'deleted':True})
        if len(seg)>=4 and seg[1]=='workspaces' and seg[3]=='invitations':
            w=next((x for x in d['workspaces'].values() if x['slug']==seg[2]),None)
            if not w:return self.err(404,'workspace')
            role=w.get('roles',{}).get(u['id'])
            if role not in ('owner','admin'):return self.err(403,'forbidden')
            invites=d.setdefault('invites',{})
            if len(seg)==4 and method=='GET':
                t=time.time(); a=[x for x in invites.values() if x['workspace_id']==w['id'] and not x.get('revoked') and x['uses']<x['max_uses'] and x['expires_at']>t]
                return self.sendj({'invitations':a})
            if len(seg)==4 and method=='POST':
                b=self.body(); code=uid()+uid()
                inv={'code':code,'workspace_id':w['id'],'created_by':u['id'],'invited_user_id':b.get('invited_user_id'),'invited_username':b.get('invited_username'),'max_uses':int(b.get('max_uses',1)),'uses':0,'expires_at':time.time()+int(b.get('expires_in_seconds',604800))}
                invites[code]=inv;save(d);return self.sendj({'invitation':inv},201)
            if len(seg)==5 and method=='DELETE':
                z=invites.get(seg[4])
                if not z or z['workspace_id']!=w['id']:return self.err(404,'invitation')
                z['revoked']=True;save(d);return self.sendj({'deleted':True})
        if len(seg)==4 and seg[1]=='invitations' and seg[3]=='accept' and method=='POST':
            z=d.setdefault('invites',{}).get(seg[2])
            if not z or z.get('revoked') or z['uses']>=z['max_uses'] or z['expires_at']<=time.time():return self.err(404,'invitation')
            if z.get('invited_user_id') and z['invited_user_id']!=u['id']:return self.err(403,'targeted invitation')
            w=d['workspaces'].get(z['workspace_id'])
            if u['id'] not in w['members']:w['members'].append(u['id']);w['roles'][u['id']]='member'
            z['uses']+=1;save(d);return self.sendj({'workspace':w})
        if len(seg)==5 and seg[1]=='workspaces' and seg[3]=='members' and method=='PATCH':
            w=next((x for x in d['workspaces'].values() if x['slug']==seg[2]),None)
            if not w:return self.err(404,'workspace')
            actor=w.get('roles',{}).get(u['id']); target=seg[4]; role=self.body().get('role')
            if role not in ('admin','member','guest'):return self.err(400,'role')
            if actor not in ('owner','admin') or target==w['owner_id'] or (actor=='admin' and w['roles'].get(target)=='admin'):return self.err(403,'forbidden')
            w['roles'][target]=role;save(d);return self.sendj({'member':{'user_id':target,'role':role}})
        if len(seg)==4 and seg[1]=='workspaces' and seg[3]=='transfer_ownership' and method=='POST':
            w=next((x for x in d['workspaces'].values() if x['slug']==seg[2]),None)
            if not w:return self.err(404,'workspace')
            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
            target=self.body().get('new_owner_id')
            if w['roles'].get(target)!='admin':return self.err(400,'target must be admin')
            w['roles'][u['id']]='admin';w['roles'][target]='owner';w['owner_id']=target;save(d);return self.sendj({'workspace':w})
        if len(seg)==4 and seg[1]=='messages' and seg[3]=='pin' and method in ('POST','DELETE'):
            m=d['messages'].get(seg[2])
            if not m:return self.err(404,'message')
            c=d['channels'][m['channel_id']]
            if u['id'] not in c.get('members',[]):return self.err(403,'forbidden')
            pins=d.setdefault('pins',{}).setdefault(c['id'],[])
            if method=='DELETE':
                d['pins'][c['id']]=[x for x in pins if x['message']['id']!=m['id']];save(d);return self.sendj({'unpinned':True})
            if not any(x['message']['id']==m['id'] for x in pins):
                pins.append({'message':m,'pinned_by':u['id'],'pinned_at':now()})
            save(d);return self.sendj({'pin':next(x for x in pins if x['message']['id']==m['id'])})
        if len(seg)>=3 and seg[1]=='files' and method=='GET':
            z=d.setdefault('files',{}).get(seg[2])
            if not z:return self.err(404,'file')
            if len(seg)==4 and seg[3]=='download':
                raw=base64.b64decode(z.get('data',''));self.send_response(200);self.send_header('Content-Type',z.get('content_type','application/octet-stream'));self.send_header('Content-Disposition','attachment; filename="'+z['filename']+'"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
            return self.sendj({'file':{k:v for k,v in z.items() if k!='data'}})
        if p=='/api/search' and method=='GET':
            text=q.get('q',[''])[0].lower();a=[m for m in d['messages'].values() if text in m['body'].lower() and not m.get('deleted')];a.sort(key=lambda x:x['created_at'],reverse=True);return self.sendj({'results':a[:int(q.get('limit',['50'])[0])],'next_cursor':None})
        return self.err(404,'not found')
    def do_GET(self):
        if self.path=='/':return self.html()
        if self.path.startswith('/api/ws'):return self.ws()
        d=load();u,_=self.auth(d);x=urlparse(self.path);self.route('GET',x.path,parse_qs(x.query),d,u)
    def do_POST(self):
        d=load();u,_=self.auth(d);x=urlparse(self.path)
        if x.path=='/api/files':
            if not u:return self.err(401,'unauthorized')
            try:
                n=int(self.headers.get('Content-Length','0'))
                if n>10*1024*1024:return self.err(413,'file too large')
                raw=self.rfile.read(n);ct=self.headers.get('Content-Type','');boundary=ct.split('boundary=')[-1].encode()
                parts=raw.split(b'--'+boundary);part=next((z for z in parts if b'filename=' in z),b'')
                head,dat=part.split(b'\r\n\r\n',1);dat=dat.rsplit(b'\r\n',1)[0]
                m=re.search(br'filename="([^"]*)"',head);fn=(m.group(1).decode(errors='ignore') if m else 'upload')
                mt=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I);mime=(mt.group(1).decode() if mt else 'application/octet-stream')
                z={'id':uid(),'uploader_id':u['id'],'filename':fn,'content_type':mime,'size':len(dat),'created_at':now(),'data':base64.b64encode(dat).decode()}
                d.setdefault('files',{})[z['id']]=z;save(d);return self.sendj({'file':{k:v for k,v in z.items() if k!='data'}},201)
            except Exception:return self.err(400,'invalid multipart')
        self.route('POST',x.path,parse_qs(x.query),d,u)
    def do_PATCH(self): d=load();u,_=self.auth(d);x=urlparse(self.path);self.route('PATCH',x.path,parse_qs(x.query),d,u)
    def do_DELETE(self): d=load();u,_=self.auth(d);x=urlparse(self.path);self.route('DELETE',x.path,parse_qs(x.query),d,u)
    def html(self):
        s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}.p{background:#007a5a}.d{background:#e01e5a}.s{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0f40;color:white;padding:20px}.main{flex:1;padding:24px}input{padding:10px;margin:4px}#auth-modal{padding:30px}.hidden{display:none}.row{padding:12px;border-bottom:1px solid #ddd}</style></head><body><div id=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><div data-testid=channel-list></div><button class=s data-button-role=secondary data-testid=new-channel-btn>New channel</button><button class=d data-button-role=danger data-testid=logout-btn>Logout</button></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><input data-testid=message-input><button class=p data-button-role=primary data-testid=send-btn>Send</button><div data-testid=thread-panel class=hidden><input data-testid=thread-input><button class=p data-button-role=primary data-testid=thread-send>Reply</button><button class=s data-button-role=secondary data-testid=close-thread>Close</button></div><div data-testid=emoji-picker class=hidden><button data-testid=emoji-option>👍</button></div></main></div><div id=workspace-settings-modal class=hidden><button class=s data-button-role=secondary data-testid=workspace-settings-close>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button class=p data-button-role=primary data-testid=workspace-general-submit>Save</button></div><div id=channel-settings-modal class=hidden><h3 data-testid=channel-settings-title>Channel settings</h3><button class=s data-button-role=secondary data-testid=channel-settings-close>Close</button><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button class=p data-button-role=primary data-testid=channel-add-member-submit>Add</button></form><input data-testid=channel-topic-input><button class=p data-button-role=primary data-testid=channel-topic-submit>Save topic</button><button class=d data-button-role=danger data-testid=archive-channel-btn>Archive</button><button class=s data-button-role=secondary data-testid=unarchive-channel-btn>Unarchive</button></div><form data-testid=workspace-create-form class=hidden><input name=slug><input name=name><button class=p data-button-role=primary data-testid=workspace-general-submit>Create workspace</button></form><form data-testid=join-workspace-form class=hidden><input name=code><button class=p data-button-role=primary data-testid=join-workspace-submit>Join</button><span data-testid=join-workspace-error></span></form><div data-testid=empty-state-create-workspace></div><div data-testid=dms-list></div><button class=s data-button-role=secondary data-testid=workspace-settings-btn>Workspace settings</button><button class=s data-button-role=secondary data-testid=channel-settings-btn>Channel settings</button><form data-testid=create-invitation-form class=hidden><button class=p data-button-role=primary data-testid=create-invitation-submit>Create invitation</button></form><button class=s data-button-role=secondary data-testid=create-invitation-btn>Invite</button><div data-testid=invitations-list></div><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div id=auth-modal><form data-testid=auth-form><input name=username placeholder=username><input name=password type=password placeholder=password><button class=p data-button-role=primary data-testid=auth-submit>Sign in</button><button type=button class=s data-button-role=secondary data-testid=auth-toggle>Sign up</button></form></div><div id=create-channel-modal class=hidden><form data-testid=create-channel-form><input name=name><button class=p data-button-role=primary data-testid=create-channel-submit>Create</button><button class=s data-button-role=secondary data-testid=create-channel-cancel>Cancel</button></form></div><script>
const $=x=>document.querySelector(x);let token=localStorage.getItem('huddle.token'),signup=false;
$('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;$('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in'};
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),r=await fetch('/api/auth/'+(signup?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))});let x=await r.json();if(!r.ok){alert(x.error||'Invalid input');return}token=x.token;localStorage.setItem('huddle.token',token);location.reload()};
async function boot(){if(!token)return;$('#auth-modal').classList.add('hidden');let h={Authorization:'Bearer '+token},me=await (await fetch('/api/auth/me',{headers:h})).json();$('[data-testid=current-user]').textContent=me.user.display_name;let w=await (await fetch('/api/workspaces',{headers:h})).json();if(w.workspaces[0]){let z=await (await fetch('/api/workspaces/'+w.workspaces[0].slug,{headers:h})).json();z.channels.forEach(c=>{let b=document.createElement('button');b.className='s';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.dataset.testid='channel-entry';b.textContent='# '+c.name;b.onclick=()=>load(c);$('[data-testid=channel-list]').append(b)});if(z.channels[0])load(z.channels[0])}}
async function load(c){$('[data-testid=channel-title]').textContent='# '+c.name;$('[data-testid=channel-topic]').textContent=c.topic;let x=await (await fetch('/api/channels/'+c.id+'/messages',{headers:{Authorization:'Bearer '+token}})).json();$('[data-testid=message-list]').innerHTML=x.messages.map(m=>'<div class=row data-testid=message><b>'+m.author.display_name+'</b> <span data-testid=message-body>'+m.body+'</span><button data-testid=open-thread-btn>Replies</button></div>').join('')}
$('[data-testid=send-btn]').onclick=()=>{let c=document.querySelector('[data-channel-id]');if(c)fetch('/api/channels/'+c.dataset.channelId+'/messages',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({body:$('[data-testid=message-input]').value})}).then(()=>location.reload())};boot();
</script></body></html>'''
        b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
    def ws(self):
        d=load();q=parse_qs(urlparse(self.path).query);u,_=self.auth(d)
        if not u and q.get('token'): u=d['users'].get(d['tokens'].get(q['token'][0].replace('Bearer ','',1)))
        if not u:return self.send_response(401)
        key=self.headers.get('Sec-WebSocket-Key')
        if not key:return self.send_response(400)
        acc=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',acc);self.end_headers()
        self.connection.settimeout(.35);subs={};closed=False
        def frame(obj):
            out=json.dumps(obj,separators=(',',':')).encode();n=len(out)
            if n<126:h=b'\x81'+bytes([n])
            elif n<65536:h=b'\x81\x7e'+struct.pack('>H',n)
            else:h=b'\x81\x7f'+struct.pack('>Q',n)
            self.wfile.write(h+out);self.wfile.flush()
        def readmsg():
            h=self.rfile.read(2)
            if not h:return None
            op=h[0]&15;n=h[1]&127
            if op==8:return None
            if n==126:n=struct.unpack('>H',self.rfile.read(2))[0]
            elif n==127:n=struct.unpack('>Q',self.rfile.read(8))[0]
            mask=self.rfile.read(4);raw=self.rfile.read(n)
            return json.loads(bytes(v^mask[i%4] for i,v in enumerate(raw)))
        while not closed:
            try:
                z=readmsg()
                if z is not None:
                    typ=z.get('type');cid=str(z.get('channel_id'));ev=load().get('events',{}).get(cid,[])
                    if typ=='subscribe':
                        subs[cid]=len(ev);frame({'type':'subscribed','channel_id':z.get('channel_id'),'head_event_id':len(ev)})
                    elif typ=='resume':
                        since=int(z.get('since_event_id',0));subs[cid]=since
                        for e in ev[since:]:frame(e)
                        frame({'type':'resumed','channel_id':z.get('channel_id'),'head_event_id':len(ev)})
            except socket.timeout: pass
            except Exception: break
            for cid,last in list(subs.items()):
                ev=load().get('events',{}).get(cid,[])
                for e in ev[last:]: frame(e)
                subs[cid]=len(ev)

def broadcast(cid,e): pass
def irc():
    s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
    while True:
        c,_=s.accept()
        threading.Thread(target=ircclient,args=(c,),daemon=True).start()
def ircclient(c):
    buf='';nick=None
    try:
      while True:
        x=c.recv(4096)
        if not x:break
        buf+=x.decode(errors='ignore')
        while '\\n' in buf:
          line,buf=buf.split('\\n',1);line=line.strip();p=line.split();cmd=p[0].upper() if p else ''
          if cmd=='PASS':pass
          elif cmd=='NICK':nick=p[1]
          elif cmd=='USER' and nick:
            for n in range(1,6):c.sendall(f':huddle 00{n} {nick} :welcome\\r\\n'.encode())
            c.sendall(f':huddle 422 {nick} :No MOTD\\r\\n'.encode())
          elif cmd=='PING':c.sendall(('PONG '+(p[1] if len(p)>1 else 'huddle')+'\\r\\n').encode())
          elif cmd=='QUIT':return
          elif cmd in ('JOIN','NAMES','WHO','LIST','TOPIC','MODE'):c.sendall(f':huddle 421 {nick} {cmd} :unsupported\\r\\n'.encode())
          else:c.sendall(f':huddle 421 {nick} {cmd} :Unknown command\\r\\n'.encode())
    finally:c.close()
if __name__=='__main__':
    threading.Thread(target=irc,daemon=True).start()
    port=int(os.environ.get('PORT','8000'));ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
