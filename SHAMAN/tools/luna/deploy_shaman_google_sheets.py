#!/usr/bin/env python3
"""SHAMAN: merge-gated macOS n8n deploy over local API (Google Sheets queue)."""
import argparse
import copy
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

WORKFLOWS = {
    # どれも公開して配備する。入口は合言葉付きの Webhook だけで、Actions から実行する（DOCS/RUN_FROM_ACTIONS.md）。
    # プロンプト評価 Workflow（DOCS/PROMPT_EVAL_DESIGN.md）。前の Test Workflow を、同じ ID のまま置き換える。
    "test": ("SHAMAN_Prompt_Eval.json", "SHAMAN: Prompt Eval"),
    # 本番は 40 ノード以内に組み直した Workflow（DOCS/SHAMAN_LEAN.md）。前の本番（SHAMAN_Workflow.json）と同じ名前で、
    # 同じ n8n の Workflow を上書きする（実行の履歴を引き継ぐ）。切り戻しは、ここを SHAMAN_Workflow.json に戻す。
    "production": ("SHAMAN_Lean.json", "SHAMAN"),
    "apply": ("SHAMAN_Rewrite_Apply.json", "SHAMAN_Rewrite_Apply"),
}
WORKFLOW_IDS = {"test": "shaman_test", "production": "shaman", "apply": "shaman_rewrite_apply"}
# 本番のキュー（SHAMAN_QUEUE_SPREADSHEET_ID）を読み書きする mode。
QUEUE_MODES = frozenset({"production"})
# Retired workflow identity allowlist. These are never deleted or republished.
RETIRED_WORKFLOWS = {
    "shaman_openai_eval": "SHAMAN: OpenAI Eval",
    "shaman_gemini4_eval": "SHAMAN: Gemini 4 Eval",
    "shaman_p1_v2_eval": "SHAMAN: P1 v2 Research Comparison (isolated)",
    "shaman_connection_check": "SHAMAN: Connection Check",
    # 本番への切り替えの前に、別の Workflow として実機試験に使った版（DOCS/SHAMAN_LEAN.md §7）。
    "shaman_lean": "SHAMAN Lean",
}
# Repository Variable で置き換える値。Credential の ID は入れない（n8n の一覧から取る。resolve_credentials）。
PLACEHOLDERS = frozenset({
    "SHAMAN_QUEUE_SPREADSHEET_ID", "SHAMAN_QUEUE_TEST_SPREADSHEET_ID", "SHAMAN_DRAFT_DIR",
})
# Webhook は、この Credential（Header Auth）で合言葉を確かめるものだけを許す。合言葉の無い入口を公開しない。
RUN_WEBHOOK_CREDENTIAL_ID = "__ENV:SHAMAN_RUN_WEBHOOK_CREDENTIAL_ID__"
# Credential の ID の置き場所。ノードの credentials に {id: __ENV:<変数>__, name: <n8n の名前>} で書く。
CREDENTIAL_PLACEHOLDER = re.compile(r"SHAMAN_[A-Z0-9_]+_CREDENTIAL_ID")
EXPRESSION = re.compile(r"__ENV:([A-Z][A-Z0-9_]*)__")
# ID は英数字と - _ だけ。Drive のクエリ文字列や JSON に埋め込むので、引用符などを通さない。
ID_VALUE = re.compile(r"[A-Za-z0-9_-]{1,128}")
# 前の名前。n8n にこの名前の Workflow があれば、新しい名前で同じ ID のまま上書きする（増やさない）。
LEGACY_BY_MODE = {
    "test": frozenset({"SHAMAN: Test Workflow", "SHAMAN / Blog / Pipeline Test"}),
    "production": frozenset({"SHAMAN / Blog / Pipeline"}),
    "apply": frozenset(),
}
SHEET_NODES = {
    # プロンプト評価は、試験用スプレッドシートの評価のシートだけを読み書きする（キューは読まない）。
    # シートと見出しが無ければ作る（Ensure Sheets・Header … Write）。Actions の入力から評価の行を足す（Add Run）。
    # 本番の実行から取り込んだ入力は、評価データに書く（Save Import）。
    "test": frozenset({"Eval: Ensure Sheets", "Eval: Header Runs Write", "Eval: Header Results Write",
                       "Eval: Header Data Write", "Eval: Header Log Write", "Eval: Save Import", "Eval: Add Run", "Eval: Read Runs", "Eval: Claim Run", "Eval: Log Start", "Eval: Read Input",
                       "Eval: Read Baseline", "Eval: Log Call", "Eval: Save Data", "Eval: Save Result",
                       "Eval: Mark Done", "Eval: Log End", "Eval: Mark Failed", "Eval: Log Stop"}),
    # 本番：キューは記事ごとに読み直し、確保の直前にもう一度読んで照合してから確保し、書き戻す。API使用量は記事の終わりに 1 回で書く。
    "production": frozenset({"Queue: Read", "Sites: Read Registry", "Queue: Recheck", "Queue: Claim", "Queue: Update",
                             "Usage: Write"}),
    "apply": frozenset({"Sites: Read Registry"}),
}


