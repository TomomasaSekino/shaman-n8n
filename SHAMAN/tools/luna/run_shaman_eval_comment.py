"""Owner-only Issue comment entry point for the existing Prompt Eval runner."""
import json
import os
import re
from pathlib import Path
import shlex
import sys

import run_shaman_workflow as runner

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from prompt_eval import STEP_ORDER

REPOSITORY = "TomomasaSekino/SHAMAN"
ISSUE = 126
PREFIX = "/shaman-eval"
STEPS = set(STEP_ORDER) - {"WPD"}
KEYS = {"input", "execution", "case", "baseline", "model",
        "rounds", "keyword", "site", "option", "sites"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def authorize(event, env):
    owner = REPOSITORY.split("/")[0]
    issue = event.get("issue") or {}
    comment = event.get("comment") or {}
    require(env.get("GITHUB_EVENT_NAME") == "issue_comment"
            and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_REPOSITORY") == REPOSITORY
            and env.get("GITHUB_ACTOR") == owner
            and env.get("GITHUB_TRIGGERING_ACTOR") == owner
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and (event.get("repository") or {}).get("full_name") == REPOSITORY
            and event.get("action") == "created"
            and issue.get("number") == ISSUE
            and issue.get("state") == "open"
            and "pull_request" not in issue
            and (event.get("sender") or {}).get("login") == owner
            and (comment.get("user") or {}).get("login") == owner,
            "unauthorized comment event")
    require(type(comment.get("id")) is int and comment["id"] > 0, "invalid comment ID")
    return comment


def parse(body):
    require(isinstance(body, str) and 0 < len(body) <= 4000
            and not any(ord(c) < 32 or ord(c) == 127 for c in body)
            and body.startswith(PREFIX + " "), "expected one command line")
    parts = shlex.split(body.replace("“", '"').replace("”", '"'))
    require(len(parts) >= 2 and parts[0] == PREFIX and parts[1] in STEPS,
            "unsupported evaluation step")
    step = parts[1]
    args = {}
    for part in parts[2:]:
        key, sep, value = part.partition("=")
        require(sep and key in KEYS and key not in args, "invalid or duplicate argument")
        args[key] = value
    # Match manual dispatch: the runner / n8n own all semantic validation.
    return {
        "SHAMAN_RUN_MODE": "test",
        "SHAMAN_INSPECT_EXECUTION": "",
        "SHAMAN_RECOVER_EXECUTION": "",
        "SHAMAN_EVAL_STEP": step,
        "SHAMAN_EVAL_KEYWORD": args.get("keyword", ""),
        "SHAMAN_EVAL_OPTION1": args.get("option", ""),
        "SHAMAN_EVAL_SITE_ID": args.get("sites", "") if step == "WP" else args.get("site", ""),
        "SHAMAN_EVAL_INPUT_ID": args.get("input", ""),
        "SHAMAN_EVAL_INPUT_EXECUTION": args.get("execution", ""),
        "SHAMAN_EVAL_INPUT_CASE": args.get("case", ""),
        "SHAMAN_EVAL_BASELINE_ID": args.get("baseline", ""),
        "SHAMAN_EVAL_MODEL": args.get("model", ""),
        "SHAMAN_EVAL_ROUNDS": args.get("rounds", "1"),
    }


# The reviewed browser-DR comparison cases, in the agreed order.
DR_CASES = ("dr-kemihotaru", "dr-xesta", "dr-gulp", "dr-line-twist", "dr-initial-cost")
DR_MODELS = {"P3": "gpt-6.2-sol", "P4": "gemini-4-neon"}


def dr_batch(body, env, run=runner.run):
    # Explicit owner command only. Never replay completed paid steps on failure.
    match = re.fullmatch(r"/shaman-eval DR_BATCH case=([a-z0-9-]+)", body)
    require(match is not None and match.group(1) in DR_CASES, "invalid DR_BATCH start case")
    for case in DR_CASES[DR_CASES.index(match.group(1)):]:
        result_id = ""
        for step in ("P2", "P3", "P4", "P5"):
            cmd = PREFIX + " " + step + (" case=" + case if step == "P2" else " input=" + result_id)
            if step in DR_MODELS:
                cmd += " model=" + DR_MODELS[step]
            print("SHAMAN_DR_STEP_START", case, step, flush=True)
            output = run("test", {**env, **parse(cmd)})
            result = json.loads(output)["shamanRun"]
            rows = result.get("results")
            rid = result.get("resultIds")
            require(result.get("ok") is True and result.get("workflow") == "test"
                    and result.get("status") == "完了" and isinstance(rid, str)
                    and re.fullmatch(r"R[0-9]+-1", rid)
                    and rid == "R" + str(result.get("executionId")) + "-1"
                    and isinstance(rows, list) and len(rows) == 1
                    and rows[0].get("status") == "成功" and rows[0].get("resultId") == rid,
                    "DR_BATCH stopped: " + case + " " + step + " did not return one successful result")
            result_id = rid
            print("SHAMAN_DR_STEP_OK", case, step, result_id, flush=True)
            print(output, flush=True)
    print("SHAMAN_DR_BATCH_OK", flush=True)
    return 0


def production_one(keyword, env, run=runner.run, read=None):
    """Evaluate the single production article without generating it again or exposing credentials."""
    output = run("production", {**env, "SHAMAN_PRODUCTION_ONE_KEYWORD": keyword,
                                "SHAMAN_RECOVER_EXECUTION": "", "SHAMAN_EVAL_INPUT_CASE": ""})
    result = json.loads(output)["shamanRun"]
    rows = result.get("rows") or []
    execution_id = str(result.get("executionId", ""))
    require(result.get("ok") is True and result.get("workflow") == "production"
            and re.fullmatch(r"[0-9]+", execution_id)
            and len(rows) == 1 and rows[0].get("status") == "完了"
            and re.fullmatch(r"[0-9]+", str(rows[0].get("wpPostId", ""))),
            "productionOne did not return exactly one completed article")
    print("SHAMAN_PRODUCTION_ONE_RESULT", runner.redact(output, env), flush=True)
    get = read or runner._api_get(env, runner.urllib.request.urlopen)
    execution = get("/executions/" + execution_id + "?includeData=true")
    require(str(execution.get("id")) == execution_id and execution.get("status") == "success",
            "productionOne completed; execution evidence unavailable (do not rerun)")
    runs = ((execution.get("data") or {}).get("resultData") or {}).get("runData") or {}
    outputs = []
    for node in runs.get("LLM: Parse") or []:
        for branch in (node.get("data") or {}).get("main") or []:
            for item in branch or []:
                d = item.get("json") or {}
                if d.get("KEYWORD") == keyword and d.get("siteId") == "site-a.example":
                    outputs.append(d)
    research = next((d for d in outputs if d.get("llmStep") == "P2" and (d.get("p1OpenAI") or d.get("p1Dr"))
                     and isinstance(d.get("researchText"), str) and d["researchText"]), None)
    article = next((d for d in reversed(outputs) if d.get("llmStep") == "P5"
                    and d.get("route") == "build" and isinstance(d.get("articleHtml"), str)
                    and d["articleHtml"]), None)
    require(research is not None and article is not None,
            "productionOne completed; P1/P4 evidence unavailable (do not rerun)")
    for name, value in (("RESEARCH", research["researchText"]), ("ARTICLE", article["articleHtml"])):
        # Public-facing article text and public research only; never dump request headers, execution, or config.
        print("SHAMAN_PRODUCTION_ONE_" + name + "_BEGIN", flush=True)
        print(runner.redact(value, env), flush=True)
        print("SHAMAN_PRODUCTION_ONE_" + name + "_END", flush=True)
    return 0


def execute(event, env, run=runner.cli):
    comment = authorize(event, env)
    body = comment.get("body")
    if isinstance(body, str) and body.startswith(PREFIX + " PRODUCTION_ONE"):
        require(len(body) <= 4000 and not any(ord(c) < 32 or ord(c) == 127 for c in body),
                "expected one command line")
        parts = shlex.split(body)
        require(len(parts) == 3 and parts[:2] == [PREFIX, "PRODUCTION_ONE"]
                and parts[2].startswith("keyword=") and parts[2][8:].strip(),
                "expected PRODUCTION_ONE keyword=...")
        print("SHAMAN_PRODUCTION_ONE_START", comment["id"], flush=True)
        return production_one(parts[2][8:].strip(), env)
    if isinstance(body, str) and body.startswith(PREFIX + " DR_BATCH"):
        return dr_batch(body, env)
    values = parse(body)
    # JSON escapes control characters; redact secrets just like the existing runner.
    inputs = {k: v for k, v in values.items() if k.startswith("SHAMAN_EVAL_")}
    print("SHAMAN_COMMENT_EVAL_START", comment["id"],
          runner.redact(json.dumps(inputs, ensure_ascii=False), env), flush=True)
    return run(["--mode", "test"], {**env, **values})


def main():
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        return execute(event, dict(os.environ))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        print("SHAMAN_COMMENT_EVAL_REJECTED: " + runner.redact(str(exc), os.environ), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
