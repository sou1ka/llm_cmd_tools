"""weekly_diary.py の main のテスト。

- 設定エラー系は subprocess で CLI として実行する（chat・ingest には到達しない）。
- 正常系・失敗系・要約の分岐は weekly_diary を import し、chat・ingest をモックして main() を直接呼ぶ。
"""

import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR))

import weekly_diary  # noqa: E402
from helpers import CONFIG_KEYS, CliTestCase, write_env_file  # noqa: E402

PERSONA_NAME = "なると"
PERSONA_PROMPT = "あなたはなるとです。\n語尾はぷるる。"
PERSONA_TOML = f'name = "{PERSONA_NAME}"\nsystem_prompt = """\n{PERSONA_PROMPT}\n"""\n'
DIARY_BODY = "本日の日記本文"
SUMMARY_REPLY = "要約メモ"
INGEST_URL = "http://rag.test/v1/ingest"
LLM_TIMEOUT = 321.0


def call_arg(call, index, name):
    """モックの call から引数を取り出す（位置引数でもキーワード引数でも可）。"""
    return call.kwargs[name] if name in call.kwargs else call.args[index]


class MainConfigErrorCliTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.persona = self.app_dir / "persona.toml"
        self.persona.write_text(PERSONA_TOML, encoding="utf-8")
        self.values = {
            "DIARY_LOG_DIR": str(self.work / "logs"),
            "DIARY_OUT_DIR": str(self.work / "diary"),
            "DIARY_PERSONA_FILE": str(self.persona),
            "LLM_BASE_URL": "http://llm.test/v1",
        }

    def assert_config_error(self, values):
        self.write_env(values)
        result = self.run_cli({})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")

    def test_missing_required_key_exits_1_with_empty_stdout(self):
        for key in self.values:
            with self.subTest(key=key):
                self.assert_config_error({k: v for k, v in self.values.items() if k != key})

    def test_empty_required_key_exits_1_with_empty_stdout(self):
        for key in self.values:
            with self.subTest(key=key):
                self.assert_config_error({**self.values, key: ""})

    def test_missing_persona_file_exits_1_with_empty_stdout(self):
        self.assert_config_error({**self.values, "DIARY_PERSONA_FILE": str(self.app_dir / "missing.toml")})

    def test_persona_without_system_prompt_exits_1_with_empty_stdout(self):
        self.persona.write_text('name = "なると"\n', encoding="utf-8")
        self.assert_config_error(self.values)

    def test_invalid_numeric_settings_exit_1_with_empty_stdout(self):
        cases = [
            {"DIARY_FIRST_DAYS": "0"},
            {"DIARY_MAX_CHARS": "abc"},
            {"LLM_TIMEOUT": "0"},
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                self.assert_config_error({**self.values, **extra})


class MainTest(unittest.TestCase):
    """weekly_diary.main() を in-process で呼ぶ。chat・ingest・SCRIPT_DIR はモックまたは一時ディレクトリに差し替える。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.script_dir = root / "app"
        self.script_dir.mkdir()
        self.log_dir = root / "logs"
        self.log_dir.mkdir()
        self.out_dir = root / "diary"  # 作られていない状態から始める
        self.persona = self.script_dir / "persona.toml"
        self.persona.write_text(PERSONA_TOML, encoding="utf-8")
        self.last_run = self.script_dir / "last_run.txt"
        self.now = datetime.now().astimezone()
        self.today = self.now.date()
        self.values = {
            "DIARY_LOG_DIR": str(self.log_dir),
            "DIARY_OUT_DIR": str(self.out_dir),
            "DIARY_PERSONA_FILE": str(self.persona),
            "LLM_BASE_URL": "http://llm.test/v1",
            "INGEST_URL": INGEST_URL,
            "LLM_TIMEOUT": "321",
        }
        self.write_env(self.values)

        self.start_patch(mock.patch.dict(os.environ))
        for key in CONFIG_KEYS:
            os.environ.pop(key, None)
        self.start_patch(mock.patch.object(weekly_diary, "SCRIPT_DIR", self.script_dir))
        self.start_patch(mock.patch("sys.stderr", io.StringIO()))
        self.chat = self.start_patch(mock.patch.object(weekly_diary, "chat", return_value=DIARY_BODY))
        self.ingest = self.start_patch(mock.patch.object(weekly_diary, "ingest"))

    def start_patch(self, patcher):
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def write_env(self, values):
        write_env_file(self.script_dir / ".env", values)

    def run_main(self):
        out = io.StringIO()
        code = 0
        with mock.patch("sys.stdout", out):
            try:
                weekly_diary.main()
            except SystemExit as e:
                code = e.code or 0
        return code, out.getvalue()

    def ago(self, days=0, hours=0):
        return int((self.now - timedelta(days=days, hours=hours)).timestamp())

    def md_path(self):
        return self.out_dir / f"{self.today:%Y%m%d}.md"

    def write_conversation(self, filename, messages):
        """messages: [(created_at, role, content), ...]"""
        data = {
            "id": Path(filename).stem,
            "title": None,
            "messages": [
                {"role": role, "content": content, "created_at": str(at)} for at, role, content in messages
            ],
        }
        (self.log_dir / filename).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def write_last_run(self, epoch):
        self.last_run.write_text(str(epoch), encoding="utf-8")

    def chat_calls(self):
        """(system, user) の一覧。"""
        return [(call_arg(c, 1, "system"), call_arg(c, 2, "user")) for c in self.chat.call_args_list]

    def expected_system(self):
        return weekly_diary.build_system(PERSONA_PROMPT)

    def test_normal_run_writes_diary_updates_last_run_and_ingests(self):
        self.write_conversation("20261114_185333_untitled.json", [
            (self.ago(hours=1), "user", "こんにちは"),
            (self.ago(hours=0.5), "assistant", "ぷるるーん"),
        ])
        before = int(self.now.timestamp())

        code, out = self.run_main()

        after = int(time.time())
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

        self.assertEqual(self.chat.call_count, 1)
        system, user = self.chat_calls()[0]
        self.assertEqual(system, self.expected_system())
        self.assertIn("こんにちは", user)
        self.assertEqual(call_arg(self.chat.call_args, 3, "timeout"), LLM_TIMEOUT)

        start_day = (self.now - timedelta(days=7)).date()
        self.assertTrue(self.md_path().is_file())
        self.assertEqual(
            self.md_path().read_text(encoding="utf-8"),
            f"# {PERSONA_NAME}の日記 {self.today:%Y-%m-%d}\n\n"
            f"期間: {start_day:%Y-%m-%d} 〜 {self.today:%Y-%m-%d}\n\n"
            f"{DIARY_BODY}\n",
        )

        last_run = int(self.last_run.read_text(encoding="utf-8"))
        self.assertGreaterEqual(last_run, before)
        self.assertLessEqual(last_run, after)

        self.assertEqual(self.ingest.call_count, 1)
        ingest_call = self.ingest.call_args
        self.assertEqual(call_arg(ingest_call, 0, "url"), INGEST_URL)
        self.assertEqual(Path(call_arg(ingest_call, 1, "path")), self.md_path())
        self.assertEqual(call_arg(ingest_call, 2, "timeout"), LLM_TIMEOUT)

    def test_out_dir_is_created_when_missing(self):
        self.assertFalse(self.out_dir.exists())
        code, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertTrue(self.out_dir.is_dir())
        self.assertTrue(self.md_path().is_file())

    def test_existing_md_for_today_skips_chat_ingest_and_keeps_files(self):
        self.out_dir.mkdir()
        self.md_path().write_text("既存の日記", encoding="utf-8")
        self.write_last_run(1700000000)

        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.chat.assert_not_called()
        self.ingest.assert_not_called()
        self.assertEqual(self.md_path().read_text(encoding="utf-8"), "既存の日記")
        self.assertEqual(self.last_run.read_text(encoding="utf-8"), "1700000000")

    def test_last_run_limits_the_period(self):
        self.write_last_run(self.ago(days=2))
        self.write_conversation("a.json", [
            (self.ago(days=3), "user", "古い発言マーカー"),
            (self.ago(days=1), "user", "新しい発言マーカー"),
        ])

        code, _ = self.run_main()

        self.assertEqual(code, 0)
        _, user = self.chat_calls()[0]
        self.assertNotIn("古い発言マーカー", user)
        self.assertIn("新しい発言マーカー", user)

    def test_without_last_run_first_days_limits_the_period(self):
        self.write_env({**self.values, "DIARY_FIRST_DAYS": "2"})
        self.write_conversation("a.json", [
            (self.ago(days=3), "user", "前すぎマーカー"),
            (self.ago(days=1), "user", "期間内マーカー"),
        ])

        code, _ = self.run_main()

        self.assertEqual(code, 0)
        _, user = self.chat_calls()[0]
        self.assertNotIn("前すぎマーカー", user)
        self.assertIn("期間内マーカー", user)

    def test_no_messages_still_calls_chat_writes_md_and_updates_last_run_without_ingest(self):
        self.write_last_run(self.ago(days=1))

        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(self.chat.call_count, 1)
        self.assertTrue(self.md_path().is_file())
        self.assertTrue(self.md_path().read_text(encoding="utf-8").endswith(f"{DIARY_BODY}\n"))
        self.assertGreater(int(self.last_run.read_text(encoding="utf-8")), self.ago(days=1))
        self.ingest.assert_not_called()

    def test_ingest_url_unset_does_not_ingest(self):
        values = {k: v for k, v in self.values.items() if k != "INGEST_URL"}
        self.write_env(values)
        self.write_conversation("a.json", [(self.ago(hours=1), "user", "こんにちは")])

        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.ingest.assert_not_called()
        self.assertTrue(self.md_path().is_file())

    def test_chat_failure_leaves_md_and_last_run_untouched_and_exits_1(self):
        for error in (OSError("boom"), ValueError("empty body")):
            with self.subTest(error=repr(error)):
                self.chat.side_effect = error
                self.write_last_run(1700000000)
                self.write_conversation("a.json", [(self.ago(hours=1), "user", "こんにちは")])

                code, out = self.run_main()

                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertFalse(self.md_path().exists())
                self.assertEqual(self.last_run.read_text(encoding="utf-8"), "1700000000")
                self.ingest.assert_not_called()

    def test_ingest_failure_keeps_md_updates_last_run_and_exits_1(self):
        self.ingest.side_effect = OSError("boom")
        self.write_last_run(1700000000)
        self.write_conversation("a.json", [(self.ago(hours=1), "user", "こんにちは")])

        code, out = self.run_main()

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertTrue(self.md_path().is_file())
        self.assertNotEqual(self.last_run.read_text(encoding="utf-8"), "1700000000")
        self.assertEqual(self.ingest.call_count, 1)

    def test_over_max_chars_summarizes_each_day_before_writing_diary(self):
        self.write_env({**self.values, "DIARY_MAX_CHARS": "30"})
        self.write_conversation("a.json", [(self.ago(days=2), "user", "日" * 40)])
        self.write_conversation("b.json", [(self.ago(days=1), "user", "月" * 40)])
        expected_system = self.expected_system()

        def reply(*args, **kwargs):
            system = call_arg_or_kw(args, kwargs, 1, "system")
            return DIARY_BODY if system == expected_system else SUMMARY_REPLY

        self.chat.side_effect = reply

        code, _ = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(self.chat.call_count, 3)
        last_system, last_user = self.chat_calls()[-1]
        self.assertEqual(last_system, expected_system)
        self.assertIn(SUMMARY_REPLY, last_user)
        self.assertNotIn("日" * 40, last_user)
        self.assertTrue(self.md_path().read_text(encoding="utf-8").endswith(f"{DIARY_BODY}\n"))


def call_arg_or_kw(args, kwargs, index, name):
    return kwargs[name] if name in kwargs else args[index]


if __name__ == "__main__":
    unittest.main()
