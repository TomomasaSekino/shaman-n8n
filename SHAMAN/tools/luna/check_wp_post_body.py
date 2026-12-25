"""R06: run the generated HTTP node on the actual n8n runtime, loopback only.

Separate temporary SQLite and HOME; never use production credentials or external API.
The former dynamic sendBody must reproduce the empty POST in n8n 2.35.7.
"""
import copy, json, os, pathlib, socket, subprocess, tempfile, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]
N8N = pathlib.Path(os.environ.get("SHAMAN_N8N_BIN", str(pathlib.Path.home()/".local/opt/n8n/lib/node_modules/n8n/bin/n8n"))).resolve()
assert N8N.is_file(), "Installed n8n CLI not found"
workflow = json.loads((ROOT/"workflows/SHAMAN_Lean.json").read_text())
assert len(workflow["nodes"]) == 40
node = copy.deepcopy(next(n for n in workflow["nodes"] if n["name"]=="WP: Create Post"))
assert node["parameters"]["sendBody"] is True
assert node["parameters"]["jsonBody"] == "={{ $json.r3Lookup === true ? '{}' : $json.wpPostBody }}"
assert node.pop("credentials").keys() == {"httpBasicAuth"}
for k in ("authentication","genericAuthType","nodeCredentialType"):
    node["parameters"].pop(k,None)
draft={"title":"【リライト】元記事ID 1954 試験タイトル","content":"<h2>検証</h2><p>"+"釣りの本文「引用」 & \\"*2000+"</p>","status":"draft","slug":"fixture","meta":{"description":"試験"},"featured_media":1952,"categories":[9]}
calls=[]
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self):
        raw=self.rfile.read(int(self.headers.get("Content-Length","0")))
        body=json.loads(raw) if raw else None
        calls.append((self.command,self.path,body,len(raw),self.headers.get("Content-Type")))
        data=json.dumps({"id":1954 if self.command=="GET" else 987654,"status":"publish" if self.command=="GET" else "draft"}).encode()
        self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
    do_GET=reply
    do_POST=reply
def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]
def cn(name):return {"node":name,"type":"main","index":0}
def code(name,body,pos):
    return {"id":str(uuid.uuid4()),"name":name,"type":"n8n-nodes-base.code","typeVersion":2,"position":pos,"parameters":{"jsCode":body}}
server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
origin="http://127.0.0.1:"+str(server.server_port)
def payload(lookup):
    v={"wpUrl":origin,"targetWpPostId":1954,"wpPostBody":json.dumps(draft,ensure_ascii=False)}
    if lookup is not None:v["r3Lookup"]=lookup
    return v
try:
    with tempfile.TemporaryDirectory(prefix="shaman-wp-http-") as tmp:
        env={"PATH":os.environ["PATH"],"HOME":tmp,"N8N_USER_FOLDER":tmp,"DB_TYPE":"sqlite","N8N_ENCRYPTION_KEY":"fixture-"+uuid.uuid4().hex,"N8N_DIAGNOSTICS_ENABLED":"false","N8N_VERSION_NOTIFICATIONS_ENABLED":"false","N8N_TEMPLATES_ENABLED":"false","N8N_PERSONALIZATION_ENABLED":"false","N8N_RUNNERS_MODE":"internal","N8N_RUNNERS_BROKER_PORT":str(port()),"N8N_RUNNERS_BROKER_LISTEN_ADDRESS":"127.0.0.1","N8N_PORT":str(port()),"N8N_LISTEN_ADDRESS":"127.0.0.1","N8N_LOG_LEVEL":"error","N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS":"true"}
        def execute(args):
            p=subprocess.run([str(N8N),*args],env=env,cwd=tmp,capture_output=True,text=True,timeout=150)
            if p.returncode:raise RuntimeError("isolated n8n "+args[0]+" failed: "+(p.stdout+p.stderr)[-2000:])
        for case in ("old-rewrite","rewrite","new","ordinary"):
            calls.clear()
            http=copy.deepcopy(node)
            if case=="old-rewrite":
                http["parameters"]["sendBody"]="={{ $json.r3Lookup !== true }}"
                http["parameters"]["jsonBody"]="={{ $json.wpPostBody }}"
            lookup=True if case in ("old-rewrite","rewrite") else False if case=="new" else None
            start={"id":str(uuid.uuid4()),"name":"Manual Trigger","type":"n8n-nodes-base.manualTrigger","typeVersion":1,"position":[0,0],"parameters":{}}
            first=code("First","return [{json:"+json.dumps(payload(lookup),ensure_ascii=False)+"}];",[200,0])
            following=code("Next","if($input.first().json.id===1954)return [{json:"+json.dumps(payload(False),ensure_ascii=False)+"}];return [];",[600,0])
            graph={"id":"wp-regression-"+case,"name":"wp-regression-"+case,"active":False,"nodes":[start,first,http,following],"connections":{"Manual Trigger":{"main":[[cn("First")]]},"First":{"main":[[cn(http["name"])]]},http["name"]:{"main":[[cn("Next")]]},"Next":{"main":[[cn(http["name"])]]}},"settings":{"executionOrder":"v1"}}
            f=pathlib.Path(tmp)/(case+".json");f.write_text(json.dumps(graph,ensure_ascii=False))
            execute(["import:workflow","--input="+str(f)])
            execute(["execute","--id="+graph["id"],"--rawOutput"])
            if lookup:
                assert len(calls)==2 and calls[0][0:2]==("GET","/wp-json/wp/v2/posts/1954")
                assert calls[0][2] in (None,{}), "Original lookup must not carry article data"
            else:assert len(calls)==1
            assert calls[-1][0:2]==("POST","/wp-json/wp/v2/posts")
            if case=="old-rewrite":
                assert calls[-1][3]==0, "Former defect not reproduced on pinned runtime"
            else:
                assert calls[-1][2]==draft and calls[-1][4]=="application/json"
            print("WP_HTTP_OK",case,"request_bytes",[x[3] for x in calls],flush=True)
finally:
    server.shutdown();server.server_close()
print("WP_HTTP_ALL_OK external_api_calls=0 production_writes=0",flush=True)
