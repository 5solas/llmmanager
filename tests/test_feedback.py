from __future__ import annotations

import json
import os
import platform
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmmanager import __version__
from llmmanager.errors import LlmManagerError
from llmmanager.feedback import build_feedback, redact
from llmmanager.site import HOME_ENV
from tests.support import make_site

HOST = "llm.corp.example"
BASE_URL = "http://%s:8000/v1" % HOST
KEY = "s3cr3t-value-123"


def corp_site():
    return make_site({"models": {"strong": {"base_url": BASE_URL}, "fast": {"base_url": BASE_URL}}})


class TempHomeCase(unittest.TestCase):
    """Runs every test with "~" redirected to a temp folder and no API key set."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.home = self.temp / "home"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {HOME_ENV: str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CORP_LLM_API_KEY", None)
        self.site = corp_site()


class RedactTest(TempHomeCase):
    def test_model_base_url_host_is_replaced(self):
        out = redact("GET %s/models failed" % BASE_URL, self.site)
        self.assertEqual(out, "GET http://<host>/v1/models failed")

    def test_other_urls_lose_host_and_port(self):
        out = redact("see https://other.example.org:8443/a/b and http://10.1.2.3/x", self.site)
        self.assertEqual(out, "see https://<host>/a/b and http://<host>/x")

    def test_url_credentials_are_removed_with_the_host(self):
        out = redact("proxy http://user:pw@proxy.example:3128/ used", self.site)
        self.assertEqual(out, "proxy http://<host>/ used")

    def test_model_host_without_scheme_is_replaced(self):
        out = redact("connection refused: %s:8000 (LLM.Corp.Example)" % HOST, self.site)
        self.assertNotIn(HOST, out.lower())
        self.assertEqual(out, "connection refused: <host> (<host>)")

    def test_model_host_is_not_replaced_inside_a_longer_word(self):
        site = make_site({"models": {"strong": {"base_url": "http://llm:8000/v1"}, "fast": {"base_url": "http://llm:8000/v1"}}})
        self.assertEqual(redact("llmmanager called llm", site), "llmmanager called <host>")

    def test_api_key_present_in_the_environment_is_replaced(self):
        with mock.patch.dict(os.environ, {"CORP_LLM_API_KEY": KEY}):
            out = redact("sent key=%s to server" % KEY, self.site)
        self.assertEqual(out, "sent key=<key> to server")

    def test_keys_of_both_models_are_replaced(self):
        site = make_site({"models": {"fast": {"provider_id": "other", "api_key_env": "OTHER_LLM_KEY"}}})
        with mock.patch.dict(os.environ, {"CORP_LLM_API_KEY": KEY, "OTHER_LLM_KEY": "zz-other-key"}):
            out = redact("%s and zz-other-key" % KEY, site)
        self.assertEqual(out, "<key> and <key>")

    def test_text_is_unchanged_when_no_key_is_set(self):
        self.assertEqual(redact("nothing secret here", self.site), "nothing secret here")

    def test_home_path_becomes_tilde(self):
        target = self.home / ".config" / "opencode" / "opencode.jsonc"
        out = redact("wrote %s" % target, self.site)
        self.assertEqual(out, "wrote ~%s.config%sopencode%sopencode.jsonc" % (os.sep, os.sep, os.sep))

    def test_home_path_with_forward_slashes_becomes_tilde(self):
        out = redact("wrote %s/x.txt" % self.home.as_posix(), self.site)
        self.assertEqual(out, "wrote ~/x.txt")

    def test_real_home_path_becomes_tilde(self):
        real = self.temp / "realhome"
        with mock.patch.object(Path, "home", return_value=real):
            out = redact("cwd %s" % (real / "work"), self.site)
        self.assertEqual(out, "cwd ~%swork" % os.sep)

    def test_authorization_header_value_is_replaced(self):
        out = redact("Authorization: Bearer abc.DEF-123_x\nnext line", self.site)
        self.assertEqual(out, "Authorization: <key>\nnext line")
        out = redact('{"Authorization": "Basic dXNlcjpwYXNz"}', self.site)
        self.assertNotIn("dXNlcjpwYXNz", out)
        self.assertIn("<key>", out)

    def test_authorization_value_of_any_scheme_is_replaced_whole(self):
        out = redact("Authorization: ApiKey SECRETTOKEN1\nnext line", self.site)
        self.assertEqual(out, "Authorization: <key>\nnext line")
        out = redact("> Proxy-Authorization: Negotiate YIIKSECRET==\r\n> Accept: */*", self.site)
        self.assertEqual(out, "> Proxy-Authorization: <key>\r\n> Accept: */*")
        out = redact("authorization=PlainSecretValue9", self.site)
        self.assertEqual(out, "authorization=<key>")

    def test_digest_authorization_parameters_are_replaced(self):
        text = '> Authorization: Digest username="kim", realm="corp", response="deadbeef"\n< HTTP/1.1 407'
        self.assertEqual(redact(text, self.site), "> Authorization: <key>\n< HTTP/1.1 407")

    def test_quoted_authorization_value_is_replaced_up_to_its_closing_quote(self):
        out = redact('{"Authorization": "ApiKey SECRET TOKEN1", "Accept": "*/*"}', self.site)
        self.assertEqual(out, '{"Authorization": "<key>", "Accept": "*/*"}')
        out = redact("{'Proxy-Authorization': 'Negotiate YIIKSECRET==', 'X': 1}", self.site)
        self.assertEqual(out, "{'Proxy-Authorization': '<key>', 'X': 1}")
        out = redact('{\\"Authorization\\": \\"ApiKey SECRETTOKEN1\\", \\"n\\": 1}', self.site)
        self.assertEqual(out, '{\\"Authorization\\": \\"<key>\\", \\"n\\": 1}')

    def test_quoted_authorization_header_is_replaced_up_to_its_closing_quote(self):
        out = redact("curl -H 'Authorization: ApiKey SECRETTOKEN1' -H 'Accept: a/b' x.txt", self.site)
        self.assertEqual(out, "curl -H 'Authorization: <key>' -H 'Accept: a/b' x.txt")
        out = redact('curl -H "Authorization: Digest username=\\"kim\\", response=\\"deadbeef\\"" -o out.txt', self.site)
        self.assertEqual(out, 'curl -H "Authorization: <key>" -o out.txt')

    def test_redacting_authorization_twice_changes_nothing_more(self):
        text = "\n".join(
            [
                "Authorization: ApiKey SECRETTOKEN1",
                'Proxy-Authorization: Digest username="kim", response="deadbeef"',
                '{"Authorization": "Negotiate YIIKSECRET==", "Accept": "*/*"}',
                "curl -H 'Authorization: ApiKey SECRETTOKEN1' x.txt",
            ]
        )
        once = redact(text, self.site)
        for secret in ("SECRETTOKEN1", "kim", "deadbeef", "YIIKSECRET"):
            self.assertNotIn(secret, once)
        self.assertEqual(redact(once, self.site), once)

    def test_bearer_token_without_header_name_is_replaced(self):
        out = redact("curl -H 'X-Auth: bearer tok_12345678' ...", self.site)
        self.assertNotIn("tok_12345678", out)
        self.assertIn("bearer <key>", out)

    def test_redacting_twice_changes_nothing_more(self):
        text = "Authorization: Bearer abc123\nGET %s/models\nBearer zzz999" % BASE_URL
        once = redact(text, self.site)
        self.assertEqual(redact(once, self.site), once)


LONG_ID = "003-add-retry-to-http-client"


class BuildFeedbackTest(TempHomeCase):
    def setUp(self):
        super().setUp()
        self.runs = self.temp / "runs"

    def write_run(self, run_id, rows, status="finished"):
        run = self.runs / run_id
        run.mkdir(parents=True)
        (run / "state.json").write_text(json.dumps({"status": status, "current": "secret-current"}), encoding="utf-8")
        with open(str(run / "results.jsonl"), "w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return run

    def write_log(self, run, task_id, attempt, name, text):
        folder = run / "tasks" / task_id / ("attempt-%d" % attempt)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")

    def mixed_run(self, run_id="20261130-010203"):
        rows = [
            {
                "task_id": "001-setup",
                "status": "passed",
                "strategy": "single",
                "attempts": [
                    {"number": 1, "model_alias": "strong", "mode": "fresh", "engine_ok": True,
                     "checks_ok": True, "review_ok": None, "duration_s": 40.5, "failure": ""}
                ],
                "duration_s": 41.0,
                "reason": "",
                "branch": "llmmanager/20261130-010203",
                "commit": "abc1234",
                "extra": {},
            },
            {
                "task_id": LONG_ID,
                "status": "failed",
                "strategy": "refine",
                "attempts": [
                    {"number": 1, "model_alias": "strong", "mode": "fresh", "engine_ok": True,
                     "checks_ok": False, "review_ok": None, "duration_s": 100.0,
                     "failure": "[FAIL] command: pytest\nsecond failure line"},
                    {"number": 2, "model_alias": "fast", "mode": "fix", "engine_ok": False,
                     "checks_ok": False, "review_ok": None, "duration_s": 77.25,
                     "failure": "agent timed out in %s\ntraceback detail" % LONG_ID},
                ],
                "duration_s": 180.0,
                "reason": "Secret Project Titan retry logic is wrong",
                "branch": "",
                "commit": "",
                "extra": {"comparison": "private-extra-value"},
            },
            {
                "task_id": "004-docs",
                "status": "skipped",
                "strategy": "single",
                "attempts": [],
                "duration_s": 0.0,
                "reason": "waiting for: %s" % LONG_ID,
                "branch": "",
                "commit": "",
                "extra": {},
            },
        ]
        run = self.write_run(run_id, rows)
        self.write_log(run, "001-setup", 1, "checks.txt", "PASSED-TASK-LOG")
        self.write_log(run, LONG_ID, 1, "checks.txt", "FIRST-ATTEMPT-LOG")
        self.write_log(run, LONG_ID, 2, "checks.txt", "[FAIL] command: pytest\nLAST-CHECKS-LINE for %s" % LONG_ID)
        self.write_log(run, LONG_ID, 2, "stderr.log", "connect %s refused\nLAST-STDERR-LINE" % BASE_URL)
        return run

    def build(self, **kwargs):
        kwargs.setdefault("runs_root", self.runs)
        return build_feedback(self.site, **kwargs)

    def test_begins_with_a_korean_note(self):
        text = self.build()
        first = text.splitlines()[0]
        self.assertIn("공유하기 전에", first)
        self.assertIn("읽어", first)
        self.assertIn("작업 내용과 코드는 기본적으로 포함하지 않습니다", text.split("==")[0])

    def test_contains_versions(self):
        text = self.build(tool_versions={"opencode": "2.0.1\n", "hermes": "0.9"})
        self.assertIn("llmmanager: %s" % __version__, text)
        self.assertIn("python: %s" % platform.python_version(), text)
        self.assertIn("platform: %s" % platform.platform(), text)
        self.assertIn("opencode: 2.0.1", text)
        self.assertIn("hermes: 0.9", text)

    def test_site_summary_has_models_roles_limits_and_engine_command_but_no_urls_or_keys(self):
        with mock.patch.dict(os.environ, {"CORP_LLM_API_KEY": KEY}):
            text = self.build()
        self.assertIn("nemotron-3.5-super-vl", text)
        self.assertIn("gemma-4-26b", text)
        self.assertIn("131072", text)
        self.assertIn("thinking=toggle", text)
        self.assertIn("thinking=off", text)
        self.assertIn('"review": "opposite"', text)
        self.assertIn('"max_attempts": 3', text)
        self.assertIn('"--agent", "{agent}"', text)
        self.assertNotIn(HOST, text)
        self.assertNotIn("http", text)
        self.assertNotIn(KEY, text)
        self.assertNotIn("CORP_LLM_API_KEY", text)

    def test_probe_text_and_check_outputs_are_included_and_redacted(self):
        text = self.build(
            probe_text="strong: ok at %s" % BASE_URL,
            check_outputs={"hermes config check": "all good, Authorization: Bearer tok123"},
        )
        self.assertIn("strong: ok at http://<host>/v1", text)
        self.assertIn("hermes config check", text)
        self.assertIn("all good", text)
        self.assertNotIn("tok123", text)
        self.assertNotIn(HOST, text)

    def test_counts_and_state_of_the_run(self):
        self.mixed_run()
        text = self.build()
        self.assertIn("== run 20261130-010203 ==", text)
        self.assertIn("state: finished", text)
        self.assertIn("counts: total=3 passed=1 failed=1 skipped=1 error=0", text)
        self.assertNotIn("secret-current", text)

    def test_task_ids_are_replaced_and_private_fields_left_out(self):
        self.mixed_run()
        text = self.build()
        for alias in ("task-1", "task-2", "task-3"):
            self.assertIn('"task": "%s"' % alias, text)
        for hidden in ("001-setup", LONG_ID, "004-docs", "Titan", "waiting for", "private-extra-value", "abc1234"):
            self.assertNotIn(hidden, text)

    def test_result_lines_keep_status_strategy_models_durations_and_first_failure_lines(self):
        self.mixed_run()
        text = self.build()
        rows = [json.loads(line) for line in text.splitlines() if line.startswith('{"task"')]
        self.assertEqual([row["task"] for row in rows], ["task-1", "task-2", "task-3"])
        failed = rows[1]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["strategy"], "refine")
        self.assertEqual(failed["duration_s"], 180.0)
        self.assertEqual([a["model_alias"] for a in failed["attempts"]], ["strong", "fast"])
        self.assertEqual([a["duration_s"] for a in failed["attempts"]], [100.0, 77.25])
        self.assertEqual(failed["attempts"][0]["failure"], "[FAIL] command: pytest")
        self.assertEqual(failed["attempts"][1]["failure"], "agent timed out in task-2")
        self.assertNotIn("second failure line", text)
        self.assertNotIn("traceback detail", text)
        self.assertEqual(set(failed), {"task", "status", "strategy", "duration_s", "attempts"})

    def test_failed_task_log_tails_come_from_the_last_attempt(self):
        self.mixed_run()
        text = self.build()
        self.assertIn("LAST-CHECKS-LINE for task-2", text)
        self.assertIn("LAST-STDERR-LINE", text)
        self.assertIn("connect http://<host>/v1 refused", text)
        self.assertNotIn("FIRST-ATTEMPT-LOG", text)
        self.assertNotIn("PASSED-TASK-LOG", text)

    def test_last_attempt_is_chosen_by_number_not_by_name_order(self):
        run = self.write_run("r1", [{"task_id": "t", "status": "error", "attempts": []}])
        self.write_log(run, "t", 9, "checks.txt", "NINTH")
        self.write_log(run, "t", 10, "checks.txt", "TENTH")
        text = self.build()
        self.assertIn("TENTH", text)
        self.assertNotIn("NINTH", text)
        self.assertIn("error=1", text)

    def test_log_tail_is_limited_to_max_log_chars(self):
        run = self.write_run("r1", [{"task_id": "t", "status": "failed", "attempts": []}])
        self.write_log(run, "t", 1, "checks.txt", "HEAD-MARK " + "x" * 500 + " TAIL-MARK")
        text = self.build(max_log_chars=50)
        self.assertIn("TAIL-MARK", text)
        self.assertNotIn("HEAD-MARK", text)
        self.assertNotIn("x" * 51, text)
        self.assertIn("truncated", text)

    def test_secret_cut_by_the_tail_limit_does_not_leak_in_part(self):
        run = self.write_run("r1", [{"task_id": "001-x", "status": "failed", "attempts": []}])
        self.write_log(run, "001-x", 1, "stderr.log", "padding " * 20 + KEY + " end")
        with mock.patch.dict(os.environ, {"CORP_LLM_API_KEY": KEY}):
            text = self.build(max_log_chars=len(" end") + 6)
        self.assertNotIn(KEY[-6:], text)
        self.assertIn("<key> end", text)

    def test_key_that_contains_a_task_id_is_still_masked_in_logs(self):
        run = self.write_run("r1", [{"task_id": "value", "status": "failed", "attempts": []}])
        self.write_log(run, "value", 1, "checks.txt", "token %s rejected" % KEY)
        with mock.patch.dict(os.environ, {"CORP_LLM_API_KEY": KEY}):
            text = self.build()
        self.assertIn("token <key> rejected", text)
        self.assertNotIn("s3cr3t", text)

    def test_authorization_in_a_failure_line_is_masked_and_the_result_line_stays_json(self):
        failures = [
            "curl: Proxy-Authorization: Negotiate YIIKSECRET==\nmore",
            '{"Authorization": ApiKey SECRETTOKEN1, "n": 1}',
            'sent -H "Authorization: ApiKey SECRETTOKEN1" to server',
        ]
        attempts = [{"number": number, "failure": failure} for number, failure in enumerate(failures, 1)]
        self.write_run("r1", [{"task_id": "a", "status": "failed", "attempts": attempts}])
        text = self.build()
        self.assertNotIn("YIIKSECRET", text)
        self.assertNotIn("SECRETTOKEN1", text)
        row = [json.loads(line) for line in text.splitlines() if line.startswith('{"task"')][0]
        self.assertEqual(
            [attempt["failure"] for attempt in row["attempts"]],
            [
                "curl: Proxy-Authorization: <key>",
                '{"Authorization": <key>',
                'sent -H "Authorization: <key>" to server',
            ],
        )

    def test_short_task_id_is_not_replaced_inside_longer_names(self):
        checks = "[FAIL] command: pytest tests/test_api.py\nFAILED tests/test_api.py::test_latest - AssertionError"
        attempt = {"number": 1, "model_alias": "strong", "mode": "fresh", "engine_ok": True,
                   "checks_ok": False, "review_ok": None, "duration_s": 1.0, "failure": checks}
        run = self.write_run("r1", [{"task_id": "test", "status": "failed", "attempts": [attempt]}])
        self.write_log(run, "test", 1, "checks.txt", checks)
        self.write_log(run, "test", 1, "stderr.log", "open test.py, latest.txt and my-test-file: exit 1.5")
        text = self.build()
        self.assertIn(checks, text)
        self.assertIn("open test.py, latest.txt and my-test-file: exit 1.5", text)
        row = [json.loads(line) for line in text.splitlines() if line.startswith('{"task"')][0]
        self.assertEqual(row["attempts"][0]["failure"], "[FAIL] command: pytest tests/test_api.py")

    def test_task_id_standing_as_a_whole_name_is_replaced(self):
        run = self.write_run("r1", [{"task_id": "test", "status": "failed", "attempts": []}])
        self.write_log(
            run,
            "test",
            1,
            "stderr.log",
            "read ready/test.md\nwrote tasks\\test\\attempt-1\\brief.md\nllmmanager: test Add a thing\n"
            "task test: stopped in test.\nwaiting for test...\ntest",
        )
        text = self.build()
        for expected in (
            "read ready/task-1.md",
            "wrote tasks\\task-1\\attempt-1\\brief.md",
            "llmmanager: task-1 Add a thing",
            "task task-1: stopped in task-1.",
            "waiting for task-1...",
        ):
            self.assertIn(expected, text)
        self.assertTrue(text.endswith("\ntask-1\n"))

    def test_task_id_in_a_candidate_branch_name_is_replaced(self):
        run = self.write_run("r1", [{"task_id": LONG_ID, "status": "failed", "attempts": []}])
        self.write_log(run, LONG_ID, 1, "stderr.log", "fatal: 'llmmanager/r1-%s-B' is already checked out" % LONG_ID)
        text = self.build()
        self.assertIn("fatal: 'llmmanager/r1-task-1-B' is already checked out", text)
        self.assertNotIn(LONG_ID, text)

    def test_result_line_with_unicode_line_separators_is_kept(self):
        rows = [
            {"task_id": "a-first", "status": "passed", "attempts": []},
            {
                "task_id": "b-second",
                "status": "failed",
                "attempts": [
                    {"number": 1, "model_alias": "fast", "mode": "fresh", "engine_ok": True, "checks_ok": False,
                     "review_ok": None, "duration_s": 2.0, "failure": "checks failed\u0085more detail"}
                ],
                "reason": "reviewer said: line two end",
            },
            {"task_id": "c-third", "status": "error", "attempts": []},
        ]
        run = self.write_run("r1", rows)
        self.write_log(run, "b-second", 1, "checks.txt", "SECOND-TASK-LOG")
        self.write_log(run, "c-third", 1, "stderr.log", "THIRD-TASK-LOG")
        text = self.build()
        self.assertIn("counts: total=3 passed=1 failed=1 skipped=0 error=1", text)
        parsed = [json.loads(line) for line in text.split("\n") if line.startswith('{"task"')]
        self.assertEqual([row["task"] for row in parsed], ["task-1", "task-2", "task-3"])
        self.assertEqual([row["status"] for row in parsed], ["passed", "failed", "error"])
        self.assertEqual(parsed[1]["attempts"][0]["failure"], "checks failed")
        self.assertIn("--- task-2 attempt-1 checks.txt (tail) ---\nSECOND-TASK-LOG", text)
        self.assertIn("--- task-3 attempt-1 stderr.log (tail) ---\nTHIRD-TASK-LOG", text)

    def test_failed_task_without_log_files_is_fine(self):
        self.write_run("r1", [{"task_id": "t", "status": "failed", "attempts": []}])
        text = self.build()
        self.assertIn("failed=1", text)

    def test_resumed_run_counts_the_latest_line_per_task(self):
        self.write_run(
            "r1",
            [
                {"task_id": "a", "status": "failed", "attempts": []},
                {"task_id": "a", "status": "passed", "attempts": []},
            ],
        )
        text = self.build()
        self.assertIn("counts: total=1 passed=1 failed=0 skipped=0 error=0", text)
        self.assertEqual(text.count('"task": "task-1"'), 2)

    def test_broken_result_lines_and_state_are_skipped(self):
        run = self.runs / "r1"
        run.mkdir(parents=True)
        (run / "state.json").write_text("{not json", encoding="utf-8")
        (run / "results.jsonl").write_text(
            '{"task_id": "a", "status": "passed"}\n{"task_id": "b", "sta\n[1, 2]\n', encoding="utf-8"
        )
        text = self.build()
        self.assertIn("state: unknown", text)
        self.assertIn("counts: total=1 passed=1 failed=0 skipped=0 error=0", text)

    def test_latest_run_is_the_default_and_run_id_selects_another(self):
        self.write_run("20261129-000000", [{"task_id": "a", "status": "failed", "attempts": []}])
        self.write_run("20261130-000000", [{"task_id": "a", "status": "passed", "attempts": []}])
        latest = self.build()
        self.assertIn("== run 20261130-000000 ==", latest)
        self.assertNotIn("20261129-000000", latest)
        older = self.build(run_id="20261129-000000")
        self.assertIn("== run 20261129-000000 ==", older)
        self.assertIn("failed=1", older)

    def test_unknown_run_id_raises_a_user_error(self):
        self.write_run("r1", [])
        with self.assertRaises(LlmManagerError) as caught:
            self.build(run_id="nope")
        self.assertIn("nope", str(caught.exception))

    def test_runs_folder_missing_or_empty_says_no_runs(self):
        missing = self.build()
        self.assertIn("no runs found", missing)
        self.assertIn("llmmanager: %s" % __version__, missing)
        self.runs.mkdir()
        self.assertIn("no runs found", self.build())

    def test_whole_bundle_is_redacted(self):
        run = self.mixed_run()
        self.write_log(run, LONG_ID, 2, "checks.txt", "open %s failed" % (self.home / "work" / "a.py"))
        text = self.build(tool_versions={"opencode": "2.0 (%s)" % self.home})
        self.assertNotIn(str(self.home), text)
        self.assertIn("opencode: 2.0 (~)", text)
        self.assertIn("open ~%swork%sa.py failed" % (os.sep, os.sep), text)


if __name__ == "__main__":
    unittest.main()
