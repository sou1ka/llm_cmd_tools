"""weekly_diary.py の関数の単体テスト（chat・ingest は urllib.request.urlopen をモックする。ネットワークには接続しない）。"""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR))

import weekly_diary  # noqa: E402
from helpers import CONFIG_KEYS, write_env_file  # noqa: E402

JST = timezone(timedelta(hours=9))
UTC = timezone.utc
Message = weekly_diary.Message
BASE_URL = "http://llm.test/v1"
INGEST_URL = "http://rag.test/v1/ingest"


def ts(year, month, day, hour=0, minute=0, tz=JST):
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp())


class FakeResponse:
    """urlopen の戻り値のモック。with 文でも .read() 直接でも使える。"""

    def __init__(self, body=b""):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def chat_body(content):
    return json.dumps({"choices": [{"message": {"content": content}}]}, ensure_ascii=False).encode("utf-8")


def request_of(call):
    return call.args[0] if call.args else call.kwargs["url"]


def timeout_of(call):
    """urlopen に渡された timeout（キーワードでも位置引数でも可）。"""
    if "timeout" in call.kwargs:
        return call.kwargs["timeout"]
    return call.args[2]


class IsolatedEnvTestCase(unittest.TestCase):
    def isolate_env(self, values=None):
        """os.environ を一時的に差し替える。CONFIG_KEYS は全て外してから values を入れる。"""
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in CONFIG_KEYS:
            os.environ.pop(key, None)
        os.environ.update(values or {})


