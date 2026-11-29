"""quake_info.main() の結合テスト。urlopen は差し替え、SCRIPT_DIR は一時ディレクトリ、datetime.now は固定する。"""
import unittest
import urllib.error

from helpers import (
    API_URL,
    REAL_DETAIL_1119,
    REAL_SCALEPROMPT_1119,
    TOPIC_KEYS,
    MainTestCase,
    one_topic_lines,
    quake_report,
)

QUAKE_URL_30 = f"{API_URL}?limit=100&order=-1&min_scale=30"
REAL_BODY = "11月19日2時36分ごろ、熊本県天草・芦北地方で地震。最大震度3、M3.7、深さ10km。津波の心配なし。"


class MainConfigErrorTest(MainTestCase):
    def test_main_without_env_file_exits_1_with_empty_stdout(self):
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")

    def test_main_incomplete_or_invalid_settings_exit_1_with_empty_stdout(self):
        cases = [
            {"QUAKE_PREFS": "熊本県"},
            {"QUAKE_LOCAL_MIN_SCALE": "5弱"},
            {"QUAKE_TTL_HOURS": "12"},
            {"QUAKE_MIN_SCALE": "5"},
            {"QUAKE_MIN_SCALE": "8"},
        ]
        for values in cases:
            with self.subTest(values=values):
                self.write_env(values)
                code, out, _ = self.run_main()
                self.assertEqual(code, 1)
                self.assertEqual(out, "")

    def test_main_invalid_ttl_exits_1_with_empty_stdout(self):
        for ttl in ("0", "-1", "nan", "abc"):
            with self.subTest(ttl=ttl):
                self.write_env({"QUAKE_MIN_SCALE": "3", "QUAKE_TTL_HOURS": ttl})
                code, out, _ = self.run_main()
                self.assertEqual(code, 1)
                self.assertEqual(out, "")

    def test_main_invalid_timeout_exits_1_with_empty_stdout(self):
        for timeout in ("0", "-1", "nan", "abc"):
            with self.subTest(timeout=timeout):
                self.write_env({"QUAKE_MIN_SCALE": "3", "QUAKE_TIMEOUT": timeout})
                code, out, _ = self.run_main()
                self.assertEqual(code, 1)
                self.assertEqual(out, "")


class MainRequestTest(MainTestCase):
    def test_main_url_has_min_scale_from_env(self):
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        self.run_main()
        self.assertEqual(self.requested_url(), QUAKE_URL_30)

    def test_main_url_uses_smaller_of_min_and_local_scale(self):
        self.write_env({"QUAKE_MIN_SCALE": "5弱", "QUAKE_PREFS": "熊本県", "QUAKE_LOCAL_MIN_SCALE": "4"})
        self.run_main()
        self.assertEqual(self.requested_url(), f"{API_URL}?limit=100&order=-1&min_scale=40")


