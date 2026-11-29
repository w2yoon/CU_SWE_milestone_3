import os, re, json, uuid, hmac, hashlib, base64, sqlite3, threading, time, mimetypes, html
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from urllib.parse import unquote
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock(); ws_clients=[]
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def ws_send(sock,obj):
    b=json.dumps(obj).encode(); n=len(b)
    if n<126: hdr=bytes([0x81,n])
    elif n<65536: hdr=bytes([0x81,126])+n.to_bytes(2,'big')
    else: hdr=bytes([0x81,127])+n.to_bytes(8,'big')
    sock.sendall(hdr+b)
def ws_broadcast(obj):
    with lock:
        for sock in list(ws_clients):
            try: ws_send(sock,obj)
            except: 
                try: ws_clients.remove(sock); sock.close()
                except: pass
def db():
    c=sqlite3.connect(DB,check_same_thread=False,timeout=30,isolation_level=None); c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=30000'); return c
def init():
    c=db()
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER);
    CREATE TABLE IF NOT EXISTS groupmembers(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,target_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
    '''); c.commit(); c.close()
def user(r):
    return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def ch(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def message(c,r):
    a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rx=[]
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=?',(r['id'],)):
        z=next((q for q in rx if q['emoji']==x['emoji']),None)
        if not z: z={'emoji':x['emoji'],'count':0,'user_ids':[]}; rx.append(z)
        z['count']+=1; z['user_ids'].append(x['user_id'])
    replies=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':[]}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def send(self,code,obj,ctype='application/json'):
        b=obj if isinstance(obj,bytes) else json.dumps(obj).encode()
        self.send_response(code); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def raw(self,b,ctype='application/octet-stream',extra=None):
        self.send_response(200); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b)))
        for k,v in (extra or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length',0)); raw=self.rfile.read(n)
        try:return json.loads(raw or b'{}')
        except:return {}
    def auth(self,c):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
        return r
    def routepath(self): return [unquote(x) for x in urlparse(self.path).path.split('/') if x]
    def ok(self,x): self.send(200,x)
    def bad(self,n,msg): self.send(n,{'error':msg})
    def do_GET(self):
      c=db(); p=self.routepath()
      u=self.auth(c)
      if u and len(p)==4 and p[0]=='api' and p[1]=='workspaces' and p[3]=='members':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        if not w:return self.bad(404,'not found')
        rows=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
        return self.ok({'members':[dict(x) for x in rows]})
      if u and len(p)==4 and p[0]=='api' and p[1]=='messages' and p[3]=='replies':
        rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(p[2],)).fetchall()
        return self.ok({'replies':[message(c,z) for z in rows],'next_cursor':None})
      if p==['api','ws']:
        q=parse_qs(urlparse(self.path).query); tok=q.get('token',[''])[0].replace('Bearer ','')
        if not c.execute('SELECT 1 FROM tokens WHERE token=?',(tok,)).fetchone(): return self.bad(401,'unauthorized')
        key=self.headers.get('Sec-WebSocket-Key')
        if not key:return self.bad(400,'websocket required')
        accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
        sock=self.connection; sock.settimeout(0.5); subscribed={}; sent={}
        with lock: ws_clients.append(sock)
        try:
          while True:
            try: h=sock.recv(2)
            except TimeoutError:
              for cid,since in list(sent.items()):
                rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,since)).fetchall()
                for row in rows:
                  ws_send(sock,{'type':'message.reply' if row['parent_id'] else 'message.created','event_id':row['event_id'],'channel_id':cid,'message':message(c,row)}); sent[cid]=row['event_id']
              continue
            if not h: break
            ln=h[1]&127
            if ln==126: ln=int.from_bytes(sock.recv(2),'big')
            elif ln==127: ln=int.from_bytes(sock.recv(8),'big')
            mask=sock.recv(4) if h[1]&128 else b''
            data=sock.recv(ln); data=bytes(x^mask[i%4] for i,x in enumerate(data)) if mask else data
            if h[0]&15==8: break
            try: cmd=json.loads(data)
            except: continue
            if cmd.get('type')=='subscribe':
              cid=int(cmd.get('channel_id',0)); head=c.execute('SELECT n FROM seq WHERE channel_id=?',(cid,)).fetchone(); sent[cid]=head['n'] if head else 0
              ws_send(sock,{'type':'subscribed','channel_id':cid,'head_event_id':head['n'] if head else 0})
            elif cmd.get('type')=='resume':
              cid=int(cmd.get('channel_id',0)); since=int(cmd.get('since_event_id',0)); rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,since)).fetchall()
              for row in rows: ws_send(sock,{'type':'message.reply' if row['parent_id'] else 'message.created','event_id':row['event_id'],'channel_id':cid,'message':message(c,row)}); sent[cid]=row['event_id']
              head=c.execute('SELECT n FROM seq WHERE channel_id=?',(cid,)).fetchone()
              ws_send(sock,{'type':'resumed','channel_id':cid,'head_event_id':head['n'] if head else 0})
        finally:
          with lock:
            if sock in ws_clients: ws_clients.remove(sock)
          sock.close()
        return
      if p==['api','health']: return self.ok({'status':'ok','node_id':int(self.server.server_port)-8000})
      if p==[] or p==['']: return self.send(200,SPA.encode(),'text/html')
      u=self.auth(c)
      if len(p)==4 and p[0]=='api' and p[1]=='messages' and p[3]=='replies':
        rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(p[2],)).fetchall()
        return self.ok({'replies':[message(c,z) for z in rows],'next_cursor':None})
      if p[:2]==['api','auth'] and len(p)>2 and p[2]=='me':
        return self.ok({'user':user(u)}) if u else self.bad(401,'unauthorized')
      if p[:2]==['api','users'] and len(p)==3:
        r=c.execute('SELECT * FROM users WHERE id=?',(p[2],)).fetchone(); return self.ok({'user':user(r)}) if r else self.bad(404,'not found')
      if not u:return self.bad(401,'unauthorized')
      if p[:3]==['api','workspaces'] and len(p)==2:
        rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); return self.ok({'workspaces':[ws(x) for x in rows]})
      if p[:2]==['api','workspaces'] and len(p)==3:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        if not w:return self.bad(404,'not found')
        rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],parse_qs(urlparse(self.path).query).get('include_archived',['0'])[0] in ('1','true'))).fetchall()
        return self.ok({'workspace':ws(w),'channels':[ch(x) for x in rows],'read_state':[]})
      if len(p)==4 and p[0]=='api' and p[1]=='workspaces' and p[3]=='members':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        if not w:return self.bad(404,'not found')
        rows=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
        return self.ok({'members':[dict(x) for x in rows]})
      if len(p)==4 and p[0]=='api' and p[1]=='workspaces' and p[3]=='groups':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        if not w:return self.bad(404,'not found')
        rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall()
        out=[]
        for g in rows:
          ids=[x['user_id'] for x in c.execute('SELECT user_id FROM groupmembers WHERE group_id=?',(g['id'],))]
          out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
        return self.ok({'groups':out})
      if len(p)==4 and p[0]=='api' and p[1]=='workspaces' and p[3]=='groups':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone(); b=self.body()
        if not w:return self.bad(404,'not found')
        m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not m:return self.bad(403,'forbidden')
        handle=str(b.get('handle','')).lstrip('@')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',handle):return self.bad(400,'invalid handle')
        try:
          c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id']))
          gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
          for uid in b.get('user_ids',[]): c.execute('INSERT OR IGNORE INTO groupmembers VALUES(?,?)',(gid,int(uid)))
          c.commit()
        except sqlite3.IntegrityError:return self.bad(409,'duplicate group')
        ids=[x['user_id'] for x in c.execute('SELECT user_id FROM groupmembers WHERE group_id=?',(gid,))]
        return self.send(201,{'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':ids}})
      if len(p)==4 and p[0]=='api' and p[1]=='workspaces' and p[3]=='invitations':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        if not w:return self.bad(404,'not found')
        m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not m or m['role'] not in ('owner','admin'):return self.bad(403,'forbidden')
        rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires=0 OR expires>?)',(w['id'],int(time.time()))).fetchall()
        return self.ok({'invitations':[dict(x) for x in rows]})
      if len(p)==4 and p[0]=='api' and p[1]=='channels' and p[3]=='read':
        r=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],p[2])).fetchone()
        if not c.execute('SELECT id FROM channels WHERE id=?',(p[2],)).fetchone(): return self.bad(404,'not found')
        return self.ok({'read_state':{'channel_id':int(p[2]),'last_read_event_id':r['last_read_event_id'] if r else 0,'unread_count':0,'mention_count':0}})
      if p[:2]==['api','channels'] and len(p)>=3:
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        if len(p)==4 and p[3]=='members':
          x=c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(r['id'],)).fetchall(); return self.ok({'members':[user(z) for z in x]})
        if len(p)==4 and p[3]=='messages':
          q=parse_qs(urlparse(self.path).query); lim=int(q.get('limit',['50'])[0])
          if lim<1 or lim>200:return self.bad(400,'limit')
          x=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT ?',(r['id'],lim)).fetchall(); return self.ok({'messages':[message(c,z) for z in x],'next_cursor':None})
        if len(p)==4 and p[3]=='pins':
          x=c.execute('SELECT m.*,p.pinned_by,p.pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(r['id'],)).fetchall()
          return self.ok({'pins':[{'message':message(c,z),'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']} for z in x],'next_cursor':None})
      if len(p)==4 and p[:3]==['api','messages',p[2]] and p[3]=='replies':
        rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(p[2],)).fetchall()
        return self.ok({'replies':[message(c,z) for z in rows],'next_cursor':None})
      if p[:2]==['api','search']:
        q=parse_qs(urlparse(self.path).query).get('q',[''])[0]; x=c.execute("SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ORDER BY id DESC",(f'%{q}%',)).fetchall()
        return self.ok({'results':[message(c,z) for z in x],'next_cursor':None})
      if p[:2]==['api','files'] and len(p)==4 and p[3]=='download':
        r=c.execute('SELECT * FROM files WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        return self.raw(r['data'],r['content_type'] or 'application/octet-stream',{'Content-Disposition':'attachment; filename="'+r['filename'].replace('"','')+'"'})
      if p[:2]==['api','files'] and len(p)==3:
        r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(p[2],)).fetchone()
        return self.ok({'file':dict(r)}) if r else self.bad(404,'not found')
      return self.bad(404,'not found')
    def do_POST(self):
      c=db(); p=self.routepath(); u=self.auth(c)
      if u and len(p)==4 and p[0]=='api' and p[1]=='channels' and p[3] in ('archive','unarchive','leave'):
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        if p[3]=='leave':
          c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(p[2],u['id']))
        else:
          w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
          if not w or w['owner_id']!=u['id']:return self.bad(403,'forbidden')
          c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if p[3]=='archive' else 0,p[2]))
        return self.ok({'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone())})
      if p==['api','auth','register']:
        b=self.body(); un=b.get('username',''); pw=b.get('password','')
        if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.bad(400,'invalid registration')
        try:
          cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); uid=cur.lastrowid
          t=uuid.uuid4().hex+uuid.uuid4().hex; c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); c.commit()
          return self.send(201,{'user':user(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()),'token':t})
        except sqlite3.IntegrityError:return self.bad(409,'duplicate username')
      if p==['api','auth','login']:
        b=self.body(); r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
        if not r:return self.bad(401,'invalid credentials')
        t=uuid.uuid4().hex+uuid.uuid4().hex;c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit();return self.ok({'user':user(r),'token':t})
      if p==['api','health']:return self.ok({'status':'ok'})
      if not u:return self.bad(401,'unauthorized')
      if p==['api','files']:
        ct=self.headers.get('Content-Type','')
        if 'multipart/form-data' not in ct:return self.bad(400,'multipart required')
        boundary=ct.split('boundary=',1)[-1].encode()
        raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
        if len(raw)>10*1024*1024:return self.bad(413,'file too large')
        parts=raw.split(b'--'+boundary)
        part=next((x for x in parts if b'filename=' in x),b'')
        if not part:return self.bad(400,'file required')
        head,data=part.split(b'\r\n\r\n',1)
        data=data.rsplit(b'\r\n',1)[0]
        import re as _re
        fm=_re.search(br'filename="([^"]*)"',head)
        fn=(fm.group(1).decode(errors='replace') if fm else 'upload')
        cm=_re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
        typ=(cm.group(1).decode() if cm else 'application/octet-stream')
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],fn,typ,len(data),now(),data))
        fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.commit()
        return self.send(201,{'file':dict(c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone())})
      if len(p)==4 and p[0]=='api' and p[1]=='workspaces' and p[3]=='invitations':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone(); b=self.body()
        if not w:return self.bad(404,'not found')
        m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not m or m['role'] not in ('owner','admin'):return self.bad(403,'forbidden')
        target=None
        if b.get('invited_user_id'): target=int(b['invited_user_id'])
        elif b.get('invited_username'):
          z=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone()
          if not z:return self.bad(404,'user not found')
          target=z['id']
        code=uuid.uuid4().hex[:16]; secs=int(b.get('expires_in_seconds',0) or 0); exp=(int(time.time())+secs) if secs>0 else 0
        uses=int(b.get('max_uses',1) or 1)
        c.execute('INSERT INTO invitations(code,workspace_id,creator_id,target_id,expires,max_uses) VALUES(?,?,?,?,?,?)',(code,w['id'],u['id'],target,exp,uses)); c.commit()
        return self.send(201,{'invitation':dict(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())})
      if len(p)==4 and p[0]=='api' and p[1]=='workspaces' and p[3]=='groups':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone(); b=self.body()
        if not w:return self.bad(404,'not found')
        m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not m:return self.bad(403,'forbidden')
        handle=str(b.get('handle','')).lstrip('@')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',handle):return self.bad(400,'invalid handle')
        try:
          c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id']))
          gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
          for uid in b.get('user_ids',[]):c.execute('INSERT OR IGNORE INTO groupmembers VALUES(?,?)',(gid,int(uid)))
          c.commit()
        except sqlite3.IntegrityError:return self.bad(409,'duplicate group')
        ids=[x['user_id'] for x in c.execute('SELECT user_id FROM groupmembers WHERE group_id=?',(gid,))]
        return self.send(201,{'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':ids}})
      if p[:2]==['api','workspaces'] and len(p)==2:
        b=self.body()
        if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.bad(400,'invalid slug')
        try:
          x=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id'])); wid=x.lastrowid
          c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); y=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); cid=y.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
          return self.send(201,{'workspace':ws(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
        except sqlite3.IntegrityError:return self.bad(409,'duplicate slug')
      if p[:3]==['api','workspaces',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='channels':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone(); b=self.body()
        if not w:return self.bad(404,'not found')
        m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not m:return self.bad(403,'not member')
        if b.get('is_private') and m['role'] not in ('owner','admin'):return self.bad(403,'forbidden')
        if c.execute('SELECT id FROM channels WHERE workspace_id=? AND name=?',(w['id'],b.get('name'))).fetchone():return self.bad(409,'duplicate')
        try:
          x=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b.get('name'),int(bool(b.get('is_private'))),b.get('topic','')));cid=x.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.send(201,{'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
        except sqlite3.IntegrityError:return self.bad(409,'duplicate')
      if len(p)==4 and p[0]=='api' and p[1]=='invitations' and p[3]=='accept':
        z=c.execute('SELECT * FROM invitations WHERE code=?',(p[2],)).fetchone()
        if not z or z['revoked'] or z['uses']>=z['max_uses'] or (z['expires'] and z['expires']<=int(time.time())):return self.bad(404,'invalid invitation')
        if z['target_id'] and z['target_id']!=u['id']:return self.bad(403,'targeted invitation')
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(p[2],))
        c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(z['workspace_id'],u['id'],'member'))
        c.commit(); return self.ok({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(z['workspace_id'],)).fetchone())})
      if p==['api','dms']:
        b=self.body(); other=c.execute('SELECT * FROM users WHERE id=?',(b.get('user_id'),)).fetchone()
        if not other:return self.bad(404,'user not found')
        a,bid=min(u['id'],other['id']),max(u['id'],other['id']); slug='dm-%s-%s'%(a,bid)
        r=c.execute('SELECT id FROM channels WHERE name=? AND is_dm=1',(slug,)).fetchone()
        if r:return self.ok({'channel_id':r['id']})
        x=c.execute('SELECT id FROM workspaces WHERE owner_id=? LIMIT 1',(u['id'],)).fetchone()
        if not x:return self.bad(400,'create a workspace first')
        cur=c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(x['id'],slug)); cid=cur.lastrowid
        c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id'])); c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,other['id'])); c.commit()
        return self.ok({'channel_id':cid})
      if p[:3]==['api','messages',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='replies':
        rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(p[2],)).fetchall()
        return self.ok({'replies':[message(c,z) for z in rows],'next_cursor':None})
      if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='read':
        r=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],p[2])).fetchone()
        return self.ok({'read_state':{'channel_id':int(p[2]),'last_read_event_id':r['last_read_event_id'] if r else 0,'unread_count':0,'mention_count':0}})
      if len(p)==4 and p[0]=='api' and p[1]=='channels' and p[3]=='read':
        b=self.body(); val=int(b.get('last_read_event_id',0))
        old=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],p[2])).fetchone()
        val=max(val,old['last_read_event_id'] if old else 0)
        c.execute('INSERT OR REPLACE INTO readstate VALUES(?,?,?)',(u['id'],p[2],val))
        return self.ok({'read_state':{'channel_id':int(p[2]),'last_read_event_id':val,'unread_count':0,'mention_count':0}})
      if len(p)==4 and p[0]=='api' and p[1]=='channels' and p[3] in ('archive','unarchive','leave'):
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        if p[3]=='leave':
          c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(p[2],u['id']))
        else:
          w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
          if not w or w['owner_id']!=u['id']:return self.bad(403,'forbidden')
          c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if p[3]=='archive' else 0,p[2]))
        return self.ok({'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone())})
      if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='join':
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(r['id'],u['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(r['workspace_id'],u['id'],'member'));c.commit();return self.ok({'channel':ch(r)})
      if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='messages':
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone();b=self.body()
        if not r:return self.bad(404,'not found')
        if r['is_archived']:return self.bad(423,'archived')
        body=str(b.get('body',''))
        if not body.strip():return self.bad(400,'empty body')
        if body.startswith('/') and not body.startswith('//'):
          if body == '/me' or body.startswith('/me '):
            pass
          elif body == '/shrug' or body.startswith('/shrug '):
            text=body[6:].strip(); body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
          elif body.startswith('/topic '):
            topic=body[7:].strip()
            if len(topic)>250:return self.bad(400,'topic too long')
            c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,r['id'])); return self.send(201,{'message':None,'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(r['id'],)).fetchone())})
          else:return self.bad(400,'unknown command')
        par=b.get('parent_id')
        c.execute('INSERT OR IGNORE INTO seq(channel_id,n) VALUES(?,0)',(r['id'],))
        c.execute('UPDATE seq SET n=n+1 WHERE channel_id=?',(r['id'],))
        eid=c.execute('SELECT n FROM seq WHERE channel_id=?',(r['id'],)).fetchone()['n']
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(r['id'],u['id'],body,par,now(),eid))
        mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit(); out=message(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()); ws_broadcast({'type':'message.reply' if par else 'message.created','event_id':eid,'channel_id':r['id'],'message':out})
        return self.send(201,{'message':out})
      if p[:3]==['api','messages',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='reactions':
        b=self.body();c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(p[2],u['id'],b.get('emoji','')));c.commit();return self.ok({'reactions':message(c,c.execute('SELECT * FROM messages WHERE id=?',(p[2],)).fetchone())['reactions']})
      if p[:3]==['api','messages',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='pin':
        c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(p[2],u['id'],now()));c.commit();return self.ok({'pin':{'message_id':int(p[2]),'pinned_by':u['id'],'pinned_at':now()}})
      return self.bad(404,'not found')
    def do_PATCH(self):
      c=db();u=self.auth(c)
      if not u:return self.bad(401,'unauthorized')
      p=self.routepath();b=self.body()
      if len(p)==3 and p[0]=='api' and p[1]=='channels':
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        topic=b.get('topic','')
        if len(topic)>250:return self.bad(400,'topic too long')
        c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,p[2]))
        return self.ok({'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone())})
      if len(p)==3 and p[0]=='api' and p[1]=='workspaces':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        if not w:return self.bad(404,'not found')
        m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not m or m['role'] not in ('owner','admin'):return self.bad(403,'forbidden')
        name=b.get('name',w['name']); mode=b.get('join_mode',w['join_mode'])
        if mode not in ('open','invite_only'):return self.bad(400,'join_mode')
        c.execute('UPDATE workspaces SET name=?,join_mode=? WHERE id=?',(name,mode,w['id']))
        return self.ok({'workspace':ws(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
      if p==['api','users','me']:
        allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; 
        if 'timezone' in b and not isinstance(b['timezone'],str):return self.bad(400,'timezone')
        vals={k:v for k,v in b.items() if k in allowed}
        if any(len(str(v))>500 for v in vals.values()):return self.bad(400,'too long')
        if vals:c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),u['id']));c.commit()
        return self.ok({'user':user(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
      if len(p)==5 and p[0]=='api' and p[1]=='workspaces' and p[3]=='groups':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone(); g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],p[4])).fetchone() if w else None
        if not g:return self.bad(404,'not found')
        if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return self.bad(403,'forbidden')
        b=self.body(); name=b.get('name',g['name']); c.execute('UPDATE groups_ SET name=? WHERE id=?',(name,g['id']))
        if 'user_ids' in b:
          c.execute('DELETE FROM groupmembers WHERE group_id=?',(g['id'],))
          for uid in b['user_ids']: c.execute('INSERT OR IGNORE INTO groupmembers VALUES(?,?)',(g['id'],int(uid)))
        c.commit(); ids=[x['user_id'] for x in c.execute('SELECT user_id FROM groupmembers WHERE group_id=?',(g['id'],))]
        return self.ok({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
      if len(p)==3 and p[:2]==['api','channels']:
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        topic=b.get('topic','')
        if len(topic)>250:return self.bad(400,'topic too long')
        c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,p[2])); c.commit()
        return self.ok({'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone())})
      if len(p)==5 and p[0]=='api' and p[1]=='workspaces' and p[3]=='groups':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone(); g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],p[4])).fetchone() if w else None
        if not g:return self.ok({'deleted':True})
        if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return self.bad(403,'forbidden')
        c.execute('DELETE FROM groupmembers WHERE group_id=?',(g['id'],)); c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],)); c.commit(); return self.ok({'deleted':True})
      if len(p)==5 and p[0]=='api' and p[1]=='workspaces' and p[3]=='invitations':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
        if not m or m['role'] not in ('owner','admin'):return self.bad(403,'forbidden')
        c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(p[4],)); c.commit(); return self.ok({'deleted':True})
      if len(p)==3 and p[:2]==['api','messages']:
        r=c.execute('SELECT * FROM messages WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        if r['author_id']!=u['id']:return self.bad(403,'forbidden')
        if r['deleted']:return self.bad(409,'deleted')
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),p[2]));c.commit();return self.ok({'message':message(c,c.execute('SELECT * FROM messages WHERE id=?',(p[2],)).fetchone())})
      return self.bad(404,'not found')
    def do_DELETE(self):
      c=db();u=self.auth(c);p=self.routepath()
      if not u:return self.bad(401,'unauthorized')
      if len(p)==3 and p[:2]==['api','channels']:
        r=c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone()
        if not r:return self.bad(404,'not found')
        topic=b.get('topic','')
        if len(topic)>250:return self.bad(400,'topic too long')
        c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,p[2])); c.commit()
        return self.ok({'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(p[2],)).fetchone())})
      if len(p)==4 and p[:3]==['api','messages',p[2]] and p[3]=='pin':
        c.execute('DELETE FROM pins WHERE message_id=?',(p[2],)); c.commit(); return self.ok({'unpinned':True})
      if len(p)==5 and p[0]=='api' and p[1]=='workspaces' and p[3]=='groups':
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p[2],)).fetchone()
        g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],p[4])).fetchone() if w else None
        if not g:return self.ok({'deleted':True})
        if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return self.bad(403,'forbidden')
        c.execute('DELETE FROM groupmembers WHERE group_id=?',(g['id'],))
        c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],)); c.commit()
        return self.ok({'deleted':True})
      if len(p)==3 and p[:2]==['api','messages']:
        c.execute('UPDATE messages SET deleted=1 WHERE id=? AND author_id=?',(p[2],u['id']));c.commit();return self.ok({'deleted':True})
      if len(p)==5 and p[:2]==['api','messages'] and p[3]=='reactions':
        c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(p[2],u['id'],p[4]));c.commit();return self.ok({'reactions':[]})
      return self.bad(404,'not found')
SPA='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 15px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:#fff;padding:20px}.main{flex:1;padding:25px}.modal{max-width:420px;margin:80px auto;display:flex;flex-direction:column;gap:10px}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px}.row{padding:12px;border-bottom:1px solid #ddd}</style></head><body><div id="root"></div><script>
const $=x=>document.querySelector(x);let token=localStorage.getItem('huddle.token'),channels=[],current=null;
function auth(){ $('#root').innerHTML=`<div class="modal" id="auth-modal"><h1>Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><button data-testid="auth-submit" data-button-role="primary">Sign up</button></form><button data-testid="auth-toggle" data-button-role="secondary">Use login</button><div id="err"></div></div>`;let login=false;$('#auth-toggle').onclick=()=>{login=!login;$('#auth-submit').textContent=login?'Log in':'Sign up'};$('.modal form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));let r=await fetch('/api/auth/'+(login?'login':'register'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});let j=await r.json();if(!r.ok)return $('#err').textContent=j.error||'Error';token=j.token;localStorage.setItem('huddle.token',token);home()}}
async function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch(u,o);return [r,await r.json()]}
async function home(){let [r,j]=await api('/api/workspaces');if(!r.ok)return auth();if(!j.workspaces.length){$('#root').innerHTML=`<div class="modal"><h1>Create workspace</h1><form data-testid="workspace-create-form"><input name="slug" placeholder="workspace-slug"><input name="name" placeholder="Workspace name"><button data-testid="workspace-general-submit" data-button-role="primary">Create</button></form></div>`;$('.modal form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));await api('/api/workspaces',{method:'POST',body:JSON.stringify(b)});home()};return}let w=j.workspaces[0];let [x,k]=await api('/api/workspaces/'+w.slug);channels=k.channels;current=channels[0];render(w)}
function render(w){$('#root').innerHTML=`<div class="app"><aside class="side"><h2 data-testid="workspace-header">${w.name}</h2><div data-testid="current-user">Workspace</div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><div id="workspace-settings-modal" class="hidden"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div></div><form id="create-invitation-form" class="hidden" data-testid="create-invitation-form"><input data-testid="invitation-code" name="code"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button></form><div data-testid="channel-list">${channels.map(c=>`<div class="channel-entry" data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('')}</div><button id="logout-btn" data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><h2 data-testid="channel-title"># ${current.name}</h2><div data-testid="channel-topic">${current.topic||''}</div><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button><div id="channel-settings-modal" class="hidden"><h3 data-testid="channel-settings-title">Channel settings</h3><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add member</button></form></div><div id="messages" data-testid="message-list"><div class="empty">No messages yet — start the conversation.</div></div><form id="post"><input data-testid="message-input" name="body"><button data-testid="send-btn" data-button-role="primary">Send</button></form><aside id="thread-panel" data-testid="thread-panel" style="display:none"><button data-testid="close-thread" data-button-role="secondary">Close</button><form><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></form></aside></main></div>`;document.querySelectorAll('.channel-entry').forEach(x=>x.onclick=async()=>{current=channels.find(c=>c.id==x.dataset.channelId);render(w);load()});$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');auth()};$('#post').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));let [r,j]=await api('/api/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify(b)});if(r.ok)load();else alert(j.error)};load()}
async function load(){let [r,j]=await api('/api/channels/'+current.id+'/messages');if(r.ok)$('#messages').innerHTML=j.messages.map(m=>`<div class="row" data-testid="message"><b>${m.author.display_name}</b> <small>${m.created_at}</small><button data-testid="open-thread-btn" data-button-role="secondary" onclick="openThread(${m.id})">Thread</button><button data-testid="reaction-button" onclick="showEmoji(${m.id})">☺</button><div data-testid="message-body">${m.body}</div>${m.reactions.map(x=>`<span data-testid="reaction-chip" class="chip">${x.emoji} ${x.count}</span>`).join('')}</div>`).join('')||'<div class="empty">No messages yet — start the conversation.</div>'}
function showEmoji(id){let old=document.getElementById('emoji-picker');if(old)old.remove();let x=document.createElement('div');x.id='emoji-picker';x.dataset.testid='emoji-picker';x.style='position:fixed;bottom:90px;right:30px;background:#fff;border:1px solid #aaa;padding:10px;z-index:20';x.innerHTML=['👍','❤️','😂','🎉','🚀','😄'].map(e=>`<button type="button" data-testid="emoji-option" data-emoji="${e}">${e}</button>`).join('');document.body.appendChild(x);x.querySelectorAll('button').forEach(b=>b.onclick=()=>{api('/api/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:b.dataset.emoji})}).then(load);x.remove()})}
function openThread(id){let x=$('#thread-panel');x.style.display='block';x.innerHTML='<button data-testid="close-thread" data-button-role="secondary" onclick="this.parentNode.style.display=\'none\'">Close</button><h3>Thread</h3><form id="thread-form"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></form>';$('#thread-form').onsubmit=async e=>{e.preventDefault();let body=e.target.querySelector('input').value;await api('/api/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body,parent_id:id})});load()}}

token?home():auth();
</script></body></html>'''
if __name__=='__main__':
    port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
