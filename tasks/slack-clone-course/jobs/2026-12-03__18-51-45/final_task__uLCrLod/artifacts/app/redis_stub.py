import socket
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',6379));s.listen()
while 1:
 c,_=s.accept()
 try:
  c.recv(1024); c.sendall(b'+PONG\r\n')
 except: pass
 c.close()
