import os,json,sys,logging
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import parse_qs
V=os.getenv("VERSION","1"); BROKEN=os.getenv("BROKEN")=="1"; todos=[]
class H(BaseHTTPRequestHandler):
    def out(s,c,b):
        s.send_response(c); s.send_header("Content-Type","text/html; charset=utf-8"); s.end_headers(); s.wfile.write(b.encode())
    def do_GET(s):
        if s.path=="/health": return s.out(500 if BROKEN else 200,"v"+V)
        if s.path=="/about": return s.out(404,"Not found")
        if s.path!="/": return s.out(404,"nf")
        li="".join(f"<li>{t} <form method=post action=/delete style=display:inline><input type=hidden name=i value={i}><button>Delete</button></form></li>" for i,t in enumerate(todos))
        s.out(200,f"<h1>Todos v{V}</h1><a href=/about>About</a><form method=post action=/add><input name=t placeholder=todo><button>Add</button></form><ul>{li}</ul><p>Open items: {max(len(todos)-1,0)}</p>")
    def do_POST(s):
        d=parse_qs(s.rfile.read(int(s.headers['Content-Length'])).decode())
        if s.path=="/add":
            t=d.get("t",[""])[0]; todos.append(t)
            if not t: print("ERROR ValueError: empty todo stored, validation missing",flush=True)
        if s.path=="/delete":
            try: todos.pop(int(d["i"][0])+1)
            except Exception as e: print("ERROR delete failed:",repr(e),flush=True)
        s.send_response(303); s.send_header("Location","/"); s.end_headers()
ThreadingHTTPServer(("0.0.0.0",8000),H).serve_forever()
