"""S04 generator, topology and deployment contract tests (no external requests)."""
import json
from pathlib import Path

import generate_workflows as gw
import generate_workflows_rewrite_apply as apply


def test_generated_apply_matches_source():
    wf = apply.build_workflow()
    assert wf == json.loads((Path(gw.OUT) / apply.FILENAME).read_text(encoding="utf-8"))
    assert (wf["id"], wf["name"], wf["active"]) == (apply.WORKFLOW_ID, apply.WORKFLOW_NAME, False)


def test_apply_is_internal_only_and_has_one_wp_node():
    wf = apply.build_workflow()
    nodes = {n["name"]: n for n in wf["nodes"]}
    assert len(nodes) == 7
    assert [n["name"] for n in nodes.values() if n["type"].endswith("Trigger")] == ["R3: Apply Input"]
    assert not any(n["type"] == "n8n-nodes-base.webhook" for n in nodes.values())
    assert nodes["R3: Apply Input"]["parameters"] == {"inputSource": "passthrough"}
    assert wf["connections"]["Apply: Done?"]["main"] == [[gw.cn("Apply: Result")], [gw.cn("WP: Apply Request")]]
    assert wf["connections"]["Apply: Advance"]["main"] == [[gw.cn("Apply: Done?")]]
    assert "Apply: Result" not in wf["connections"]
    http = nodes["WP: Apply Request"]
    assert http["credentials"]["httpBasicAuth"] == gw.WP_MULTISITE_CREDENTIAL
    assert http["onError"] == "continueRegularOutput"
    assert http["parameters"]["options"]["redirect"]["redirect"]["followRedirects"] is False
    assert "force" not in http["parameters"]["url"]
    assert "context=edit" in http["parameters"]["url"]
    assert [n["name"] for n in nodes.values() if n["type"] == "n8n-nodes-base.googleSheets"] == ["Sites: Read Registry"]
    assert nodes["Sites: Read Registry"]["parameters"]["operation"] == "read"
