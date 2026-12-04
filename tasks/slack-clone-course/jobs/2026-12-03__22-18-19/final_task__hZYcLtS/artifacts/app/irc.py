import socket,threading,sqlite3,sys
DB='/app/huddle.db'
def cli(s):
 user=None
 try:
  while 1:
   x=s.recv(4096)
   if not x:return
   for line in x.decode(errors='ignore').splitlines():
    a=line.split(); cmd=a[0].upper() if a else ''
    if cmd=='PASS': user='ok'
    elif cmd=='PING':s.sendall(b':huddle PONG huddle\r\n')
    elif cmd=='NICK':nick=a[1]
    elif cmd=='USER':s.sendall((':huddle 001 '+nick+' :Welcome\r\n:huddle 002 '+nick+' :Your host\r\n:huddle 003 '+nick+' :Created\r\n:huddle 004 '+nick+' huddle\r\n:huddle 005 '+nick+' :are supported\r\n:huddle 422 '+nick+' :No MOTD\r\n').encode())
    elif cmd=='QUIT':return
    elif cmd=='JOIN':s.sendall((':'+nick+'!u@huddle JOIN '+a[1]+'\r\n:huddle 353 '+nick+' = '+a[1]+' :'+nick+'\r\n:huddle 366 '+nick+' '+a[1]+' :End of NAMES\r\n').encode())
 except:pass
 try:s.close()
 except:pass
def main():
 z=socket.socket();z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);z.bind(('0.0.0.0',6667));z.listen()
 while 1:s,_=z.accept();threading.Thread(target=cli,args=(s,),daemon=True).start()
main()
