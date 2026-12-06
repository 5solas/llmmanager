from __future__ import annotations

import io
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

    def test_urls_of_other_schemes_lose_credentials_and_host(self):
        out = redact(
            "--db postgres://admin:hunter2@db.internal.corp/acme --cache redis://:pw@10.1.2.3:6379/0", self.site
        )
        self.assertEqual(out, "--db postgres://<host>/acme --cache redis://<host>/0")
        out = redact("clone git+ssh://git@code.corp:2222/team/repo.git, then sftp://kim@files.corp.", self.site)
        self.assertEqual(out, "clone git+ssh://<host>/team/repo.git, then sftp://<host>.")
        self.assertEqual(redact(out, self.site), out)

    def test_urls_of_mixed_schemes_in_a_list_without_spaces_all_lose_their_hosts(self):
        out = redact("try http://a.corp:1,postgres://u:p@b.corp;REDIS://c.corp:2,https://d.corp/x end", self.site)
        self.assertEqual(out, "try http://<host>,postgres://<host>;REDIS://<host>,https://<host>/x end")
        for joined in (
            "amqp://u:p@a.corp-redis://b.corp/0",
            "amqp://a.corp.ws://b.corp",
            "http://a.corp+ftp://u:p@b.corp",
        ):
            out = redact(joined, self.site)
            for secret in ("a.corp", "b.corp", "u:p"):
                self.assertNotIn(secret, out, msg=joined)

    def test_home_path_in_a_file_url_is_still_masked(self):
        with mock.patch.object(Path, "home", return_value=self.home):
            for prefix in ("file://", "file:///"):
                out = redact("open %s%s/work/a.py" % (prefix, self.home.as_posix()), self.site)
                self.assertNotIn(self.temp.name, out, msg=prefix)
                self.assertTrue(out.endswith("/work/a.py"), msg=out)

    def test_text_without_a_url_authority_is_not_changed(self):
        for text in ("open file:///srv/data/a.txt", "a :// b", "std::vector<int> x; // note", "ratio 3:/ 4"):
            self.assertEqual(redact(text, self.site), text)

    def test_long_text_without_urls_is_redacted_quickly(self):
        text = "x" * 200000 + " " + "a.b-c+" * 30000
        self.assertEqual(redact(text, self.site), text)

    def test_punctuation_after_a_url_without_a_path_is_kept(self):
        out = redact("failed (http://other.corp:8000), retrying", self.site)
        self.assertEqual(out, "failed (http://<host>), retrying")
        out = redact("see http://other.corp. Then [https://10.1.2.3:8443]; done", self.site)
        self.assertEqual(out, "see http://<host>. Then [https://<host>]; done")

    def test_bracketed_ipv6_host_is_replaced_whole(self):
        out = redact("GET http://[::1]:8000/v1 and (http://[fe80::1]).", self.site)
        self.assertEqual(out, "GET http://<host>/v1 and (http://<host>).")

    def test_urls_in_a_list_without_spaces_all_lose_their_hosts(self):
        for sep in (",", ";", "|"):
            out = redact("list http://a.corp:1%shttp://b.corp:2 end" % sep, self.site)
            self.assertNotIn("a.corp", out, msg=repr(sep))
            self.assertNotIn("b.corp", out, msg=repr(sep))
        out = redact("list http://a.corp:1,http://b.corp:2 end", self.site)
        self.assertEqual(out, "list http://<host>,http://<host> end")
        out = redact("--endpoints=http://a:2379;HTTPS://b.corp:2379/v3;http://u:p@c.corp,", self.site)
        self.assertEqual(out, "--endpoints=http://<host>;HTTPS://<host>/v3;http://<host>,")
        self.assertEqual(redact(out, self.site), out)

    def test_model_host_without_scheme_is_replaced(self):
        out = redact("connection refused: %s:8000 (LLM.Corp.Example)" % HOST, self.site)
        self.assertNotIn(HOST, out.lower())
        self.assertEqual(out, "connection refused: <host> (<host>)")

    def test_model_host_is_not_replaced_inside_a_longer_word(self):
        site = make_site(
            {"models": {"strong": {"base_url": "http://llm:8000/v1"}, "fast": {"base_url": "http://llm:8000/v1"}}}
        )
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

    def test_home_path_is_not_replaced_inside_a_longer_folder_name(self):
        with mock.patch.object(Path, "home", return_value=self.home):
            for tail in ("stead", "2", "_old", "-old", ".bak"):
                sibling = "%s%s%sfile.py" % (self.home, tail, os.sep)
                self.assertEqual(redact("open %s" % sibling, self.site), "open %s" % sibling)
                sibling = "%s%s/file.py" % (self.home.as_posix(), tail)
                self.assertEqual(redact("open %s" % sibling, self.site), "open %s" % sibling)

    def test_home_path_followed_by_punctuation_becomes_tilde(self):
        with mock.patch.object(Path, "home", return_value=self.home):
            out = redact("cd %s. Then (%s), '%s': %s" % ((self.home,) * 4), self.site)
        self.assertEqual(out, "cd ~. Then (~), '~': ~")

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
        out = redact(
            'curl -H "Authorization: Digest username=\\"kim\\", response=\\"deadbeef\\"" -o out.txt', self.site
        )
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

    def write_task_file(self, run, task_id, rel, text):
        path = run / "tasks" / task_id / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write_log(self, run, task_id, attempt, name, text):
        self.write_task_file(run, task_id, "attempt-%d/%s" % (attempt, name), text)

    def mixed_run(self, run_id="20261130-010203"):
        rows = [
            {
                "task_id": "001-setup",
                "status": "passed",
                "strategy": "single",
                "attempts": [
                    {
                        "number": 1,
                        "model_alias": "strong",
                        "mode": "fresh",
                        "engine_ok": True,
                        "checks_ok": True,
                        "review_ok": None,
                        "duration_s": 40.5,
                        "failure": "",
                    }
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
                    {
                        "number": 1,
                        "model_alias": "strong",
                        "mode": "fresh",
                        "engine_ok": True,
                        "checks_ok": False,
                        "review_ok": None,
                        "duration_s": 100.0,
                        "failure": "[FAIL] command: pytest\nsecond failure line",
                    },
                    {
                        "number": 2,
                        "model_alias": "fast",
                        "mode": "fix",
                        "engine_ok": False,
                        "checks_ok": False,
                        "review_ok": None,
                        "duration_s": 77.25,
                        "failure": "agent timed out in %s\ntraceback detail" % LONG_ID,
                    },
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
        for include_logs in (False, True):
            text = self.build(include_logs=include_logs)
            for alias in ("task-1", "task-2", "task-3"):
                self.assertIn('"task": "%s"' % alias, text)
            for hidden in ("001-setup", LONG_ID, "004-docs", "Titan", "waiting for", "private-extra-value", "abc1234"):
                self.assertNotIn(hidden, text)

    def result_rows(self, text):
        return [json.loads(line) for line in text.split("\n") if line.startswith('{"task"')]

    def failures(self, text):
        return [attempt["failure"] for row in self.result_rows(text) for attempt in row["attempts"]]

    def test_result_lines_keep_status_strategy_models_durations_and_failure_categories(self):
        self.mixed_run()
        text = self.build()
        rows = self.result_rows(text)
        self.assertEqual([row["task"] for row in rows], ["task-1", "task-2", "task-3"])
        failed = rows[1]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["strategy"], "refine")
        self.assertEqual(failed["duration_s"], 180.0)
        self.assertEqual([a["model_alias"] for a in failed["attempts"]], ["strong", "fast"])
        self.assertEqual([a["duration_s"] for a in failed["attempts"]], [100.0, 77.25])
        self.assertEqual(failed["attempts"][0]["failure"], "check failed: command")
        self.assertEqual(failed["attempts"][1]["failure"], "agent timed out")
        self.assertNotIn("pytest", text)
        self.assertNotIn("second failure line", text)
        self.assertNotIn("traceback detail", text)
        self.assertEqual(set(failed), {"task", "status", "strategy", "duration_s", "attempts"})

    def test_first_failure_lines_are_kept_only_with_the_logs(self):
        self.mixed_run()
        text = self.build(include_logs=True)
        self.assertEqual(self.failures(text), ["", "[FAIL] command: pytest", "agent timed out in task-2"])
        self.assertNotIn("second failure line", text)
        self.assertNotIn("traceback detail", text)

    def test_check_command_and_reviewer_finding_stay_out_of_the_default_bundle(self):
        command = (
            "check failed: command C:\\py\\python.exe -c \"import sys; print('margin for ACME is 41 percent'); "
            'sys.exit(1)" --token tok_live_ABCDEF --db postgres://admin:hunter2@db.internal.corp/acme'
        )
        finding = "review failed: plan.md does not list the 40 people to be laid off in the Busan office"
        rows = [
            {
                "task_id": "001-margin",
                "status": "failed",
                "strategy": "single",
                "reason": command,
                "attempts": [{"number": 1, "model_alias": "strong", "failure": command}],
            },
            {
                "task_id": "002-plan",
                "status": "failed",
                "strategy": "single",
                "reason": finding,
                "attempts": [{"number": 1, "model_alias": "fast", "failure": finding}],
            },
        ]
        self.write_run("r1", rows)
        text = self.build()
        self.assertEqual(self.failures(text), ["check failed: command", "review failed"])
        for leaked in (
            "ACME",
            "margin",
            "tok_live",
            "hunter2",
            "db.internal.corp",
            "postgres",
            "Busan",
            "40 people",
            "plan.md",
            "sys.exit",
        ):
            self.assertNotIn(leaked, text)
        note = text.split("==")[0]
        self.assertNotIn("첫 줄", note)
        self.assertIn("실패 종류", note)

        with_logs = self.build(include_logs=True)
        kept = self.failures(with_logs)
        self.assertIn("margin for ACME is 41 percent", kept[0])
        self.assertTrue(kept[0].endswith("--db postgres://<host>/acme"), msg=kept[0])
        self.assertEqual(kept[1], finding)
        for leaked in ("hunter2", "db.internal.corp"):
            self.assertNotIn(leaked, with_logs)
        self.assertIn("실패 사유의 첫 줄", with_logs.split("==")[0])

    def test_failure_text_of_every_strategy_is_reduced_to_a_category(self):
        cases = [
            # single
            ("agent timed out after 600s", "agent timed out"),
            (
                "agent exited with code 3; check failed: deliverable docs/SECRET-plan.md",
                "agent exited with code 3; check failed: deliverable",
            ),
            ("agent exited with code -9", "agent exited with code -9"),
            ("agent could not run: command not found: D:\\SECRET\\opencode", "agent could not run"),
            ("agent timed out after 600s; review failed: the SECRET part is missing", "agent timed out; review failed"),
            ("check failed: command sh -c 'SECRET; exit code 7; review failed: x'", "check failed: command"),
            # compete
            ("engine error: SECRET", "agent could not run"),
            ("agent error: SECRET", "agent could not run"),
            (
                "agent exit code 2\n[PASS] deliverable: SECRET.txt\n[FAIL] command: pytest SECRET.py\nexit code 1",
                "agent exited with code 2; check failed: command",
            ),
            ("[PASS] command: pytest SECRET.py\n[FAIL] deliverable: SECRET.txt\nmissing", "check failed: deliverable"),
            ("check error: SECRET", "check failed"),
            ("made no changes", "made no changes"),
            ("Reviewer findings: SECRET one; SECRET two", "review failed"),
            # panel
            ("command check failed: pytest SECRET.py", "check failed: command"),
            ("deliverable check failed: SECRET.md", "check failed: deliverable"),
            ("panel review failed: SECRET", "review failed"),
            ("The agent timed out.", "agent timed out"),
            ("The agent exited with code 1.", "agent exited with code 1"),
            ("The agent could not run: SECRET", "agent could not run"),
            # refine
            ("agent could not start: SECRET", "agent could not run"),
            ("checks failed: pytest SECRET.py; critic: SECRET reason", "check failed; review failed"),
            ("critic: SECRET reason", "review failed"),
            # vote
            ("timed out", "agent timed out"),
            ("exit code 1", "agent exited with code 1"),
            ("no ANSWER line", "no ANSWER line"),
            # anything else: an exception text, or wording this module does not know
            ("ValueError: SECRET detail", "other"),
            ("SECRET; check failed: command x", "other"),
            ("timed out waiting for SECRET", "other"),
            ("\n  \n", ""),
            ("", ""),
        ]
        attempts = [{"number": number, "failure": failure} for number, (failure, _) in enumerate(cases, 1)]
        self.write_run("r1", [{"task_id": "a", "status": "failed", "attempts": attempts}])
        text = self.build()
        self.assertEqual(self.failures(text), [category for _, category in cases])
        self.assertNotIn("SECRET", text)

    def test_failed_task_log_tails_come_from_the_last_attempt(self):
        self.mixed_run()
        text = self.build(include_logs=True)
        self.assertIn("LAST-CHECKS-LINE for task-2", text)
        self.assertIn("LAST-STDERR-LINE", text)
        self.assertIn("connect http://<host>/v1 refused", text)
        self.assertNotIn("FIRST-ATTEMPT-LOG", text)
        self.assertNotIn("PASSED-TASK-LOG", text)

    def test_failed_task_logs_are_left_out_unless_asked_for(self):
        self.mixed_run()
        text = self.build()
        for hidden in ("LAST-CHECKS-LINE", "LAST-STDERR-LINE", "(tail)"):
            self.assertNotIn(hidden, text)
        note = text.split("==")[0]
        self.assertIn("로그는 넣지 않았습니다", note)
        self.assertIn("--include-logs", note)

    def test_note_says_that_logs_are_included_when_asked_for(self):
        note = self.build(include_logs=True).split("==")[0]
        self.assertIn("공유하기 전에", note.splitlines()[0])
        self.assertIn("checks.txt", note)
        self.assertIn("stderr.log", note)
        self.assertIn("끝부분을 넣었습니다", note)
        self.assertNotIn("넣지 않았습니다", note)

    def test_logs_are_found_wherever_a_strategy_wrote_them(self):
        run = self.write_run("r1", [{"task_id": "t", "status": "failed", "attempts": []}])
        logs = {
            "attempt-2/checks.txt": "REFINE-CHECKS",
            "attempt-2/critique/retry/stderr.log": "CRITIC-STDERR",
            "attempt-2/lens-1/stderr.log": "LENS-STDERR",
            "cand-A/checks.txt": "CAND-A-CHECKS",
            "cand-B/stderr.log": "CAND-B-STDERR",
            "judge/stderr.log": "JUDGE-STDERR",
            "sample-2/stderr.log": "SAMPLE-STDERR",
        }
        for rel, mark in logs.items():
            self.write_task_file(run, "t", rel, mark)
        self.write_task_file(run, "t", "attempt-1/lens-1/stderr.log", "OLD-ATTEMPT-LOG")
        self.write_task_file(run, "t", "attempt-2/brief.md", "BRIEF-TEXT")
        text = self.build(include_logs=True)
        for rel, mark in logs.items():
            self.assertIn("--- task-1 %s (tail) ---\n%s\n" % (rel, mark), text)
        self.assertNotIn("OLD-ATTEMPT-LOG", text)
        self.assertNotIn("BRIEF-TEXT", text)
        self.assertEqual(
            [line for line in text.splitlines() if line.endswith("(tail) ---")],
            ["--- task-1 %s (tail) ---" % rel for rel in logs],
        )

    def test_checkouts_of_the_work_below_a_task_folder_are_not_searched(self):
        run = self.write_run("r1", [{"task_id": "t", "status": "failed", "attempts": []}])
        self.write_task_file(run, "t", "cand-A/stderr.log", "CAND-A-STDERR")
        for rel in (
            "cand-A/wt/checks.txt",
            "cand-A/wt/src/stderr.log",
            "cand-B/work/checks.txt",
            "cand-B/work/logs/stderr.log",
            "cand-C/tree/stderr.log",
            "cand-C/tree/src/checks.txt",
        ):
            self.write_task_file(run, "t", rel, "USER-FILE")
        self.write_task_file(run, "t", "cand-C/tree/.git", "gitdir: elsewhere")
        text = self.build(include_logs=True)
        self.assertIn("CAND-A-STDERR", text)
        self.assertNotIn("USER-FILE", text)

    def test_last_attempt_is_chosen_by_number_not_by_name_order(self):
        run = self.write_run("r1", [{"task_id": "t", "status": "error", "attempts": []}])
        self.write_log(run, "t", 9, "checks.txt", "NINTH")
        self.write_log(run, "t", 10, "checks.txt", "TENTH")
        text = self.build(include_logs=True)
        self.assertIn("TENTH", text)
        self.assertNotIn("NINTH", text)
        self.assertIn("error=1", text)

    def test_log_tail_is_limited_to_max_log_chars(self):
        run = self.write_run("r1", [{"task_id": "t", "status": "failed", "attempts": []}])
        self.write_log(run, "t", 1, "checks.txt", "HEAD-MARK " + "x" * 500 + " TAIL-MARK")
        text = self.build(max_log_chars=50, include_logs=True)
        self.assertIn("TAIL-MARK", text)
        self.assertNotIn("HEAD-MARK", text)
        self.assertNotIn("x" * 51, text)
        self.assertIn("truncated", text)

    def test_secret_cut_by_the_tail_limit_does_not_leak_in_part(self):
        run = self.write_run("r1", [{"task_id": "001-x", "status": "failed", "attempts": []}])
        self.write_log(run, "001-x", 1, "stderr.log", "padding " * 20 + KEY + " end")
        with mock.patch.dict(os.environ, {"CORP_LLM_API_KEY": KEY}):
            text = self.build(max_log_chars=len(" end") + 6, include_logs=True)
        self.assertNotIn(KEY[-6:], text)
        self.assertIn("<key> end", text)

    def test_key_that_contains_a_task_id_is_still_masked_in_logs(self):
        run = self.write_run("r1", [{"task_id": "value", "status": "failed", "attempts": []}])
        self.write_log(run, "value", 1, "checks.txt", "token %s rejected" % KEY)
        with mock.patch.dict(os.environ, {"CORP_LLM_API_KEY": KEY}):
            text = self.build(include_logs=True)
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
        text = self.build(include_logs=True)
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
        attempt = {
            "number": 1,
            "model_alias": "strong",
            "mode": "fresh",
            "engine_ok": True,
            "checks_ok": False,
            "review_ok": None,
            "duration_s": 1.0,
            "failure": checks,
        }
        run = self.write_run("r1", [{"task_id": "test", "status": "failed", "attempts": [attempt]}])
        self.write_log(run, "test", 1, "checks.txt", checks)
        self.write_log(run, "test", 1, "stderr.log", "open test.py, latest.txt and my-test-file: exit 1.5")
        text = self.build(include_logs=True)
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
        text = self.build(include_logs=True)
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
        text = self.build(include_logs=True)
        self.assertIn("fatal: 'llmmanager/r1-task-1-B' is already checked out", text)
        self.assertNotIn(LONG_ID, text)

    def test_result_line_with_unicode_line_separators_is_kept(self):
        rows = [
            {"task_id": "a-first", "status": "passed", "attempts": []},
            {
                "task_id": "b-second",
                "status": "failed",
                "attempts": [
                    {
                        "number": 1,
                        "model_alias": "fast",
                        "mode": "fresh",
                        "engine_ok": True,
                        "checks_ok": False,
                        "review_ok": None,
                        "duration_s": 2.0,
                        "failure": "checks failed\u0085more detail",
                    }
                ],
                "reason": "reviewer said: line two end",
            },
            {"task_id": "c-third", "status": "error", "attempts": []},
        ]
        run = self.write_run("r1", rows)
        self.write_log(run, "b-second", 1, "checks.txt", "SECOND-TASK-LOG")
        self.write_log(run, "c-third", 1, "stderr.log", "THIRD-TASK-LOG")
        text = self.build(include_logs=True)
        self.assertIn("counts: total=3 passed=1 failed=1 skipped=0 error=1", text)
        parsed = [json.loads(line) for line in text.split("\n") if line.startswith('{"task"')]
        self.assertEqual([row["task"] for row in parsed], ["task-1", "task-2", "task-3"])
        self.assertEqual([row["status"] for row in parsed], ["passed", "failed", "error"])
        self.assertEqual(parsed[1]["attempts"][0]["failure"], "checks failed")
        self.assertIn("--- task-2 attempt-1/checks.txt (tail) ---\nSECOND-TASK-LOG", text)
        self.assertIn("--- task-3 attempt-1/stderr.log (tail) ---\nTHIRD-TASK-LOG", text)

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

    def test_latest_run_counts_the_number_after_a_repeated_run_id(self):
        # Runs started in the same second get "-2", "-3" ...; "-10" is newer than "-9".
        base = "20261130-010203"
        for run_id in [base] + ["%s-%d" % (base, number) for number in range(2, 11)]:
            self.write_run(run_id, [{"task_id": "a", "status": "passed", "attempts": []}])
        self.assertIn("== run %s-10 ==" % base, self.build())
        self.write_run("20261130-010204", [{"task_id": "a", "status": "passed", "attempts": []}])
        self.assertIn("== run 20261130-010204 ==", self.build())

    def test_latest_run_is_the_one_runstate_calls_latest(self):
        from llmmanager import runstate

        for run_id in (
            "20261130-010203",
            "20261130-010203-2",
            "20261130-010203-9",
            "20261130-010203-10",
            "20261130-010203-11",
            "20261129-235959-12",
            "manual-run",
            "20261130-010203-x",
        ):
            self.write_run(run_id, [])
            latest = runstate.latest_run(self.runs)
            self.assertIsNotNone(latest, run_id)
            assert latest is not None
            self.assertIn("== run %s ==" % latest.run_id, self.build(), msg=run_id)

    def test_unknown_run_id_raises_a_user_error(self):
        self.write_run("r1", [])
        with self.assertRaises(LlmManagerError) as caught:
            self.build(run_id="nope")
        self.assertIn("nope", str(caught.exception))

    def test_run_id_that_is_not_a_plain_folder_name_is_rejected(self):
        run = self.write_run("r1", [{"task_id": "a", "status": "passed", "attempts": []}])
        (run / "tasks").mkdir()
        outside = self.temp / "outside"
        outside.mkdir()
        (outside / "results.jsonl").write_text('{"task_id": "x", "status": "failed"}\n', encoding="utf-8")
        for bad in (
            "",
            ".",
            "..",
            "../outside",
            "..\\outside",
            "r1/..",
            "r1/tasks",
            "r1\\tasks",
            str(outside),
            ".. ",
            "r1\0",
        ):
            with self.assertRaises(LlmManagerError, msg=repr(bad)) as caught:
                self.build(run_id=bad)
            self.assertNotIn("\n", str(caught.exception))

    def test_adhoc_folder_is_not_a_run(self):
        self.write_run("adhoc/20261130-999999", [{"task_id": "a", "status": "failed", "attempts": []}])
        self.assertIn("no runs found", self.build())
        self.write_run("20261130-000000", [{"task_id": "a", "status": "passed", "attempts": []}])
        text = self.build()
        self.assertIn("== run 20261130-000000 ==", text)
        self.assertNotIn("adhoc", text)
        with self.assertRaises(LlmManagerError):
            self.build(run_id="adhoc")

    def test_runs_folder_missing_or_empty_says_no_runs(self):
        missing = self.build()
        self.assertIn("no runs found", missing)
        self.assertIn("llmmanager: %s" % __version__, missing)
        self.runs.mkdir()
        self.assertIn("no runs found", self.build())

    def test_whole_bundle_is_redacted(self):
        run = self.mixed_run()
        self.write_log(run, LONG_ID, 2, "checks.txt", "open %s failed" % (self.home / "work" / "a.py"))
        text = self.build(tool_versions={"opencode": "2.0 (%s)" % self.home}, include_logs=True)
        self.assertNotIn(str(self.home), text)
        self.assertIn("opencode: 2.0 (~)", text)
        self.assertIn("open ~%swork%sa.py failed" % (os.sep, os.sep), text)


class ProxySectionTest(TempHomeCase):
    def setUp(self):
        super().setUp()
        self.site = make_site(
            {
                "models": {"strong": {"base_url": BASE_URL}, "fast": {"base_url": BASE_URL}},
                "translation": {"enabled": True},
            }
        )
        self.runs = self.temp / "runs"

    def write_records(self, *records):
        from llmmanager.commands.proxy import log_folder
        from llmmanager.translate.log import ProxyLog

        log = ProxyLog(log_folder(self.site), False, io.StringIO())
        for record in records:
            log.write(record)

    def collect(self, include_logs=False):
        from llmmanager.commands.feedback import _collect_proxy_summary

        return _collect_proxy_summary(self.site, include_logs=include_logs)

    def record(self, **fields):
        from llmmanager.translate.common import RequestRecord

        record = RequestRecord(
            ts="2026-12-07T10:00:00",
            rid="r1",
            model="nemotron-ko",
            kind="alias",
            stream=True,
            path="/v1/chat/completions",
        )
        for name, value in fields.items():
            setattr(record, name, value)
        return record

    def test_bundle_has_the_proxy_section_after_probe(self):
        self.write_records(self.record(korean_turn=True, input="translated", answer="korean"))
        text = build_feedback(self.site, runs_root=self.runs, probe_text="probe out", proxy_summary=self.collect())
        self.assertIn("== translation proxy ==", text)
        self.assertLess(text.index("== probe =="), text.index("== translation proxy =="))
        self.assertIn("nemotron-ko", text)
        self.assertIn("translation: enabled=True", text)

    def test_section_without_records_says_not_collected(self):
        text = build_feedback(self.site, runs_root=self.runs)
        self.assertIn("== translation proxy ==\n(not collected)", text)

    def test_error_lines_only_with_include_logs(self):
        self.write_records(self.record(error="upstream: boom in secret-task-words"))
        self.assertNotIn("secret-task-words", self.collect())
        with_logs = self.collect(include_logs=True)
        self.assertIn("secret-task-words", with_logs)

    def test_source_text_is_not_in_the_bundle_by_default(self):
        self.write_records(self.record(input_text="비밀 원문", input_chars=4))
        self.assertNotIn("비밀 원문", self.collect(include_logs=True))

    def test_proxy_address_is_redacted(self):
        text = build_feedback(
            self.site, runs_root=self.runs, proxy_summary="listening http://10.9.8.7:8790/v1 requests=1"
        )
        self.assertNotIn("10.9.8.7", text)
        self.assertIn("http://<host>:", text.replace("http://<host>/", "http://<host>:"))

    def test_missing_cache_says_so_and_is_not_created(self):
        from llmmanager.commands.proxy import cache_path

        self.write_records(self.record(korean_turn=True, input="translated"))
        self.assertIn("캐시 없음", self.collect())
        self.assertFalse(cache_path(self.site).exists())

    def test_cache_is_read_without_opening_it_for_writing(self):
        from llmmanager.commands.proxy import cache_path
        from llmmanager.translate.cache import TranslationCache

        path = cache_path(self.site)
        with TranslationCache(path) as cache:
            cache._put_sync("k", "ko-en", "원문", "text")
        with mock.patch.object(TranslationCache, "__init__", side_effect=AssertionError("opened for writing")):
            text = self.collect()
        self.assertIn("rows=1", text)

    def test_note_mentions_the_section(self):
        self.assertIn("번역 프록시 요약", build_feedback(self.site, runs_root=self.runs))


if __name__ == "__main__":
    unittest.main()