class MainOutputTest(MainTestCase):
    def test_main_prints_real_detail_scale_as_one_topic_line(self):
        self.set_api([REAL_DETAIL_1119])
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertNotIn("\\u", out)
        topics = one_topic_lines(out)
        self.assertEqual(len(topics), 1)
        self.assertEqual(set(topics[0]), TOPIC_KEYS)
        self.assertEqual(
            topics[0],
            {
                "kind": "disaster",
                "ref": "quake:2026-11-19T02:36:00",
                "body": REAL_BODY,
                "priority": 0,
                "expires_at": "2026-11-19T14:36:00+09:00",
            },
        )

    def test_main_prints_oldest_quake_first_regardless_of_api_order(self):
        newer = quake_report(eq_time="2026/11/19 08:00:00")
        older = quake_report(eq_time="2026/11/19 02:36:00")
        self.set_api([newer, older])
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        _, out, _ = self.run_main()
        refs = [topic["ref"] for topic in one_topic_lines(out)]
        self.assertEqual(refs, ["quake:2026-11-19T02:36:00", "quake:2026-11-19T08:00:00"])

    def test_main_duplicate_reports_of_one_quake_print_one_line_from_detail_scale(self):
        self.set_api([REAL_SCALEPROMPT_1119, REAL_DETAIL_1119])
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        _, out, _ = self.run_main()
        topics = one_topic_lines(out)
        self.assertEqual(len(topics), 1)
        self.assertEqual(topics[0]["body"], REAL_BODY)

    def test_main_local_hit_sets_priority_one_and_adds_local_sentence(self):
        self.set_api([quake_report(eq_time="2026/11/19 08:00:00")])
        self.write_env({"QUAKE_PREFS": "熊本県", "QUAKE_LOCAL_MIN_SCALE": "3"})
        _, out, _ = self.run_main()
        topic = one_topic_lines(out)[0]
        self.assertEqual(topic["priority"], 1)
        self.assertTrue(topic["body"].endswith("熊本県は震度3。"), topic["body"])

    def test_main_min_scale_boundary_prints_with_priority_three(self):
        self.set_api([quake_report(eq_time="2026/11/19 08:00:00", max_scale=45)])
        self.write_env({"QUAKE_MIN_SCALE": "5弱"})
        _, out, _ = self.run_main()
        topic = one_topic_lines(out)[0]
        self.assertEqual(topic["priority"], 3)
        self.assertIn("最大震度5弱", topic["body"])

    def test_main_no_matching_quake_prints_nothing_and_exits_0(self):
        self.set_api([quake_report(eq_time="2026/11/19 08:00:00", max_scale=30)])
        self.write_env({"QUAKE_MIN_SCALE": "5弱"})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_main_local_pref_below_local_min_is_not_printed(self):
        self.set_api([quake_report(eq_time="2026/11/19 08:00:00", max_scale=30, points=(("熊本県", 30),))])
        self.write_env({"QUAKE_PREFS": "熊本県", "QUAKE_LOCAL_MIN_SCALE": "5弱"})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(out, "")


class MainWindowTest(MainTestCase):
    """発生から SETTLE（10分）以上・ttl（既定 12 時間）未満の地震だけを出す。now は 2026/11/19 09:00 JST。"""

    def run_with_eq_time(self, eq_time):
        self.set_api([quake_report(eq_time=eq_time)])
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        return self.run_main()

    def test_main_quake_exactly_settle_old_is_printed(self):
        _, out, _ = self.run_with_eq_time("2026/11/19 08:50:00")
        self.assertEqual(len(one_topic_lines(out)), 1)

    def test_main_quake_younger_than_settle_is_not_printed(self):
        code, out, _ = self.run_with_eq_time("2026/11/19 08:50:01")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_main_quake_exactly_ttl_old_is_not_printed(self):
        code, out, _ = self.run_with_eq_time("2026/11/18 21:00:00")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_main_quake_one_second_inside_ttl_is_printed_with_expiry(self):
        _, out, _ = self.run_with_eq_time("2026/11/18 21:00:01")
        topic = one_topic_lines(out)[0]
        self.assertEqual(topic["ref"], "quake:2026-11-18T21:00:01")
        self.assertEqual(topic["expires_at"], "2026-11-19T09:00:01+09:00")


class MainFailureTest(MainTestCase):
    def assert_failure(self):
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertTrue(err.strip())

    def test_main_request_error_exits_1_with_empty_stdout(self):
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        for error in (
            urllib.error.URLError("timeout"),
            urllib.error.HTTPError(API_URL, 500, "Internal Server Error", {}, None),
        ):
            with self.subTest(error=type(error).__name__):
                self.set_error(error)
                self.assert_failure()
        self.set_error(None)

    def test_main_unreadable_response_exits_1_with_empty_stdout(self):
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        self.set_raw("not json")
        self.assert_failure()

    def test_main_non_list_response_exits_1_with_empty_stdout(self):
        self.write_env({"QUAKE_MIN_SCALE": "3"})
        self.set_raw('{"code": 0}')
        self.assert_failure()


if __name__ == "__main__":
    unittest.main()
