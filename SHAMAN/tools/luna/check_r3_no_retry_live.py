"""Execute actual n8n IF and Parse nodes using synthetic API responses only.

Creates short-lived, credential-free workflows with an unguessable webhook.
No external HTTP/API, Sheets or WordPress nodes are present. Always clean up.
Run on luna after owner merge, before deploying the updated evaluation workflow.
"""
import copy
import json
import os
from pathlib import Path
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
BASE_URL = "http://127.0.0.1:5678"


def build_probe(source, step, path):
    by_name = {n["name"]: n for n in source["nodes"]}
    build = "Build " + step + " Request"
    parse = {"P2": "Parse Outline", "P4": "Parse Strengthened"}[step]
    route = "Eval: R3 " + step + "?"
    retry = step + ": Retry?"
    gate = "Eval: R3 Gate"
    nodes, connections = [], {}

    def add(n):
        n = copy.deepcopy(n)
        n["id"] = str(uuid.uuid4())
        n["position"] = [len(nodes) * 240, 0]
        nodes.append(n)

    def code(name, js):
        add({"name": name, "type": "n8n-nodes-base.code", "typeVersion": 2,
             "parameters": {"jsCode": js}})

    def link(name, *targets):
        connections[name] = {"main": [[{"node": t, "type": "main", "index": 0}] for t in targets]}

    add({"name": "Probe Webhook", "type": "n8n-nodes-base.webhook", "typeVersion": 2,
         "webhookId": path, "parameters": {"httpMethod": "POST", "path": path,
         "responseMode": "lastNode", "options": {}}})
    code(build, """
const b = $input.first().json.body;
if (!['ordinary', 'rewrite', 'new'].includes(b.kind) || typeof b.bad !== 'boolean') throw Error('BAD_FIXTURE');
const baseline = '<h2>章</h2><h3>節</h3><p>' + '文'.repeat(800) + '</p><ul><li>要点</li></ul>';
return [{json:{...(b.kind === 'ordinary' ? {} : {r3CaseId:b.kind === 'rewrite' ? 'wp1954-v2' : 'dr-kemihotaru', processType:b.kind}), bad:b.bad, htmlContent:baseline}}];
""")
    code("Mock API", """
const q = $input.first().json;
const good = ['## 章一', ...Array.from({length:5}, (_,i) => '### 節'+i), '## 章二', ...Array.from({length:5}, (_,i) => '### 項目'+i)].join('\\n');
const text = """ + ("q.bad ? '## 不足' : good" if step == "P2" else
                      "q.bad ? '<h2>章</h2><h3>節</h3><p>短い</p>' : q.htmlContent") + """;
return [{json:{candidates:[{content:{parts:[{text}]},finishReason:'STOP'}]}}];
""")
    for name in (parse, route, gate, retry):
        node = copy.deepcopy(by_name[name])
        # A parser exception must fail the probe, not be silently routed to an unconnected error output.
        node.pop("onError", None)
        add(node)
    code("Gate result", """
const q = $input.first().json;
return [{json:{route:'gate', rejected:String(q.evalError || '').startsWith('R3_NO_RETRY:')}}];
""")
    code("Retry sentinel", "return [{json:{route:'retry',rejected:false}}];")
    code("Normal result", "return [{json:{route:'normal',rejected:false}}];")
    link("Probe Webhook", build)
    link(build, "Mock API")
    link("Mock API", parse)
    link(parse, route)
    # Preserve the actual branch ordering from the generated evaluation workflow.
    for name in (route,):
        connections[name] = copy.deepcopy(source["connections"][name])
    link(gate, "Gate result")
    link(retry, "Retry sentinel", "Normal result")
    allowed = {"n8n-nodes-base.webhook", "n8n-nodes-base.code", "n8n-nodes-base.if"}
    if any(n["type"] not in allowed or n.get("credentials") for n in nodes):
        raise RuntimeError("UNSAFE_PROBE_NODE")
    return {"name": "SHAMAN R3 no-retry probe " + path, "nodes": nodes,
            "connections": connections, "settings": {"executionOrder": "v1"}}


def run_probe(client, source, step):
    path = "shaman-r3-probe-" + uuid.uuid4().hex
    payload = build_probe(source, step, path)
    created = client.request("POST", "/workflows", payload)
    endpoint = "/workflows/" + str(created["id"])
    published = False
    try:
        fresh = client.request("GET", endpoint)
        client.request("POST", endpoint + "/publish", {"versionId": fresh["versionId"]})
        published = True
        for kind, bad, route, rejected in (
            ("rewrite", True, "gate", True), ("rewrite", False, "gate", False),
            ("ordinary", True, "retry", False), ("ordinary", False, "normal", False),
            ("new", True, "retry", False), ("new", False, "normal", False),
        ):
            req = urllib.request.Request(BASE_URL + "/webhook/" + path,
                                         data=json.dumps({"kind": kind, "bad": bad}).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=90) as res:
                got = json.load(res)
            expected = {"route": route, "rejected": rejected}
            if got != expected:
                raise RuntimeError(f"{step} kind={kind} bad={bad}: expected {expected}, got {got}")
            print(f"R3_NO_RETRY_LIVE_OK {step} kind={kind} bad={bad} route={route}", flush=True)
    finally:
        try:
            if published:
                client.request("POST", endpoint + "/unpublish")
        finally:
            client.request("DELETE", endpoint)


def main():
    from deploy_shaman_google_sheets import N8n
    source = json.loads((ROOT / "workflows" / "SHAMAN_Prompt_Eval.json").read_text(encoding="utf-8"))
    client = N8n(BASE_URL, os.environ["N8N_DEPLOY_API_KEY"])
    for step in ("P2", "P4"):
        run_probe(client, source, step)
    print("R3_NO_RETRY_LIVE_ALL_OK apiCalls=0", flush=True)


if __name__ == "__main__":
    main()
