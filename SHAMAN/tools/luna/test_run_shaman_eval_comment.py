import copy
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import run_shaman_eval_comment as c

ENV = {
    "GITHUB_EVENT_NAME": "issue_comment",
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_REPOSITORY": c.REPOSITORY,
    "GITHUB_ACTOR": "TomomasaSekino",
    "GITHUB_TRIGGERING_ACTOR": "TomomasaSekino",
    "GITHUB_RUN_ATTEMPT": "1",
}
EVENT = {
    "repository": {"full_name": c.REPOSITORY},
    "action": "created",
    "issue": {"number": 126, "state": "open"},
    "sender": {"login": "TomomasaSekino"},
    "comment": {"id": 123, "user": {"login": "TomomasaSekino"},
                "body": "/shaman-eval P2 case=wp1954"},
}


class TestComment(unittest.TestCase):
    def test_parses_all_current_steps(self):
        for step in c.STEPS:
            with self.subTest(step=step):
                values = c.parse("/shaman-eval " + step)
                self.assertEqual(values["SHAMAN_RUN_MODE"], "test")
                self.assertEqual(values["SHAMAN_EVAL_STEP"], step)
                self.assertEqual(values["SHAMAN_RECOVER_EXECUTION"], "")
        self.assertEqual(c.STEPS, set(c.STEP_ORDER) - {"WPD"})
        values = c.parse('/shaman-eval P1 keyword="アジング ロッド" site=site-a.example option="研究者として"')
        self.assertEqual(values["SHAMAN_EVAL_KEYWORD"], "アジング ロッド")
        self.assertEqual(values["SHAMAN_EVAL_SITE_ID"], "site-a.example")
        self.assertEqual(values["SHAMAN_EVAL_OPTION1"], "研究者として")
        values = c.parse("/shaman-eval P1 keyword=“アジング ロッド” option=“研究者として”")
        self.assertEqual(values["SHAMAN_EVAL_KEYWORD"], "アジング ロッド")
        self.assertEqual(values["SHAMAN_EVAL_OPTION1"], "研究者として")
        values = c.parse("/shaman-eval WP sites=a.example,b.example")
        self.assertEqual(values["SHAMAN_EVAL_SITE_ID"], "a.example,b.example")

    def test_semantic_validation_is_delegated(self):
        values = c.parse("/shaman-eval P4 input=bad execution=abc case=unknown model=future-model baseline=bad rounds=99")
        for key, expected in (("INPUT_ID", "bad"), ("INPUT_EXECUTION", "abc"),
                              ("INPUT_CASE", "unknown"), ("MODEL", "future-model"),
                              ("BASELINE_ID", "bad"), ("ROUNDS", "99")):
            self.assertEqual(values["SHAMAN_EVAL_" + key], expected)
        self.assertEqual(c.parse("/shaman-eval P2 case=wp1954")["SHAMAN_EVAL_ROUNDS"], "1")

    def test_rejects_bad_command_format(self):
        for body in (
            "hello", "/shaman-eval", "/shaman-eval WPD",
            "/shaman-eval production", "/shaman-eval P4 request=x",
            "/shaman-eval P4 input=R1-1 input=R2-1",
            "/shaman-eval P4 unknown=a", "/shaman-eval P4 input",
            "/shaman-eval P4 input=R1-1\n/shaman-eval P4",
            '/shaman-eval P1 keyword="unclosed',
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                c.parse(body)

    def test_event_authorization(self):
        self.assertEqual(c.authorize(EVENT, ENV), EVENT["comment"])
        for k in ENV:
            with self.subTest(key=k), self.assertRaises(ValueError):
                c.authorize(EVENT, {**ENV, k: "bad"})
        for key, val in (("number", 125), ("state", "closed"), ("pull_request", {})):
            event = copy.deepcopy(EVENT)
            event["issue"][key] = val
            with self.subTest(key=key), self.assertRaises(ValueError):
                c.authorize(event, ENV)
        for key in ("sender", "comment"):
            event = copy.deepcopy(EVENT)
            if key == "sender":
                event[key]["login"] = "other"
            else:
                event[key]["user"]["login"] = "other"
            with self.subTest(key=key), self.assertRaises(ValueError):
                c.authorize(event, ENV)
        with self.assertRaises(ValueError):
            c.authorize({**EVENT, "action": "edited"}, ENV)

    def test_delegates_to_existing_runner_and_logs_comment_id(self):
        run = Mock(return_value=1)
        with patch("builtins.print") as output:
            self.assertEqual(c.execute(EVENT, {**ENV, "SHAMAN_RECOVER_EXECUTION": "123",
                                               "SHAMAN_EVAL_INPUT_ID": "R2-1"}, run), 1)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["--mode", "test"])
        values = run.call_args.args[1]
        self.assertEqual(values["SHAMAN_EVAL_INPUT_CASE"], "wp1954")
        self.assertEqual(values["SHAMAN_EVAL_INPUT_ID"], "")
        self.assertEqual(values["SHAMAN_RECOVER_EXECUTION"], "")
        self.assertEqual(output.call_args.args[:2], ("SHAMAN_COMMENT_EVAL_START", 123))
        self.assertIn("wp1954", output.call_args.args[2])

    def test_invalid_or_rerun_never_calls_runner(self):
        run = Mock()
        event = copy.deepcopy(EVENT)
        event["comment"]["body"] = "/shaman-eval WPD"
        with self.assertRaises(ValueError):
            c.execute(event, ENV, run)
        with self.assertRaises(ValueError):
            c.execute(EVENT, {**ENV, "GITHUB_RUN_ATTEMPT": "2"}, run)
        run.assert_not_called()

    def test_dr_batch_runs_remaining_cases_and_passes_each_result(self):
        calls = []
        def run(mode, env):
            self.assertEqual(mode, "test")
            calls.append(env)
            n = len(calls)
            rid = f"R{n}-1"
            return json.dumps({"shamanRun": {"ok": True, "workflow": "test",
                "status": "完了", "executionId": str(n), "resultIds": rid,
                "results": [{"status": "成功", "resultId": rid}]}})
        with patch("builtins.print"):
            self.assertEqual(c.dr_batch("/shaman-eval DR_BATCH case=dr-xesta", ENV, run), 0)
        self.assertEqual(len(calls), 16)
        for i, case in enumerate(c.DR_CASES[1:]):
            for j, step in enumerate(("P2", "P3", "P4", "P5")):
                n = 4*i + j
                env = calls[n]
                self.assertEqual(env["SHAMAN_EVAL_STEP"], step)
                self.assertEqual(env["SHAMAN_EVAL_INPUT_CASE"], case if j == 0 else "")
                self.assertEqual(env["SHAMAN_EVAL_INPUT_ID"], "" if j == 0 else f"R{n}-1")
                self.assertEqual(env["SHAMAN_EVAL_MODEL"], c.DR_MODELS.get(step, ""))
                self.assertEqual(env["SHAMAN_EVAL_ROUNDS"], "1")

    def test_dr_batch_stops_on_failure_and_rejects_other_cases(self):
        run = Mock(return_value=json.dumps({"shamanRun": {"ok": True, "workflow": "test",
            "status": "完了", "executionId": "1", "resultIds": "R1-1",
            "results": [{"status": "エラー", "resultId": "R1-1"}]}}))
        with patch("builtins.print"), self.assertRaises(ValueError):
            c.dr_batch("/shaman-eval DR_BATCH case=dr-xesta", ENV, run)
        run.assert_called_once()
        run.reset_mock()
        for body in ("/shaman-eval DR_BATCH case=wp1954", "/shaman-eval DR_BATCH case=dr-xesta rounds=2",
                     "/shaman-eval DR_BATCH case=dr-xesta\n", "/shaman-eval DR_BATCH"):
            with self.assertRaises(ValueError):
                c.dr_batch(body, ENV, run)
        run.assert_not_called()

    def test_dr_batch_uses_existing_owner_gate(self):
        event = copy.deepcopy(EVENT)
        event["comment"]["body"] = "/shaman-eval DR_BATCH case=dr-xesta"
        with patch.object(c, "dr_batch", return_value=0) as batch:
            self.assertEqual(c.execute(event, ENV), 0)
            batch.assert_called_once_with(event["comment"]["body"], ENV)
            with self.assertRaises(ValueError):
                c.execute(event, {**ENV, "GITHUB_RUN_ATTEMPT": "2"})
            batch.assert_called_once()

    def test_production_one_is_owner_only_and_passes_one_keyword(self):
        event = copy.deepcopy(EVENT)
        event["comment"]["body"] = '/shaman-eval PRODUCTION_ONE keyword="アジング ハイギア ジグ 単"'
        with patch.object(c, "production_one", return_value=0) as run:
            self.assertEqual(c.execute(event, ENV), 0)
            run.assert_called_once_with("アジング ハイギア ジグ 単", ENV)
            with self.assertRaises(ValueError):
                c.execute(event, {**ENV, "GITHUB_RUN_ATTEMPT": "2"})
            event["comment"]["body"] += " rounds=2"
            with self.assertRaises(ValueError):
                c.execute(event, ENV)
            run.assert_called_once()

    def test_production_one_reads_evidence_without_regenerating(self):
        result = {"shamanRun": {"ok": True, "workflow": "production", "executionId": "123",
                                "rows": [{"status": "完了", "wpPostId": "456"}]}}
        run = Mock(return_value=json.dumps(result))
        common = {"KEYWORD": "kw", "siteId": "site-a.example", "route": "build", "p1OpenAI": True}
        data = [{**common, "llmStep": "P2", "p1Knowledge": "report", "researchText": "report"},
                {**common, "llmStep": "P5", "articleHtml": "<p>article</p>"}]
        execution = {"id": "123", "status": "success", "data": {"resultData": {"runData": {
            "LLM: Parse": [{"data": {"main": [[{"json": d}]]}} for d in data]
        }}}}
        read = Mock(return_value=execution)
        with patch("builtins.print") as log:
            self.assertEqual(c.production_one("kw", ENV, run, read), 0)
            self.assertIn("report", [x.args[0] for x in log.call_args_list])
            self.assertIn("<p>article</p>", [x.args[0] for x in log.call_args_list])
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], "production")
        self.assertEqual(run.call_args.args[1]["SHAMAN_PRODUCTION_ONE_KEYWORD"], "kw")
        read.assert_called_once_with("/executions/123?includeData=true")

    def test_actions_gate_and_shared_path(self):
        path = Path(__file__).resolve().parents[3] / ".github/workflows/run-shaman-n8n.yml"
        yml = path.read_text(encoding="utf-8")
        for text in (
            "issue_comment:\n    types: [created]",
            "github.event.issue.number == 126",
            "!github.event.issue.pull_request",
            "github.event.issue.state == 'open'",
            "github.event.sender.login == github.repository_owner",
            "github.event.comment.user.login == github.repository_owner",
            "github.run_attempt == '1'",
            "github.event_name == 'issue_comment' && 'test'",
            "cancel-in-progress: false",
            "ref: ${{ github.sha }}",
            "python3 SHAMAN/tools/luna/run_shaman_eval_comment.py",
        ):
            self.assertIn(text, yml)
        self.assertNotIn("${{ github.event.comment.body }}", yml)


if __name__ == "__main__":
    unittest.main()