def validate_env(env, mode, publish):
    base = env.get("N8N_BASE_URL", "http://127.0.0.1:5678")
    url = urllib.parse.urlsplit(base)
    if (url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1")
            or url.port != 5678 or url.path not in ("", "/")
            or url.username or url.password or url.query or url.fragment):
        raise RuntimeError("n8n API URL must be local http://127.0.0.1:5678")
    if not env.get("N8N_DEPLOY_API_KEY", "").strip():
        raise RuntimeError("N8N_DEPLOY_API_KEY is missing: create API key in macOS n8n, then register GitHub Secret")
    if not publish:
        raise RuntimeError("Every SHAMAN workflow is deployed with --publish (run from Actions via its webhook)")
    # 公開は、オーナーが main にマージした PR のイベントからだけ行う。
    if env.get("GITHUB_ACTIONS") != "true" or env.get("GITHUB_EVENT_NAME") != "pull_request":
        raise RuntimeError("Publish requires GitHub Actions merged PR event")
    if env.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Publish requires main ref")
    repository = env.get("GITHUB_REPOSITORY", "")
    owner = repository.split("/", 1)[0] if repository.count("/") == 1 else ""
    event_path = env.get("GITHUB_EVENT_PATH", "")
    if not owner or not event_path:
        raise RuntimeError("Publish requires GitHub repository and event provenance")
    try:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("Cannot read merged pull request event") from exc
    pr = event.get("pull_request") or {}
    merged_by = pr.get("merged_by") or {}
    sender = event.get("sender") or {}
    if (event.get("action") != "closed"
            or pr.get("merged") is not True
            or pr.get("base", {}).get("ref") != "main"
            or merged_by.get("login") != owner
            or merged_by.get("type") != "User"
            or sender.get("login") != owner
            or sender.get("type") != "User"
            or not env.get("SHAMAN_MERGED_COMMIT_SHA")
            or pr.get("merge_commit_sha") != env.get("SHAMAN_MERGED_COMMIT_SHA")
            or pr.get("head", {}).get("sha") != env.get("SHAMAN_MERGED_PR_HEAD_SHA")
            or env.get("GITHUB_SHA") != env.get("SHAMAN_MERGED_COMMIT_SHA")):
        raise RuntimeError("Publish requires a verified repository owner merge event and SHA")
    return base.rstrip("/")

