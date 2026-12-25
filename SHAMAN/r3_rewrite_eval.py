"""Temporary offline R3 evaluation; derives P2–P4 from the production generator."""
import argparse
import copy
import json
from pathlib import Path

import generate_workflows as gw

FILENAME = "SHAMAN_R3_Rewrite_Eval_Mock.json"
WF_ID = "shaman_r3_rewrite_mock"

INPUT_JS = r"""
return [{json:{
  processType:'rewrite', KEYWORD:'アジング ロッド', OPTION1:'軽量ジグ単を優先',
  SITENAME:'試験', AUTHOR:'試験', FIRSTPERSON:'僕', BASEURL:'https://example.com',
  p1Knowledge:'## メインキーワードと検索意図\nロッド選定\n## 関連キーワード\n感度\n## 記事に使える具体的な事実\n試験用の仮データ。公開不可。\n## 数値・製品仕様・固有名詞\nなし\n## 確認できなかった情報\nなし\n## 情報源\n模擬試験',
  rewritePlan:'選定基準を修正。確認済みの保持情報を維持。',
  MODEL_OUTLINE:__OUTLINE__, MODEL_P3:__P3__, MODEL_CLAUDE:__P4__
}}];
"""

MOCK_P2 = r"""
const q=$input.first().json;
if (!q.requestBody.includes(q.rewritePlan)) throw Error('R3_P2_PLAN_MISSING');
const outline=['## アジングロッドの選び方',...Array.from({length:5},(_,i)=>'### 選び方'+(i+1)),'## アジングロッドの使い方',...Array.from({length:5},(_,i)=>'### 使い方'+(i+1))].join('\n');
return [{json:{candidates:[{content:{parts:[{text:outline}]},finishReason:'STOP'}]}}];
"""
MOCK_P3 = r"""
const q=$input.first().json;
if (!q.requestBody.includes(q.rewritePlan)) throw Error('R3_P3_PLAN_MISSING');
const html=q.outlineText.split('\n').map(s=>s.startsWith('### ')?'<h3>'+s.slice(4)+'</h3><p>'+ 'あ'.repeat(800)+'</p><ul><li>要点</li></ul>':'<h2>'+s.slice(3)+'</h2>').join('')+'<p><a href="https://example.com/old">リンク</a></p>';
return [{json:{status:'completed',output:[{type:'message',content:[{type:'output_text',text:html}]}]}}];
"""
MOCK_P4 = r"""
const q=$input.first().json;
if (!q.requestBody.includes(q.rewritePlan)) throw Error('R3_P4_PLAN_MISSING');
return [{json:{candidates:[{content:{parts:[{text:q.htmlContent}]},finishReason:'STOP'}]}}];
"""
RESULT_JS = r"""
const q=$input.first().json;
if (q.p4Retry || q.p4QualityIssues || /<a\b/i.test(q.articleHtml)) throw Error('R3_OFFLINE_FAILED');
return [{json:{mode:'MOCK_ONLY',apiCalls:0,ok:true,articleHtml:q.articleHtml,rewritePlan:q.rewritePlan,
p2Request:$('Build P2 Request').first().json.requestBody,
p3Request:$('Build P3 Request').first().json.requestBody,
p4Request:$('Build P4 Request').first().json.requestBody}}];
"""


def _replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("R3 production node changed: " + old)
    return source.replace(old, new, 1)


def buildRewriteMockWorkflow():
    # Build the same production model transports and parser code, not a copied JSON.
    production = {n["name"]: n for n in gw.buildWorkflow()["nodes"]}
    nodes = []

    def add(node):
        node = copy.deepcopy(node)
        index = len(nodes)
        node["id"] = f"00000000-0000-4000-a000-{index+1:012d}"
        node["position"] = [index * 260, 0]
        nodes.append(node)

    def code(name, js):
        add(gw.code(name, js, [0, 0]))

    def shared(name, old=None, new=None):
        node = copy.deepcopy(production[name])
        if old is not None:
            node["parameters"]["jsCode"] = _replace_once(node["parameters"]["jsCode"], old, new)
        add(node)

    add({"name":"Manual Trigger", "type":"n8n-nodes-base.manualTrigger", "typeVersion":1, "parameters":{}})
    fixture = INPUT_JS.replace("__OUTLINE__", gw.js_str(gw.MODEL_OUTLINE)).replace("__P3__", gw.js_str(gw.MODEL_P3)).replace("__P4__", gw.js_str(gw.MODEL_P4))
    code("R3: Input", fixture)
    shared("Build P2 Request")  # PLAN_JS is now part of the shared production builder.
    code("R3: Mock P2", MOCK_P2)
    shared("Parse Outline", "if (issues.length && attempt < 2) {",
           "if (issues.length) throw Error('R3_NO_RETRY: ' + issues.join(' '));\nif (issues.length && attempt < 2) {")
    shared("Build P3 Request")
    code("R3: Mock P3", MOCK_P3)
    shared("Parse Content")  # exactly production link removal
    shared("Build P4 Request")
    code("R3: Mock P4", MOCK_P4)
    shared("Parse Strengthened", "if (issues.length > 0 && attempt < 2) {",
           "if (issues.length) throw Error('R3_NO_RETRY: ' + issues.join(NL));\nif (issues.length > 0 && attempt < 2) {")
    code("R3: Result", RESULT_JS)
    connections = {a["name"]: {"main": [[gw.cn(b["name"])]]} for a, b in zip(nodes, nodes[1:])}
    workflow = gw.wf("SHAMAN: R3 Rewrite Eval (temporary, offline)", nodes, connections, WF_ID)
    workflow["settings"] = {**workflow["settings"], "saveDataSuccessExecution":"all",
                            "saveDataErrorExecution":"all", "saveManualExecutions":True}
    return workflow


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(buildRewriteMockWorkflow(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
