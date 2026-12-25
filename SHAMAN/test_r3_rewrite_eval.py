"""Offline regression tests; run by existing SHAMAN pytest CI."""
import json
import re
import subprocess
from pathlib import Path

import generate_workflows as gw
import prompts
import r3_rewrite_eval as r3

BASE = Path(__file__).resolve().parent


def test_r3_workflow_isolated_and_deterministic():
    a = r3.buildRewriteMockWorkflow()
    b = r3.buildRewriteMockWorkflow()
    assert a == b
    assert not a["active"]
    assert a["settings"]["saveDataSuccessExecution"] == "all"
    assert a["settings"]["saveDataErrorExecution"] == "all"
    assert {n["type"] for n in a["nodes"]} == {
        "n8n-nodes-base.manualTrigger", "n8n-nodes-base.code"}
    assert all("credentials" not in n for n in a["nodes"])
    assert "originalHtml" not in json.dumps(a)
    prod = {n["name"]: n for n in gw.buildWorkflow()["nodes"]}
    actual = {n["name"]: n for n in a["nodes"]}
    assert actual["Parse Content"]["parameters"] == prod["Parse Content"]["parameters"]
    for name in ("Build P2 Request", "Build P3 Request", "Build P4 Request"):
        assert "rewritePlan" in actual[name]["parameters"]["jsCode"]
    assert len(a["connections"]) == len(a["nodes"]) - 1




def test_shared_prompt_constants_are_genre_neutral():
    for name, value in vars(prompts).items():
        if name.isupper() and isinstance(value, str):
            assert not re.search(r"アジ|釣|魚|ジグ|ロッド|漁港", value), name


def test_shared_request_builders_include_rewrite_plan():
    prod = {n["name"]: n for n in gw.buildWorkflow()["nodes"]}
    mock = {n["name"]: n for n in r3.buildRewriteMockWorkflow()["nodes"]}
    for step in (2, 3, 4):
        name = f"Build P{step} Request"
        assert mock[name]["parameters"] == prod[name]["parameters"]
        code = prod[name]["parameters"]["jsCode"]
        assert code.count("【承認済み改修計画】") == 1
    for step, providers in (("P3", ("openai", "gemini")), ("P4", ("openai", "gemini", "anthropic"))):
        for provider in providers:
            node = gw.eval_text_nodes(step, provider)[0]
            assert node["parameters"]["jsCode"].count("【承認済み改修計画】") == 1


def test_r3_no_retry_conditions_use_current_parse_item():
    import prompt_eval
    nodes = {n["name"]: n for n in prompt_eval.buildPromptEvalWorkflow()["nodes"]}
    for step in ("P2", "P4"):
        condition = nodes[f"Eval: R3 {step}?"]["parameters"]["conditions"]["conditions"][0]
        assert condition["operator"] == {"type": "boolean", "operation": "true", "singleValue": True}
        expression = condition["leftValue"]
        assert expression == "={{ !!$json.r3CaseId && $json.processType === 'rewrite' }}"
        # Evaluate the emitted expression, not a separately implemented predicate.
        js = "const assert = require('node:assert/strict'); const expr = " + json.dumps(expression[3:-2]) + "; const evaluate = $json => eval(expr); assert.equal(evaluate({r3CaseId:'wp1954-v2',processType:'rewrite'}), true); assert.equal(evaluate({r3CaseId:'dr',processType:'new'}), false); assert.equal(evaluate({}), false); assert.equal(evaluate({r3CaseId:''}), false);"
        subprocess.run(["node", "-e", js], check=True)




def test_live_probe_uses_real_parse_and_if_without_external_nodes():
    from tools.luna.check_r3_no_retry_live import build_probe
    import prompt_eval
    source = prompt_eval.buildPromptEvalWorkflow()
    by_name = {n["name"]: n for n in source["nodes"]}
    for step, parse in (("P2", "Parse Outline"), ("P4", "Parse Strengthened")):
        probe = build_probe(source, step, "offline-probe")
        nodes = {n["name"]: n for n in probe["nodes"]}
        for name in (parse, f"Eval: R3 {step}?", "Eval: R3 Gate", f"{step}: Retry?"):
            assert nodes[name]["parameters"] == by_name[name]["parameters"]
        assert probe["connections"][f"Eval: R3 {step}?"] == source["connections"][f"Eval: R3 {step}?"]
        assert {n["type"] for n in probe["nodes"]} == {
            "n8n-nodes-base.code", "n8n-nodes-base.if", "n8n-nodes-base.webhook"}
        assert all(not n.get("credentials") for n in probe["nodes"])
        assert "Retry sentinel" in nodes