def load_workflow(path, mode, env):
    expected_filename, expected_name = WORKFLOWS[mode]
    if Path(path).name != expected_filename:
        raise RuntimeError("Unexpected workflow filename")
    workflow = json.loads(Path(path).read_text(encoding="utf-8"))
    if (workflow.get("name") != expected_name
            or workflow.get("id") != WORKFLOW_IDS[mode]):
        raise RuntimeError("Workflow identity mismatch")
    if not isinstance(workflow.get("nodes"), list) or not workflow["nodes"]:
        raise RuntimeError("Workflow nodes are missing")
    names = [n.get("name") for n in workflow["nodes"]]
    if any(not isinstance(n, str) for n in names) or len(names) != len(set(names)):
        raise RuntimeError("Duplicate or invalid node name")
    if not isinstance(workflow.get("connections"), dict):
        raise RuntimeError("Workflow connections are missing")
    if not isinstance(workflow.get("settings"), dict):
        raise RuntimeError("Workflow settings are missing")

    # Validate the Google Sheets nodes and ensure production/test isolation.
    sheet_names = SHEET_NODES[mode]
    sheets = [node for node in workflow["nodes"]
              if node.get("type") == "n8n-nodes-base.googleSheets"]
    expected_sheet = ("__ENV:SHAMAN_QUEUE_SPREADSHEET_ID__" if mode in QUEUE_MODES or mode == "apply"
                      else "__ENV:SHAMAN_QUEUE_TEST_SPREADSHEET_ID__")
    if len(sheets) != len(sheet_names) or {node["name"] for node in sheets} != sheet_names:
        raise RuntimeError("Google Sheets queue nodes are missing or duplicated")
    if any(node.get("parameters", {}).get("documentId", {}).get("value") != expected_sheet
           for node in sheets):
        raise RuntimeError("Production and test Sheets IDs are not isolated")
    # 公開するので、Webhook は合言葉（Header Auth の Credential）を確かめるものだけにする。
    for node in workflow["nodes"]:
        if node.get("type") == "n8n-nodes-base.webhook":
            params = node.get("parameters") or {}
            creds = node.get("credentials") or {}
            if (params.get("authentication") != "headerAuth" or set(creds) != {"httpHeaderAuth"}
                    or creds["httpHeaderAuth"].get("id") != RUN_WEBHOOK_CREDENTIAL_ID):
                raise RuntimeError("Webhook must require the run token (Header Auth): " + str(node.get("name")))
    if mode == "apply":
        # S04 is an internal subworkflow; no schedule, webhook, or queue mutation.
        allowed = {"n8n-nodes-base.executeWorkflowTrigger", "n8n-nodes-base.code", "n8n-nodes-base.if",
                   "n8n-nodes-base.googleSheets", "n8n-nodes-base.httpRequest"}
        triggers = [n for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.executeWorkflowTrigger"]
        if (any(n["type"] not in allowed for n in workflow["nodes"]) or len(triggers) != 1
                or triggers[0]["parameters"] != {"inputSource": "passthrough"}
                or any(n["parameters"].get("operation") != "read" for n in sheets)):
            raise RuntimeError("Apply workflow must be internal-only and read-only for Sheets")
        http = [n for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"]
        if (len(http) != 1 or http[0]["name"] != "WP: Apply Request"
                or set(http[0].get("credentials", {})) != {"httpBasicAuth"}
                or http[0]["credentials"]["httpBasicAuth"].get("id") != "__ENV:SHAMAN_WORDPRESS_MULTISITE_CREDENTIAL_ID__"):
            raise RuntimeError("Apply workflow must use only the shared WordPress credential")
    if mode == "test":
        # WordPress GET認証と、試験ドメインへの明示承認済み下書きPOSTだけを許す。
        # Google Drive は、P6（画像）の参考画像を読むだけ（探す・ダウンロードする）。OpenAI は P6 の画像と P3/P4 の正式な Responses API 経路だけ。
        # Webhook は、Actions から実行する入口（合言葉付き。上で確かめた）だけを許す。
        forbidden = {"n8n-nodes-base.discord", "n8n-nodes-base.wordpress"}
        for node in workflow["nodes"]:
            creds = set((node.get("credentials") or {}))
            params = node.get("parameters") or {}
            drive_read = (node.get("type") == "n8n-nodes-base.googleDrive"
                          and params.get("operation") in ("search", "download"))
            wp_auth_probe = (node.get("name") == "WP: Probe GET"
                             and node.get("type") == "n8n-nodes-base.httpRequest"
                             and creds == {"httpBasicAuth"}
                             and params.get("method") == "GET"
                             and params.get("genericAuthType") == "httpBasicAuth"
                             and "/wp-json/wp/v2/users/me?context=edit" in str(params.get("url", "")))
            wp_draft_probe = (node.get("name") == "WP: Test Draft POST"
                              and node.get("type") == "n8n-nodes-base.httpRequest"
                              and creds == {"httpBasicAuth"}
                              and params.get("method") == "POST"
                              and params.get("genericAuthType") == "httpBasicAuth"
                              and params.get("jsonBody") == "={{ $json.wpPostBody }}"
                              and "/wp-json/wp/v2/posts" in str(params.get("url", "")))
            openai_text = (node.get("name") in {"P1: openai", "P3: openai", "P4: openai"}
                           and node.get("type") == "n8n-nodes-base.httpRequest"
                           and creds == {"openAiApi"}
                           and params.get("method") == "POST"
                           and params.get("url") == "https://api.openai.com/v1/responses"
                           and params.get("nodeCredentialType") == "openAiApi"
                           and params.get("jsonBody") == "={{ $json.requestBody }}")
            if (node.get("type") in forbidden or "wordpressApi" in creds or "discordWebhookApi" in creds
                    or ("httpBasicAuth" in creds and not (wp_auth_probe or wp_draft_probe))
                    or (node.get("type") == "n8n-nodes-base.googleDrive" and not drive_read)
                    or ("openAiApi" in creds and not openai_text and node.get("name") != "P6: Generate Image")):
                raise RuntimeError("Prompt eval workflow must not touch WordPress, Discord, write to Drive"
                                   " or call OpenAI outside P6: " + str(node.get("name")))
    needed = set(EXPRESSION.findall(json.dumps(workflow, ensure_ascii=False)))
    unknown = {key for key in needed - PLACEHOLDERS if not CREDENTIAL_PLACEHOLDER.fullmatch(key)}
    if unknown:
        raise RuntimeError("Unknown workflow placeholders: " + ", ".join(sorted(unknown)))
    unresolved = [key for key in sorted(needed)
                  if CREDENTIAL_PLACEHOLDER.fullmatch(key) and not env.get(key, "").strip()]
    if unresolved:
        raise RuntimeError("Credential IDs were not resolved from n8n: " + ", ".join(unresolved))
    missing = [key for key in sorted(needed - set(unresolved)) if not env.get(key, "").strip()]
    if missing:
        raise RuntimeError("Missing Repository Variables: " + ", ".join(missing))
    bad_ids = [key for key in sorted(needed)
               if (key.endswith("_CREDENTIAL_ID") or key.endswith("_SPREADSHEET_ID"))
               and not ID_VALUE.fullmatch(env[key].strip())]
    if bad_ids:
        raise RuntimeError("Repository Variables must be plain IDs: " + ", ".join(bad_ids))
    # 試験用のシートが本番のシートと同じ ID なら、試験が本番のキューに書いてしまう。
    test_sheet = env.get("SHAMAN_QUEUE_TEST_SPREADSHEET_ID", "").strip()
    if test_sheet and test_sheet == env.get("SHAMAN_QUEUE_SPREADSHEET_ID", "").strip():
        raise RuntimeError("Test and production spreadsheet IDs must differ")
    if "SHAMAN_DRAFT_DIR" in needed:
        # luna（macOS）のパスとして判定する。どの OS でテストしても同じ結果にする。
        directory = PurePosixPath(env["SHAMAN_DRAFT_DIR"])
        if (not directory.is_absolute() or ".." in directory.parts
                or not str(directory).startswith("/Users/")):
            raise RuntimeError("SHAMAN_DRAFT_DIR must be a fixed macOS directory under /Users/")

    def replace(value):
        if isinstance(value, dict):
            return {k: replace(v) for k, v in value.items()}
        if isinstance(value, list):
            return [replace(v) for v in value]
        if isinstance(value, str):
            return EXPRESSION.sub(lambda m: env[m.group(1)].strip(), value)
        return value

    payload = replace({k: copy.deepcopy(workflow[k])
                       for k in ("name", "nodes", "connections", "settings")})
    if EXPRESSION.search(json.dumps(payload, ensure_ascii=False)):
        raise RuntimeError("Unresolved workflow placeholder")
    if mode in QUEUE_MODES:
        sites_path = Path(path).parent.parent / "config" / "sites.json"
        if not json.loads(sites_path.read_text(encoding="utf-8")):
            raise RuntimeError("sites.json is empty; production deployment refused")
        for node in payload["nodes"]:
            if node.get("type") == "n8n-nodes-base.code":
                script = node.get("parameters", {}).get("jsCode", "")
                if "require(" in script or "$env." in script:
                    raise RuntimeError("Production Code node still requires legacy runtime access: " + node["name"])
    return payload

class N8nHTTPError(RuntimeError):
    def __init__(self, status, method, path):
        self.status = status
        super().__init__("n8n API HTTP %d at %s %s" % (status, method, path.split("?")[0]))


class N8n:
    def __init__(self, base_url, key, open_url=None):
        self.url = base_url + "/api/v1"
        self.key = key
        self._open = open_url or urllib.request.urlopen

    def request(self, method, path, data=None):
        req = urllib.request.Request(self.url + path, method=method,
                                     headers={"Accept": "application/json", "X-N8N-API-KEY": self.key})
        if data is not None:
            req.add_header("Content-Type", "application/json")
            req.data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        try:
            with self._open(req, timeout=25) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise N8nHTTPError(exc.code, method, path) from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError("Cannot reach local n8n API") from None

    def list_workflows(self):
        return self._list("/workflows", "workflow")

    def list_credentials(self):
        # 名前・種類・ID だけが返る（Secret は返らない）。API キーに credential:list の権限が要る。
        try:
            return self._list("/credentials", "credential")
        except RuntimeError as exc:
            if "HTTP 403" in str(exc):
                raise RuntimeError("N8N_DEPLOY_API_KEY cannot list n8n Credentials (needs credential:list)") from None
            raise

    def _list(self, path, label):
        result, cursor, visited = [], None, set()
        while True:
            qs = "?limit=100" + ("&cursor=" + urllib.parse.quote(cursor) if cursor else "")
            obj = self.request("GET", path + qs)
            if not isinstance(obj.get("data"), list):
                raise RuntimeError("Invalid n8n " + label + " listing")
            result.extend(obj["data"])
            cursor = obj.get("nextCursor")
            if not cursor:
                return result
            if cursor in visited:
                raise RuntimeError("n8n pagination cursor loop")
            visited.add(cursor)

def credential_requirements(workflow):
    """Workflow が使う Credential。{変数: (種類, n8n の名前)}。同じ変数が別の Credential を指していれば止める。"""
    requirements = {}
    for node in workflow.get("nodes") or []:
        for cred_type, cred in (node.get("credentials") or {}).items():
            match = EXPRESSION.fullmatch(str((cred or {}).get("id", "")))
            if not match or not CREDENTIAL_PLACEHOLDER.fullmatch(match.group(1)):
                raise RuntimeError("Credential ID must be a placeholder: " + str(node.get("name")))
            name = (cred or {}).get("name")
            if not isinstance(name, str) or not name.strip():
                raise RuntimeError("Credential name is missing: " + str(node.get("name")))
            key = (cred_type, name)
            if requirements.setdefault(match.group(1), key) != key:
                raise RuntimeError("One placeholder points to different Credentials: " + match.group(1))
    return requirements

def _same_type_names(entries, cred_type):
    """見つからないとき、同じ種類の Credential の名前を示す（名前だけ。値は API も返さない）。"""
    names = sorted({str(e.get("name")) for e in entries if e.get("type") == cred_type})
    return "; same type in n8n: " + (", ".join(names) if names else "(none)")

def log_credential_names(entries):
    """実機の全 Credential の種類・名前だけをログに残す（#131）。"""
    rows = []
    for entry in entries:
        cred_type, name = entry.get("type"), entry.get("name")
        if not isinstance(cred_type, str) or not cred_type.strip() or not isinstance(name, str) or not name.strip():
            raise RuntimeError("Invalid n8n Credential type/name in listing")
        rows.append((cred_type, name))
    for cred_type, name in sorted(rows):
        # JSON の文字列エスケープで改行や制御文字を1行に閉じ込める。ID・値は出さない。
        print("SHAMAN_N8N_CREDENTIAL", json.dumps({"type": cred_type, "name": name}, ensure_ascii=False))


def resolve_credentials(client, requirements, names=None):
    """n8n の Credential を 1 件に決める。

    名前は問わない（n8n が付けた既定の名前のままでよい）。その種類の Credential が n8n に 1 件だけなら、それを使う。
    同じ種類が 2 件以上あるときだけ、Workflow に書いた名前と一致する 1 件を使う。
    決まらないものが 1 つでもあれば、全部を並べて、n8n を変える前に止める。
    names に dict を渡すと、決まった Credential の {ID: n8n の名前} を入れる（apply_credential_names で使う）。
    """
    if not requirements:
        return {}
    entries = client.list_credentials()
    log_credential_names(entries)
    resolved = {}
    selected = []
    problems = []
    for variable, (cred_type, name) in sorted(requirements.items()):
        same_type = [e for e in entries if e.get("type") == cred_type]
        hits = same_type if len(same_type) == 1 else [e for e in same_type if e.get("name") == name]
        if len(hits) != 1:
            reason = "not found: " if not same_type else ("is ambiguous: " if hits else "is ambiguous (name not matched): ")
            problems.append(reason + name + " (" + cred_type + ")" + _same_type_names(entries, cred_type))
            continue
        credential_id = str(hits[0].get("id") or "")
        if not ID_VALUE.fullmatch(credential_id):
            raise RuntimeError("n8n returned an invalid Credential ID: " + name)
        resolved[variable] = credential_id
        selected.append((cred_type, hits[0]["name"]))
        if names is not None:
            names[credential_id] = hits[0].get("name")
    if problems:
        raise RuntimeError("n8n Credential " + " | ".join(problems))
    for cred_type, name in sorted(selected):
        print("SHAMAN_N8N_CREDENTIAL_RESOLVED", json.dumps({"type": cred_type, "name": name}, ensure_ascii=False))
    return resolved

def apply_credential_names(payload, names):
    """ノードの Credential の名前を、n8n にある実際の名前にする。

    n8n は保存のとき、Credential の名前を ID の Credential の名前に書き換える。Workflow に書いた名前
    と n8n の実機の名前が違うと、読み戻しが一致しない。
    """
    for node in payload["nodes"]:
        for cred in (node.get("credentials") or {}).values():
            name = names.get(str((cred or {}).get("id", "")))
            if name:
                cred["name"] = name
    return payload

def _readback_differences(saved, payload):
    """読み戻しで違っていた所（ノードの名前とキーだけ。値は出さない）。"""
    diffs = []
    if saved.get("name") != payload["name"]:
        diffs.append("name")
    if saved.get("connections") != payload["connections"]:
        diffs.append("connections")
    saved_nodes = {n.get("name"): n for n in saved.get("nodes") or []}
    sent_nodes = {n.get("name"): n for n in payload["nodes"]}
    for node_name in sorted(set(saved_nodes) | set(sent_nodes), key=str):
        a, b = saved_nodes.get(node_name), sent_nodes.get(node_name)
        if a is None or b is None:
            diffs.append("node " + ("missing" if a is None else "added") + ": " + str(node_name))
        elif a != b:
            keys = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
            diffs.append("node " + str(node_name) + " [" + ", ".join(keys) + "]")
    if not diffs and saved.get("nodes") != payload["nodes"]:
        diffs.append("node order")
    return diffs

def deploy(client, payload, mode, publish):
    entries = client.list_workflows()
    # 命名設計の確認に使う実機の名前。ID や設定値を出さない。
    for entry_name in sorted(e["name"] for e in entries if isinstance(e.get("name"), str)):
        print("SHAMAN_N8N_WORKFLOW", json.dumps({"name": entry_name}, ensure_ascii=False))
    name = payload["name"]
    # 旧版を残したまま新規Workflowを増殖させない。既存の未公開旧版を同じIDで移行する。
    legacy_names = LEGACY_BY_MODE[mode]
    known = {name} | legacy_names
    matches = [entry for entry in entries if entry.get("name") in known]
    if len(matches) > 1:
        raise RuntimeError("Current and legacy SHAMAN workflows coexist; refuse ambiguous deployment")
    if matches:
        wf_id = str(matches[0]["id"])
        endpoint = "/workflows/" + urllib.parse.quote(wf_id, safe="")
        existing = client.request("GET", endpoint)
        if existing.get("name") not in known:
            raise RuntimeError("Workflow ID resolved to an unexpected name")
        if existing.get("active") and existing.get("name") in legacy_names:
            raise RuntimeError("Published legacy workflow must not be overwritten")
        client.request("PUT", endpoint + "?publishIfActive=false", payload)
    else:
        created = client.request("POST", "/workflows", payload)
        wf_id = str(created.get("id") or "")
        if not wf_id:
            raise RuntimeError("n8n did not return the created workflow ID")
    endpoint = "/workflows/" + urllib.parse.quote(wf_id, safe="")
    saved = client.request("GET", endpoint)
    if (saved.get("name") != name or saved.get("nodes") != payload["nodes"]
            or saved.get("connections") != payload["connections"]):
        raise RuntimeError("n8n workflow readback mismatch: " + "; ".join(_readback_differences(saved, payload)))
    if any(saved.get("settings", {}).get(k) != v for k, v in payload["settings"].items()):
        raise RuntimeError("n8n workflow settings readback mismatch")
    if publish:
        version = saved.get("versionId")
        if not isinstance(version, str) or not version:
            raise RuntimeError("n8n did not return a publishable versionId")
        client.request("POST", endpoint + "/publish", {"versionId": version})
        live = client.request("GET", endpoint)
        if not live.get("active") or live.get("activeVersionId") != version:
            raise RuntimeError("n8n published version does not match merged source")
        print("SHAMAN_PUBLISHED", mode, wf_id)
    else:
        print("SHAMAN_DRAFT_VERIFIED", mode, wf_id)

def unpublish_retired(client):
    """Resolve deployed IDs by exact name; preserve workflows and execution history."""
    def read(endpoint, wf_id, name):
        try:
            saved = client.request("GET", endpoint)
        except N8nHTTPError as exc:
            if exc.status == 404:
                return None
            raise
        if saved.get("id") != wf_id or saved.get("name") != name or not isinstance(saved.get("active"), bool):
            raise RuntimeError("Retired workflow identity/status mismatch: " + wf_id)
        return saved

    # Resolve every target before any mutation. JSON IDs are not deployed IDs.
    entries = client.list_workflows()
    targets = []
    for name in RETIRED_WORKFLOWS.values():
        matches = [entry for entry in entries if entry.get("name") == name]
        if len(matches) > 1:
            raise RuntimeError("Ambiguous retired workflow name: " + name)
        if not matches:
            targets.append((name, None, None))
            continue
        wf_id = matches[0].get("id")
        if not isinstance(wf_id, str) or not ID_VALUE.fullmatch(wf_id):
            raise RuntimeError("Invalid retired workflow ID: " + name)
        endpoint = "/workflows/" + urllib.parse.quote(wf_id, safe="")
        targets.append((name, wf_id, endpoint))

    # Preflight all identities and statuses before any POST.
    for name, wf_id, endpoint in targets:
        if endpoint is not None:
            read(endpoint, wf_id, name)

    for name, wf_id, endpoint in targets:
        saved = read(endpoint, wf_id, name) if endpoint is not None else None
        if saved is None:
            print("SHAMAN_RETIRED_ABSENT", name)
            continue
        if not saved["active"]:
            print("SHAMAN_RETIRED_INACTIVE", wf_id, name)
            continue
        try:
            client.request("POST", endpoint + "/unpublish")
        except N8nHTTPError as exc:
            if exc.status != 404:
                raise
        saved = read(endpoint, wf_id, name)
        if saved is None:
            print("SHAMAN_RETIRED_ABSENT", name)
            continue
        if saved["active"]:
            raise RuntimeError("Retired workflow still published: " + wf_id)
        print("SHAMAN_RETIRED_UNPUBLISHED", wf_id, name)


def main(argv=None, env=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=WORKFLOWS)
    parser.add_argument("--workflow", type=Path)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--unpublish-retired", action="store_true")
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    if args.unpublish_retired:
        if args.mode or args.workflow or args.publish:
            parser.error("--unpublish-retired cannot be combined with deployment arguments")
        url = validate_env(env, "test", True)
        unpublish_retired(N8n(url, env["N8N_DEPLOY_API_KEY"]))
        return
    if not args.mode or not args.workflow:
        parser.error("--mode and --workflow are required for deployment")
    url = validate_env(env, args.mode, args.publish)
    client = N8n(url, env["N8N_DEPLOY_API_KEY"])
    # Credential の ID と名前は、n8n にある Credential から種類で取る（Repository Variable に登録しない）。
    raw = json.loads(Path(args.workflow).read_text(encoding="utf-8"))
    names = {}
    resolved = resolve_credentials(client, credential_requirements(raw), names)
    payload = apply_credential_names(load_workflow(args.workflow, args.mode, {**env, **resolved}), names)
    deploy(client, payload, args.mode, args.publish)

if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        print("SHAMAN_DEPLOY_FAILED: " + str(exc), file=sys.stderr)
        sys.exit(1)