class LoadConfigTest(IsolatedEnvTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env_path = Path(tmp.name) / ".env"

    def write_raw(self, text):
        self.env_path.write_text(text, encoding="utf-8")

    def test_load_config_without_env_file_reads_only_environment(self):
        self.isolate_env({"DIARY_OUT_DIR": "/out", "LLM_TIMEOUT": "30"})
        self.assertEqual(
            weekly_diary.load_config(self.env_path),
            {"DIARY_OUT_DIR": "/out", "LLM_TIMEOUT": "30"},
        )

    def test_load_config_returns_empty_dict_when_nothing_is_set(self):
        self.isolate_env()
        self.assertEqual(weekly_diary.load_config(self.env_path), {})

    def test_load_config_reads_values_from_env_file(self):
        self.isolate_env()
        write_env_file(self.env_path, {"DIARY_LOG_DIR": "/logs", "LLM_BASE_URL": "http://llm.test/v1"})
        self.assertEqual(
            weekly_diary.load_config(self.env_path),
            {"DIARY_LOG_DIR": "/logs", "LLM_BASE_URL": "http://llm.test/v1"},
        )

    def test_load_config_skips_comment_and_blank_lines_and_lines_without_equal_sign(self):
        self.isolate_env()
        self.write_raw("# comment line\n\nDIARY_LOG_DIR=/logs\n   \n# DIARY_OUT_DIR=/x\nnot_a_setting\n")
        self.assertEqual(weekly_diary.load_config(self.env_path), {"DIARY_LOG_DIR": "/logs"})

    def test_load_config_strips_surrounding_whitespace_of_key_and_value(self):
        self.isolate_env()
        self.write_raw("  LLM_TIMEOUT  =   5  \n")
        self.assertEqual(weekly_diary.load_config(self.env_path), {"LLM_TIMEOUT": "5"})

    def test_load_config_keeps_equal_sign_inside_value(self):
        self.isolate_env()
        self.write_raw("INGEST_URL=http://rag.test/v1/ingest?a=b\n")
        self.assertEqual(weekly_diary.load_config(self.env_path), {"INGEST_URL": "http://rag.test/v1/ingest?a=b"})

    def test_load_config_environment_overrides_env_file(self):
        self.isolate_env({"DIARY_FIRST_DAYS": "14"})
        write_env_file(self.env_path, {"DIARY_FIRST_DAYS": "7"})
        self.assertEqual(weekly_diary.load_config(self.env_path), {"DIARY_FIRST_DAYS": "14"})

    def test_load_config_empty_environment_value_falls_back_to_env_file(self):
        self.isolate_env({"DIARY_FIRST_DAYS": ""})
        write_env_file(self.env_path, {"DIARY_FIRST_DAYS": "7"})
        self.assertEqual(weekly_diary.load_config(self.env_path), {"DIARY_FIRST_DAYS": "7"})

    def test_load_config_empty_environment_value_without_env_file_is_omitted(self):
        self.isolate_env({"LLM_BASE_URL": ""})
        self.assertEqual(weekly_diary.load_config(self.env_path), {})


class ParseSettingsTest(unittest.TestCase):
    BASE = {
        "DIARY_LOG_DIR": "/logs",
        "DIARY_OUT_DIR": "/out",
        "DIARY_PERSONA_FILE": "/persona.toml",
        "LLM_BASE_URL": "http://llm.test/v1",
    }

    def settings(self, **extra):
        return weekly_diary.parse_settings({**self.BASE, **extra})

    def test_defaults_are_used_when_optional_values_are_missing(self):
        s = self.settings()
        self.assertEqual(s.first_days, 7)
        self.assertEqual(s.max_chars, 20000)
        self.assertEqual(s.timeout, 1800.0)
        self.assertEqual(s.ingest_url, "")

    def test_values_are_taken_from_config(self):
        s = self.settings(
            INGEST_URL="http://rag.test/v1/ingest",
            DIARY_FIRST_DAYS="3",
            DIARY_MAX_CHARS="500",
            LLM_TIMEOUT="60",
        )
        self.assertEqual(str(s.log_dir), "/logs")
        self.assertEqual(str(s.out_dir), "/out")
        self.assertEqual(str(s.persona_file), "/persona.toml")
        self.assertEqual(s.base_url, "http://llm.test/v1")
        self.assertEqual(s.ingest_url, "http://rag.test/v1/ingest")
        self.assertEqual(s.first_days, 3)
        self.assertEqual(s.max_chars, 500)
        self.assertEqual(s.timeout, 60.0)

    def test_missing_required_key_raises_value_error(self):
        for key in self.BASE:
            with self.subTest(key=key):
                config = {k: v for k, v in self.BASE.items() if k != key}
                with self.assertRaises(ValueError):
                    weekly_diary.parse_settings(config)

    def test_empty_required_key_raises_value_error(self):
        for key in self.BASE:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    weekly_diary.parse_settings({**self.BASE, key: ""})

    def test_ingest_url_missing_is_empty_string(self):
        self.assertEqual(self.settings().ingest_url, "")

    def test_trailing_slash_is_removed_from_base_url_and_ingest_url(self):
        s = self.settings(LLM_BASE_URL="http://llm.test/v1/", INGEST_URL="http://rag.test/v1/ingest/")
        self.assertEqual(s.base_url, "http://llm.test/v1")
        self.assertEqual(s.ingest_url, "http://rag.test/v1/ingest")

    def test_first_days_must_be_positive_integer(self):
        for value in ("0", "-1", "abc", "1.5"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.settings(DIARY_FIRST_DAYS=value)
        self.assertEqual(self.settings(DIARY_FIRST_DAYS="1").first_days, 1)

    def test_max_chars_must_be_positive_integer(self):
        for value in ("0", "-1", "abc", "1.5"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.settings(DIARY_MAX_CHARS=value)
        self.assertEqual(self.settings(DIARY_MAX_CHARS="1").max_chars, 1)

    def test_timeout_must_be_positive_number(self):
        for value in ("0", "-1", "abc"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.settings(LLM_TIMEOUT=value)

    def test_timeout_accepts_decimal(self):
        self.assertEqual(self.settings(LLM_TIMEOUT="2.5").timeout, 2.5)


class LoadPersonaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "persona.toml"

    def write_toml(self, text):
        self.path.write_text(text, encoding="utf-8")

    def test_load_persona_returns_name_and_system_prompt(self):
        self.write_toml('name = "なると"\nsystem_prompt = """\nあなたはなるとです。\n語尾はぷるる。\n"""\n')
        self.assertEqual(
            weekly_diary.load_persona(self.path),
            ("なると", "あなたはなるとです。\n語尾はぷるる。"),
        )

    def test_load_persona_strips_surrounding_whitespace(self):
        self.write_toml('name = "  なると  "\nsystem_prompt = "  前後の空白  "\n')
        self.assertEqual(weekly_diary.load_persona(self.path), ("なると", "前後の空白"))

    def test_missing_name_raises_value_error(self):
        self.write_toml('system_prompt = "あなたはなるとです。"\n')
        with self.assertRaises(ValueError):
            weekly_diary.load_persona(self.path)

    def test_missing_system_prompt_raises_value_error(self):
        self.write_toml('name = "なると"\n')
        with self.assertRaises(ValueError):
            weekly_diary.load_persona(self.path)

    def test_empty_or_blank_values_raise_value_error(self):
        cases = [
            'name = ""\nsystem_prompt = "x"\n',
            'name = "なると"\nsystem_prompt = ""\n',
            'name = "   "\nsystem_prompt = "x"\n',
            'name = "なると"\nsystem_prompt = "  \\n  "\n',
        ]
        for text in cases:
            with self.subTest(text=text):
                self.write_toml(text)
                with self.assertRaises(ValueError):
                    weekly_diary.load_persona(self.path)

    def test_non_string_values_raise_value_error(self):
        cases = [
            'name = 123\nsystem_prompt = "x"\n',
            'name = "なると"\nsystem_prompt = 1\n',
        ]
        for text in cases:
            with self.subTest(text=text):
                self.write_toml(text)
                with self.assertRaises(ValueError):
                    weekly_diary.load_persona(self.path)

    def test_missing_file_raises_some_exception(self):
        with self.assertRaises(Exception):
            weekly_diary.load_persona(self.path.with_name("missing.toml"))


class LastRunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "last_run.txt"

    def test_read_last_run_returns_none_when_file_is_missing(self):
        self.assertIsNone(weekly_diary.read_last_run(self.path))

    def test_read_last_run_returns_none_for_empty_file(self):
        self.path.write_text("", encoding="utf-8")
        self.assertIsNone(weekly_diary.read_last_run(self.path))

    def test_read_last_run_returns_none_for_non_integer(self):
        self.path.write_text("abc", encoding="utf-8")
        self.assertIsNone(weekly_diary.read_last_run(self.path))

    def test_read_last_run_ignores_surrounding_whitespace_and_newlines(self):
        self.path.write_text("  1794650000\n", encoding="utf-8")
        self.assertEqual(weekly_diary.read_last_run(self.path), 1794650000)

    def test_write_then_read_round_trip(self):
        weekly_diary.write_last_run(self.path, 1794650123)
        self.assertEqual(weekly_diary.read_last_run(self.path), 1794650123)

    def test_write_overwrites_previous_value(self):
        weekly_diary.write_last_run(self.path, 1000)
        weekly_diary.write_last_run(self.path, 2000)
        self.assertEqual(weekly_diary.read_last_run(self.path), 2000)


class LoadMessagesTest(unittest.TestCase):
    START = 1000
    END = 2000

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log_dir = Path(tmp.name)

    def write_json(self, filename, data):
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        path = self.log_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    @staticmethod
    def conversation(*messages):
        return {"id": "x", "messages": list(messages)}

    @staticmethod
    def msg(role, content, created_at):
        return {"role": role, "content": content, "created_at": created_at}

    def load(self):
        messages = weekly_diary.load_messages(self.log_dir, self.START, self.END)
        return [(m.at, m.role, m.content) for m in messages]

    def test_empty_directory_returns_empty_list(self):
        self.assertEqual(self.load(), [])

    def test_start_is_exclusive_and_end_is_inclusive(self):
        self.write_json("a.json", self.conversation(
            self.msg("user", "start", "1000"),
            self.msg("user", "after_start", "1001"),
            self.msg("assistant", "end", "2000"),
            self.msg("user", "after_end", "2001"),
        ))
        self.assertEqual(self.load(), [(1001, "user", "after_start"), (2000, "assistant", "end")])

    def test_accepts_created_at_as_string_or_int(self):
        self.write_json("a.json", self.conversation(
            self.msg("user", "str", "1500"),
            self.msg("assistant", "int", 1600),
        ))
        self.assertEqual(self.load(), [(1500, "user", "str"), (1600, "assistant", "int")])

    def test_skips_tool_and_other_roles(self):
        self.write_json("a.json", self.conversation(
            self.msg("tool", "ツール結果", "1500"),
            self.msg("system", "システム", "1500"),
            self.msg("user", "残る", "1500"),
        ))
        self.assertEqual(self.load(), [(1500, "user", "残る")])

    def test_skips_empty_content(self):
        self.write_json("a.json", self.conversation(
            self.msg("user", "", "1500"),
            self.msg("user", "   ", "1500"),
            self.msg("user", None, "1500"),
            self.msg("assistant", "", "1500") | {"tool_calls": [{"id": "call_1"}]},
            self.msg("assistant", "残る返事", "1500"),
        ))
        self.assertEqual(self.load(), [(1500, "assistant", "残る返事")])

    def test_skips_messages_whose_created_at_is_unreadable(self):
        no_created_at = {"role": "user", "content": "時刻なし"}
        self.write_json("a.json", self.conversation(
            self.msg("user", "abc時刻", "abc"),
            self.msg("user", "空時刻", ""),
            self.msg("user", "null時刻", None),
            no_created_at,
            self.msg("user", "残る", "1500"),
        ))
        self.assertEqual(self.load(), [(1500, "user", "残る")])

    def test_window_is_judged_per_message_not_per_file(self):
        self.write_json("a.json", self.conversation(
            self.msg("user", "before", "500"),
            self.msg("user", "inside", "1500"),
            self.msg("user", "after", "2500"),
        ))
        self.assertEqual(self.load(), [(1500, "user", "inside")])

    def test_messages_from_several_files_are_sorted_by_time(self):
        self.write_json("a.json", self.conversation(
            self.msg("user", "a-1500", "1500"),
            self.msg("user", "a-1200", "1200"),
        ))
        self.write_json("b.json", self.conversation(self.msg("assistant", "b-1300", "1300")))
        self.assertEqual(
            self.load(),
            [(1200, "user", "a-1200"), (1300, "assistant", "b-1300"), (1500, "user", "a-1500")],
        )

    def test_same_time_is_ordered_by_file_name_then_appearance(self):
        self.write_json("b.json", self.conversation(self.msg("user", "b-1", "1500")))
        self.write_json("a.json", self.conversation(
            self.msg("user", "a-1", "1500"),
            self.msg("assistant", "a-2", "1500"),
        ))
        self.assertEqual(
            self.load(),
            [(1500, "user", "a-1"), (1500, "assistant", "a-2"), (1500, "user", "b-1")],
        )

    def test_skips_broken_or_malformed_files_and_reads_the_rest(self):
        self.write_json("a_ok.json", self.conversation(self.msg("user", "ok", "1500")))
        self.write_json("b_broken.json", '{"messages": [')
        self.write_json("c_no_messages.json", {"id": "x"})
        self.write_json("d_messages_not_list.json", {"messages": "oops"})
        self.write_json("e_top_level_list.json", [1, 2, 3])
        self.assertEqual(self.load(), [(1500, "user", "ok")])

    def test_reads_only_json_files_in_the_top_directory(self):
        self.write_json("a.json", self.conversation(self.msg("user", "json", "1500")))
        self.write_json("b.txt", self.conversation(self.msg("user", "txt", "1500")))
        self.write_json("sub/c.json", self.conversation(self.msg("user", "sub", "1500")))
        self.assertEqual(self.load(), [(1500, "user", "json")])


class FormatLogTest(unittest.TestCase):
    NAME = "なると"

    def format(self, messages, tz=JST):
        return weekly_diary.format_log(messages, self.NAME, tz)

    def test_format_log_line_for_user_and_assistant(self):
        messages = [
            Message(ts(2026, 11, 14, 18, 53), "user", "こんにちは。"),
            Message(ts(2026, 11, 14, 18, 54), "assistant", "ぷるるーん！"),
        ]
        self.assertEqual(
            self.format(messages),
            f"[11/14 18:53] {weekly_diary.USER_LABEL}: こんにちは。\n[11/14 18:54] {self.NAME}: ぷるるーん！",
        )

    def test_time_is_converted_to_given_timezone(self):
        messages = [Message(ts(2026, 11, 14, 18, 53), "user", "時刻変換")]
        self.assertEqual(self.format(messages, tz=UTC), f"[11/14 09:53] {weekly_diary.USER_LABEL}: 時刻変換")

    def test_month_and_day_are_not_zero_padded_but_time_is(self):
        messages = [Message(ts(2026, 3, 5, 9, 7), "user", "ゼロ埋め")]
        self.assertEqual(self.format(messages), f"[3/5 09:07] {weekly_diary.USER_LABEL}: ゼロ埋め")

    def test_newline_in_content_becomes_space_and_message_stays_on_one_line(self):
        messages = [Message(ts(2026, 11, 14, 18, 53), "user", "一行目\n二行目")]
        self.assertEqual(self.format(messages), f"[11/14 18:53] {weekly_diary.USER_LABEL}: 一行目 二行目")

    def test_crlf_in_content_becomes_space_and_message_stays_on_one_line(self):
        messages = [Message(ts(2026, 11, 14, 18, 53), "assistant", "一行目\r\n二行目")]
        out = self.format(messages)
        self.assertNotIn("\r", out)
        self.assertNotIn("\n", out)
        self.assertRegex(out, r"一行目\s+二行目$")

    def test_one_message_per_line_joined_by_newline(self):
        messages = [
            Message(ts(2026, 11, 14, 18, 53), "user", "a\nb"),
            Message(ts(2026, 11, 14, 18, 54), "assistant", "c"),
        ]
        self.assertEqual(len(self.format(messages).split("\n")), 2)

    def test_empty_list_returns_empty_string(self):
        self.assertEqual(self.format([]), "")


class SplitByDayTest(unittest.TestCase):
    @staticmethod
    def contents(days):
        return [(d, [m.content for m in ms]) for d, ms in days]

    def test_splits_by_date_in_given_timezone(self):
        messages = [
            Message(ts(2026, 11, 14, 23, 30), "user", "a"),
            Message(ts(2026, 11, 15, 0, 30), "user", "b"),
            Message(ts(2026, 11, 15, 9, 0), "assistant", "c"),
        ]
        self.assertEqual(
            self.contents(weekly_diary.split_by_day(messages, JST)),
            [(date(2026, 11, 14), ["a"]), (date(2026, 11, 15), ["b", "c"])],
        )

    def test_same_utc_day_can_be_different_days_in_jst(self):
        # 2026-11-14 23:30 JST = 11-14 14:30 UTC、2026-11-15 00:30 JST = 11-14 15:30 UTC
        messages = [
            Message(ts(2026, 11, 14, 23, 30), "user", "a"),
            Message(ts(2026, 11, 15, 0, 30), "user", "b"),
        ]
        self.assertEqual(
            self.contents(weekly_diary.split_by_day(messages, UTC)),
            [(date(2026, 11, 14), ["a", "b"])],
        )
        self.assertEqual(
            self.contents(weekly_diary.split_by_day(messages, JST)),
            [(date(2026, 11, 14), ["a"]), (date(2026, 11, 15), ["b"])],
        )

    def test_days_are_in_date_order(self):
        messages = [
            Message(ts(2026, 11, 15, 10, 0), "user", "later"),
            Message(ts(2026, 11, 14, 10, 0), "user", "earlier"),
        ]
        self.assertEqual(
            [d for d, _ in weekly_diary.split_by_day(messages, JST)],
            [date(2026, 11, 14), date(2026, 11, 15)],
        )

    def test_order_within_a_day_is_kept(self):
        messages = [
            Message(ts(2026, 11, 14, 10, 0), "user", "first"),
            Message(ts(2026, 11, 14, 9, 0), "user", "second"),
        ]
        self.assertEqual(
            self.contents(weekly_diary.split_by_day(messages, JST)),
            [(date(2026, 11, 14), ["first", "second"])],
        )

    def test_empty_list_returns_empty_list(self):
        self.assertEqual(weekly_diary.split_by_day([], JST), [])


class MakeMaterialTest(unittest.TestCase):
    NAME = "なると"
    M14 = Message(ts(2026, 11, 14, 10, 0), "user", "短い")
    M15 = Message(ts(2026, 11, 15, 10, 0), "user", "長い" * 20)

    def test_under_limit_returns_format_log_and_does_not_summarize(self):
        messages = [self.M14, self.M15]
        expected = weekly_diary.format_log(messages, self.NAME, JST)
        summarize = mock.Mock()
        result = weekly_diary.make_material(messages, self.NAME, JST, len(expected) + 1, summarize)
        self.assertEqual(result, expected)
        summarize.assert_not_called()

    def test_exactly_max_chars_is_not_summarized(self):
        messages = [self.M14]
        expected = weekly_diary.format_log(messages, self.NAME, JST)
        summarize = mock.Mock()
        result = weekly_diary.make_material(messages, self.NAME, JST, len(expected), summarize)
        self.assertEqual(result, expected)
        summarize.assert_not_called()

    def test_over_limit_summarizes_each_day_in_date_order_and_joins_sections(self):
        messages = [self.M15, self.M14]  # 入力は日付順ではない
        day14_log = f"[11/14 10:00] {weekly_diary.USER_LABEL}: 短い"
        day15_log = weekly_diary.format_log([self.M15], self.NAME, JST)
        max_chars = len(day14_log) + 5  # 14日は上限以下、全体は上限を超える
        summarize = mock.Mock(side_effect=["要約14", "要約15"])

        result = weekly_diary.make_material(messages, self.NAME, JST, max_chars, summarize)

        self.assertEqual(summarize.call_count, 2)
        self.assertEqual(summarize.call_args_list[0].args[0], day14_log)
        self.assertEqual(summarize.call_args_list[1].args[0], day15_log[:max_chars])
        self.assertEqual(result, "■ 11月14日\n要約14\n\n■ 11月15日\n要約15")

    def test_summary_argument_is_truncated_to_max_chars(self):
        messages = [self.M15]
        full_log = weekly_diary.format_log(messages, self.NAME, JST)
        summarize = mock.Mock(return_value="要約")
        max_chars = 10
        self.assertGreater(len(full_log), max_chars)

        result = weekly_diary.make_material(messages, self.NAME, JST, max_chars, summarize)

        summarize.assert_called_once()
        arg = summarize.call_args.args[0]
        self.assertLessEqual(len(arg), max_chars)
        self.assertEqual(arg, full_log[:max_chars])
        self.assertEqual(result, "■ 11月15日\n要約")

    def test_empty_messages_return_empty_string_without_summarize(self):
        summarize = mock.Mock()
        self.assertEqual(weekly_diary.make_material([], self.NAME, JST, 100, summarize), "")
        summarize.assert_not_called()


class BuildSystemTest(unittest.TestCase):
    def test_system_prompt_comes_first_then_blank_line_then_diary_instruction(self):
        system_prompt = "あなたはなるとです。\n語尾はぷるる。"
        self.assertEqual(
            weekly_diary.build_system(system_prompt),
            system_prompt + "\n\n" + weekly_diary.DIARY_INSTRUCTION,
        )


class BuildUserTest(unittest.TestCase):
    def test_period_text_uses_dates_in_given_timezone(self):
        user = weekly_diary.build_user(ts(2026, 11, 9, 12, 0), ts(2026, 11, 16, 10, 0), "会話", JST)
        self.assertIn("2026年11月9日〜2026年11月16日", user)

    def test_period_dates_follow_given_timezone(self):
        # start = 11-09 12:00 JST = 11-09 03:00 UTC、end = 11-16 00:30 JST = 11-15 15:30 UTC
        user = weekly_diary.build_user(ts(2026, 11, 9, 12, 0), ts(2026, 11, 16, 0, 30), "会話", UTC)
        self.assertIn("2026年11月9日〜2026年11月15日", user)

    def test_material_is_included(self):
        material = f"[11/14 18:53] {weekly_diary.USER_LABEL}: こんにちは。"
        user = weekly_diary.build_user(ts(2026, 11, 9), ts(2026, 11, 16), material, JST)
        self.assertIn(material, user)

    def test_empty_material_says_there_was_no_conversation(self):
        user = weekly_diary.build_user(ts(2026, 11, 9), ts(2026, 11, 16), "", JST)
        self.assertIn("会話", user)
        self.assertTrue("なかった" in user or "無かった" in user)


class ChatTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("urllib.request.urlopen", return_value=FakeResponse(chat_body("本文")))
        self.urlopen = patcher.start()
        self.addCleanup(patcher.stop)

    def test_chat_posts_to_chat_completions_url_as_json(self):
        weekly_diary.chat(BASE_URL, "SYS", "USR", 12.5)
        self.assertEqual(self.urlopen.call_count, 1)
        req = request_of(self.urlopen.call_args)
        self.assertEqual(req.full_url, f"{BASE_URL}/chat/completions")
        self.assertEqual(req.get_method(), "POST")
        self.assertIn("application/json", req.get_header("Content-type"))

    def test_chat_body_has_system_and_user_messages_without_stream(self):
        weekly_diary.chat(BASE_URL, "SYS", "USR", 12.5)
        body = json.loads(request_of(self.urlopen.call_args).data.decode("utf-8"))
        self.assertEqual(
            body["messages"],
            [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USR"}],
        )
        self.assertFalse(body.get("stream", False))

    def test_chat_passes_timeout(self):
        weekly_diary.chat(BASE_URL, "SYS", "USR", 12.5)
        self.assertEqual(timeout_of(self.urlopen.call_args), 12.5)

    def test_chat_returns_content_with_surrounding_whitespace_stripped(self):
        self.urlopen.return_value = FakeResponse(chat_body("  こんにちは  \n"))
        self.assertEqual(weekly_diary.chat(BASE_URL, "SYS", "USR", 12.5), "こんにちは")

    def test_chat_propagates_connection_and_http_errors_as_os_error(self):
        errors = [
            urllib.error.URLError("refused"),
            urllib.error.HTTPError(f"{BASE_URL}/chat/completions", 500, "Internal", {}, io.BytesIO(b"")),
            TimeoutError("timed out"),
        ]
        for error in errors:
            with self.subTest(error=repr(error)):
                self.urlopen.side_effect = error
                with self.assertRaises(OSError):
                    weekly_diary.chat(BASE_URL, "SYS", "USR", 12.5)
                self.urlopen.side_effect = None

    def test_chat_raises_value_error_for_bad_response(self):
        bad_responses = [
            b"not json",
            b"{}",
            json.dumps({"choices": []}).encode("utf-8"),
            json.dumps({"choices": [{"message": {}}]}).encode("utf-8"),
            chat_body(""),
            chat_body("   "),
            chat_body(None),
        ]
        for body in bad_responses:
            with self.subTest(body=body):
                self.urlopen.return_value = FakeResponse(body)
                with self.assertRaises(ValueError):
                    weekly_diary.chat(BASE_URL, "SYS", "USR", 12.5)


class DiaryMarkdownTest(unittest.TestCase):
    def test_diary_markdown_exact_text(self):
        self.assertEqual(
            weekly_diary.diary_markdown("なると", ts(2026, 11, 9), ts(2026, 11, 16), "本文", JST),
            "# なるとの日記 2026-11-16\n\n期間: 2026-11-09 〜 2026-11-16\n\n本文\n",
        )

    def test_diary_markdown_uses_dates_in_given_timezone(self):
        # end = 11-16 01:00 JST = 11-15 16:00 UTC、start = 11-09 12:00 JST = 11-09 03:00 UTC
        self.assertEqual(
            weekly_diary.diary_markdown("なると", ts(2026, 11, 9, 12, 0), ts(2026, 11, 16, 1, 0), "本文", UTC),
            "# なるとの日記 2026-11-15\n\n期間: 2026-11-09 〜 2026-11-15\n\n本文\n",
        )


class IngestTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("urllib.request.urlopen", return_value=FakeResponse(b"{}"))
        self.urlopen = patcher.start()
        self.addCleanup(patcher.stop)

    def test_ingest_posts_path_as_json_to_url(self):
        path = Path("diary") / "20261116.md"
        weekly_diary.ingest(INGEST_URL, path, 30.0)
        self.assertEqual(self.urlopen.call_count, 1)
        req = request_of(self.urlopen.call_args)
        self.assertEqual(req.full_url, INGEST_URL)
        self.assertEqual(req.get_method(), "POST")
        self.assertIn("application/json", req.get_header("Content-type"))
        self.assertEqual(json.loads(req.data.decode("utf-8")), {"path": str(path)})
        self.assertEqual(timeout_of(self.urlopen.call_args), 30.0)

    def test_ingest_accepts_string_path(self):
        weekly_diary.ingest(INGEST_URL, "diary/20261116.md", 5.0)
        req = request_of(self.urlopen.call_args)
        self.assertEqual(json.loads(req.data.decode("utf-8")), {"path": "diary/20261116.md"})

    def test_ingest_propagates_os_error(self):
        self.urlopen.side_effect = OSError("boom")
        with self.assertRaises(OSError):
            weekly_diary.ingest(INGEST_URL, Path("diary") / "x.md", 5.0)


if __name__ == "__main__":
    unittest.main()
