"""quake_info.py の関数ごとの単体テスト。ネットワークには出ない（urlopen は mock する）。"""
import json
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from unittest import mock

from helpers import (
    API_URL,
    JST,
    REAL_DETAIL_1119,
    REAL_SCALEPROMPT_1119,
    TOPIC_KEYS,
    FakeResponse,
    quake_report,
    settings,
    without,
)

import quake_info

PREFIX = "11月26日7時31分ごろ、熊本県天草・芦北地方で地震。"
FULL_BODY = PREFIX + "最大震度3、M4.0、深さごく浅い。津波の心配なし。熊本県は震度3。"


class ParseScaleTest(unittest.TestCase):
    def test_parse_scale_maps_each_setting_text(self):
        expected = {"1": 10, "2": 20, "3": 30, "4": 40, "5弱": 45, "5強": 50, "6弱": 55, "6強": 60, "7": 70}
        for text, value in expected.items():
            with self.subTest(text=text):
                self.assertEqual(quake_info.parse_scale(text), value)

    def test_parse_scale_strips_surrounding_spaces(self):
        self.assertEqual(quake_info.parse_scale(" 5強 "), 50)

    def test_parse_scale_invalid_text_raises_value_error(self):
        for text in ("5", "8", "0", "5弱以上"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    quake_info.parse_scale(text)


class ParseSettingsTest(unittest.TestCase):
    def test_parse_settings_min_scale_only_uses_defaults(self):
        self.assertEqual(
            quake_info.parse_settings({"QUAKE_MIN_SCALE": "3"}),
            settings(min_scale=30, ttl=timedelta(hours=12), timeout=30.0),
        )

    def test_parse_settings_reads_local_pair_and_ttl_timeout(self):
        config = {
            "QUAKE_PREFS": "熊本県, 宮崎県,,熊本県 ",
            "QUAKE_LOCAL_MIN_SCALE": "5弱",
            "QUAKE_TTL_HOURS": "6",
            "QUAKE_TIMEOUT": "12.5",
        }
        self.assertEqual(
            quake_info.parse_settings(config),
            settings(prefs=("熊本県", "宮崎県"), local_min_scale=45, ttl=timedelta(hours=6), timeout=12.5),
        )

    def test_parse_settings_empty_local_scale_counts_as_absent(self):
        config = {"QUAKE_MIN_SCALE": "3", "QUAKE_LOCAL_MIN_SCALE": ""}
        self.assertEqual(quake_info.parse_settings(config).local_min_scale, None)

    def test_parse_settings_accepts_min_scale_with_local_pair(self):
        config = {"QUAKE_MIN_SCALE": "5弱", "QUAKE_PREFS": "熊本県", "QUAKE_LOCAL_MIN_SCALE": "3"}
        self.assertEqual(
            quake_info.parse_settings(config),
            settings(min_scale=45, prefs=("熊本県",), local_min_scale=30),
        )

    def test_parse_settings_prefs_without_local_scale_raises_value_error(self):
        with self.assertRaises(ValueError):
            quake_info.parse_settings({"QUAKE_PREFS": "熊本県", "QUAKE_MIN_SCALE": "3"})

    def test_parse_settings_local_scale_without_prefs_raises_value_error(self):
        with self.assertRaises(ValueError):
            quake_info.parse_settings({"QUAKE_LOCAL_MIN_SCALE": "5弱"})
        with self.assertRaises(ValueError):
            quake_info.parse_settings({"QUAKE_LOCAL_MIN_SCALE": "5弱", "QUAKE_MIN_SCALE": "3"})

    def test_parse_settings_without_any_condition_raises_value_error(self):
        with self.assertRaises(ValueError):
            quake_info.parse_settings({"QUAKE_TTL_HOURS": "12"})

    def test_parse_settings_invalid_scale_raises_value_error(self):
        for text in ("5", "8"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    quake_info.parse_settings({"QUAKE_MIN_SCALE": text})

    def test_parse_settings_ttl_not_positive_number_raises_value_error(self):
        for ttl in ("0", "-1", "nan", "abc"):
            with self.subTest(ttl=ttl):
                with self.assertRaises(ValueError):
                    quake_info.parse_settings({"QUAKE_MIN_SCALE": "3", "QUAKE_TTL_HOURS": ttl})

    def test_parse_settings_timeout_not_positive_number_raises_value_error(self):
        for timeout in ("0", "-1", "nan", "abc"):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    quake_info.parse_settings({"QUAKE_MIN_SCALE": "3", "QUAKE_TIMEOUT": timeout})


class QueryUrlTest(unittest.TestCase):
    def test_query_url_uses_min_scale_only(self):
        self.assertEqual(
            quake_info.query_url(settings(min_scale=30)),
            f"{API_URL}?limit=100&order=-1&min_scale=30",
        )

    def test_query_url_uses_local_scale_only(self):
        self.assertEqual(
            quake_info.query_url(settings(prefs=("熊本県",), local_min_scale=45)),
            f"{API_URL}?limit=100&order=-1&min_scale=45",
        )

    def test_query_url_uses_smaller_of_min_and_local_scale(self):
        cases = [(20, 45, 20), (50, 40, 40)]
        for min_scale, local_min_scale, expected in cases:
            with self.subTest(min_scale=min_scale, local_min_scale=local_min_scale):
                url = quake_info.query_url(
                    settings(min_scale=min_scale, prefs=("熊本県",), local_min_scale=local_min_scale)
                )
                self.assertEqual(url, f"{API_URL}?limit=100&order=-1&min_scale={expected}")


class FetchJsonTest(unittest.TestCase):
    def fetch_with(self, body):
        with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(body)) as urlopen:
            return quake_info.fetch_json("https://example.test/q", 12.5), urlopen

    def test_fetch_json_returns_parsed_list(self):
        reports = [quake_report()]
        result, _ = self.fetch_with(json.dumps(reports, ensure_ascii=False))
        self.assertEqual(result, reports)

    def test_fetch_json_requests_given_url_with_timeout(self):
        _, urlopen = self.fetch_with("[]")
        call = urlopen.call_args
        request = call.args[0]
        url = request.full_url if isinstance(request, urllib.request.Request) else request
        self.assertEqual(url, "https://example.test/q")
        self.assertIn(12.5, call.args + tuple(call.kwargs.values()))

    def test_fetch_json_non_list_raises_value_error(self):
        for body in ('{"code": 0}', "null", '"text"'):
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    self.fetch_with(body)

    def test_fetch_json_unreadable_body_raises_value_error(self):
        with self.assertRaises(ValueError):
            self.fetch_with("not json")

    def test_fetch_json_http_error_raises_os_error(self):
        error = urllib.error.HTTPError("https://example.test/q", 500, "Internal Server Error", {}, None)
        with mock.patch.object(urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(OSError):
                quake_info.fetch_json("https://example.test/q", 12.5)

    def test_fetch_json_connection_error_raises_os_error(self):
        with mock.patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("timeout")):
            with self.assertRaises(OSError):
                quake_info.fetch_json("https://example.test/q", 12.5)


class ParseTimeTest(unittest.TestCase):
    def test_parse_time_returns_jst_aware_datetime(self):
        result = quake_info.parse_time("2026/11/26 07:31:00")
        self.assertEqual(result, datetime(2026, 11, 26, 7, 31, 0, tzinfo=JST))
        self.assertEqual(result.utcoffset(), timedelta(hours=9))

    def test_parse_time_drops_fractional_seconds(self):
        result = quake_info.parse_time("2026/11/26 07:36:08.046")
        self.assertEqual(result, datetime(2026, 11, 26, 7, 36, 8, tzinfo=JST))
        self.assertEqual(result.microsecond, 0)

    def test_parse_time_invalid_text_raises_value_error(self):
        for text in ("", "2026-11-26 07:31:00", "2026/13/01 07:31:00"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    quake_info.parse_time(text)


class SelectReportsTest(unittest.TestCase):
    def test_select_reports_prefers_detail_scale_over_newer_scale_prompt(self):
        result = quake_info.select_reports([REAL_SCALEPROMPT_1119, REAL_DETAIL_1119])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["issue"]["type"], "DetailScale")
        self.assertEqual(result[0]["issue"]["time"], "2026/11/19 02:39:36")

    def test_select_reports_type_rank_order(self):
        times = {
            "ScalePrompt": "2026/11/26 07:40:00",
            "Destination": "2026/11/26 07:39:00",
            "ScaleAndDestination": "2026/11/26 07:38:00",
            "DetailScale": "2026/11/26 07:37:00",
        }
        steps = [
            (["ScalePrompt", "Destination", "ScaleAndDestination", "DetailScale"], "DetailScale"),
            (["ScalePrompt", "Destination", "ScaleAndDestination"], "ScaleAndDestination"),
            (["ScalePrompt", "Destination"], "Destination"),
            (["ScalePrompt"], "ScalePrompt"),
        ]
        for types, expected in steps:
            with self.subTest(expected=expected):
                reports = [quake_report(issue_type=t, issue_time=times[t]) for t in types]
                result = quake_info.select_reports(reports)
                self.assertEqual([r["issue"]["type"] for r in result], [expected])

    def test_select_reports_same_type_takes_newer_issue_time(self):
        older = quake_report(issue_type="ScalePrompt", issue_time="2026/11/26 07:40:00")
        newer = quake_report(issue_type="ScalePrompt", issue_time="2026/11/26 07:41:00")
        for reports in ([older, newer], [newer, older]):
            with self.subTest(order=[r["issue"]["time"] for r in reports]):
                result = quake_info.select_reports(reports)
                self.assertEqual(result, [newer])

    def test_select_reports_drops_foreign_and_other_reports(self):
        foreign_newest = quake_report(issue_type="Foreign", issue_time="2026/11/26 07:45:00")
        scale_prompt = quake_report(issue_type="ScalePrompt", issue_time="2026/11/26 07:40:00")
        other_only = quake_report(
            eq_time="2026/11/26 05:00:00", issue_type="Other", issue_time="2026/11/26 05:05:00"
        )
        result = quake_info.select_reports([foreign_newest, scale_prompt, other_only])
        self.assertEqual(result, [scale_prompt])

    def test_select_reports_returns_oldest_quake_first(self):
        newest = quake_report(eq_time="2026/11/26 07:31:00")
        middle = quake_report(eq_time="2026/11/26 05:00:00")
        oldest = quake_report(eq_time="2026/11/25 23:00:00")
        result = quake_info.select_reports([newest, oldest, middle])
        self.assertEqual([r["earthquake"]["time"] for r in result], [
            "2026/11/25 23:00:00",
            "2026/11/26 05:00:00",
            "2026/11/26 07:31:00",
        ])

    def test_select_reports_empty_list_returns_empty_list(self):
        self.assertEqual(quake_info.select_reports([]), [])

    def test_select_reports_malformed_report_raises_value_error(self):
        base = quake_report()
        malformed = [
            "not a dict",
            without(base, "earthquake"),
            without(base, "earthquake", "time"),
            without(base, "issue"),
            without(base, "issue", "type"),
            without(base, "issue", "time"),
            quake_report(issue_time="not a time"),
        ]
        for report in malformed:
            with self.subTest(report=report):
                with self.assertRaises(ValueError):
                    quake_info.select_reports([report])


class LocalScalesTest(unittest.TestCase):
    def test_local_scales_takes_max_per_pref_in_prefs_order(self):
        report = quake_report(points=(
            ("熊本県", 10), ("宮崎県", 10), ("熊本県", 30), ("熊本県", 20), ("鹿児島県", 40),
        ))
        result = quake_info.local_scales(report, ("宮崎県", "沖縄県", "熊本県"))
        self.assertEqual(list(result), ["宮崎県", "熊本県"])
        self.assertEqual(result, {"宮崎県": 10, "熊本県": 30})

    def test_local_scales_empty_prefs_or_points_returns_empty_dict(self):
        self.assertEqual(quake_info.local_scales(quake_report(), ()), {})
        self.assertEqual(quake_info.local_scales(quake_report(points=()), ("熊本県",)), {})


class MatchesTest(unittest.TestCase):
    def test_matches_min_scale_boundary(self):
        s = settings(min_scale=45)
        self.assertFalse(quake_info.matches(quake_report(max_scale=40), s, {}))
        self.assertTrue(quake_info.matches(quake_report(max_scale=45), s, {}))
        self.assertTrue(quake_info.matches(quake_report(max_scale=50), s, {}))

    def test_matches_local_scale_boundary_and_any_pref(self):
        s = settings(prefs=("熊本県", "宮崎県"), local_min_scale=30)
        self.assertTrue(quake_info.matches(quake_report(max_scale=10), s, {"熊本県": 30}))
        self.assertTrue(quake_info.matches(quake_report(max_scale=10), s, {"熊本県": 20, "宮崎県": 30}))
        self.assertFalse(quake_info.matches(quake_report(max_scale=10), s, {"熊本県": 20}))
        self.assertFalse(quake_info.matches(quake_report(max_scale=10), s, {}))

    def test_matches_local_only_setting_ignores_max_scale(self):
        s = settings(prefs=("熊本県",), local_min_scale=30)
        self.assertFalse(quake_info.matches(quake_report(max_scale=70), s, {"熊本県": 10}))

    def test_matches_true_when_either_condition_holds(self):
        s = settings(min_scale=60, prefs=("熊本県",), local_min_scale=40)
        self.assertTrue(quake_info.matches(quake_report(max_scale=30), s, {"熊本県": 45}))

    def test_matches_false_when_neither_condition_holds(self):
        s = settings(min_scale=60, prefs=("熊本県",), local_min_scale=40)
        self.assertFalse(quake_info.matches(quake_report(max_scale=30), s, {"熊本県": 30}))


class MakeBodyTest(unittest.TestCase):
    def test_make_body_full_example(self):
        body = quake_info.make_body(quake_report(), {"熊本県": 30})
        self.assertEqual(body, FULL_BODY)

    def test_make_body_without_source_name_or_measurements_example(self):
        report = quake_report(name="", magnitude=-1, depth=-1, tsunami="Checking", points=())
        body = quake_info.make_body(report, {})
        self.assertEqual(body, "11月26日7時31分ごろ、地震。最大震度3。津波は調査中。")

    def test_make_body_minute_is_two_digits(self):
        body = quake_info.make_body(quake_report(eq_time="2026/11/26 14:05:00"), {})
        self.assertIn("11月26日14時05分ごろ、", body)

    def test_make_body_depth_zero_is_very_shallow_and_other_depth_in_km(self):
        self.assertIn("深さごく浅い", quake_info.make_body(quake_report(depth=0), {}))
        self.assertIn("深さ10km", quake_info.make_body(quake_report(depth=10), {}))

    def test_make_body_magnitude_is_written_as_float(self):
        for magnitude, text in ((4, "M4.0"), (3.9, "M3.9")):
            with self.subTest(magnitude=magnitude):
                body = quake_info.make_body(quake_report(magnitude=magnitude), {})
                self.assertIn(text, body)

    def test_make_body_missing_item_is_skipped_and_others_joined(self):
        cases = [
            (quake_report(max_scale=-1, magnitude=4, depth=10), "M4.0、深さ10km。"),
            (quake_report(magnitude=-1, depth=10), "最大震度3、深さ10km。"),
            (quake_report(magnitude=4, depth=-1), "最大震度3、M4.0。"),
        ]
        for report, second in cases:
            with self.subTest(second=second):
                body = quake_info.make_body(report, {})
                self.assertEqual(body, PREFIX + second + "津波の心配なし。")

    def test_make_body_second_sentence_omitted_when_all_items_missing(self):
        report = quake_report(max_scale=-1, magnitude=-1, depth=-1)
        self.assertEqual(quake_info.make_body(report, {}), PREFIX + "津波の心配なし。")

    def test_make_body_tsunami_text_by_code(self):
        for code, text in quake_info.TSUNAMI_TEXT.items():
            with self.subTest(code=code):
                body = quake_info.make_body(quake_report(tsunami=code), {})
                self.assertEqual(body, PREFIX + "最大震度3、M4.0、深さごく浅い。" + text + "。")

    def test_make_body_unknown_tsunami_code_is_omitted(self):
        body = quake_info.make_body(quake_report(tsunami="Unknown"), {})
        self.assertEqual(body, PREFIX + "最大震度3、M4.0、深さごく浅い。")

    def test_make_body_local_prefs_joined_in_given_order(self):
        body = quake_info.make_body(quake_report(), {"熊本県": 30, "鹿児島県": 20})
        self.assertTrue(body.endswith("熊本県は震度3、鹿児島県は震度2。"), body)

    def test_make_body_local_scale_text_by_code(self):
        texts = {10: "1", 20: "2", 30: "3", 40: "4", 45: "5弱", 46: "5弱以上", 50: "5強", 55: "6弱", 60: "6強", 70: "7"}
        for scale, text in texts.items():
            with self.subTest(scale=scale):
                body = quake_info.make_body(quake_report(), {"熊本県": scale})
                self.assertTrue(body.endswith(f"熊本県は震度{text}。"), body)

    def test_make_body_max_scale_text_by_code(self):
        # 46 は points だけに出るので maxScale では使わない
        texts = {10: "1", 20: "2", 30: "3", 40: "4", 45: "5弱", 50: "5強", 55: "6弱", 60: "6強", 70: "7"}
        for scale, text in texts.items():
            with self.subTest(scale=scale):
                body = quake_info.make_body(quake_report(max_scale=scale), {})
                self.assertIn(f"最大震度{text}、M4.0", body)

    def test_make_body_long_local_list_is_cut_to_max_body(self):
        report = quake_report()
        local = {f"テスト県{i:02d}": 30 for i in range(30)}
        head = quake_info.make_body(report, {})
        body = quake_info.make_body(report, local)
        self.assertLessEqual(len(body), quake_info.MAX_BODY)
        self.assertTrue(body.startswith(head), body)
        self.assertTrue(body.endswith("。"), body)
        self.assertIn("テスト県00は震度3", body)
        self.assertNotIn("テスト県29は震度3", body)

    def test_make_body_local_sentence_dropped_when_first_pref_does_not_fit(self):
        def report_with_name(length):
            return quake_report(name="あ" * length)

        base_length = len(quake_info.make_body(report_with_name(1), {}))
        name_length = quake_info.MAX_BODY - 5 - (base_length - 1)
        report = report_with_name(name_length)
        head = quake_info.make_body(report, {})
        self.assertEqual(len(head), quake_info.MAX_BODY - 5)
        self.assertEqual(quake_info.make_body(report, {"熊本県": 30}), head)


class PriorityTest(unittest.TestCase):
    def test_priority_by_max_scale(self):
        cases = [(-1, 0), (30, 0), (40, 1), (45, 3), (50, 3), (70, 3)]
        for max_scale, expected in cases:
            with self.subTest(max_scale=max_scale):
                self.assertEqual(quake_info.priority(quake_report(max_scale=max_scale), False), expected)

    def test_priority_local_hit_is_at_least_one(self):
        self.assertEqual(quake_info.priority(quake_report(max_scale=30), True), 1)
        self.assertEqual(quake_info.priority(quake_report(max_scale=45), True), 3)


class MakeTopicTest(unittest.TestCase):
    def test_make_topic_has_expected_keys_and_values(self):
        topic = quake_info.make_topic(quake_report(), "本文", 1, timedelta(hours=12))
        self.assertEqual(set(topic), TOPIC_KEYS)
        self.assertEqual(
            topic,
            {
                "kind": "disaster",
                "ref": "quake:2026-11-26T07:31:00",
                "body": "本文",
                "priority": 1,
                "expires_at": "2026-11-26T19:31:00+09:00",
            },
        )

    def test_make_topic_expires_at_uses_given_ttl(self):
        topic = quake_info.make_topic(quake_report(), "本文", 0, timedelta(hours=6))
        self.assertEqual(topic["expires_at"], "2026-11-26T13:31:00+09:00")

    def test_make_topic_ref_drops_fractional_seconds(self):
        topic = quake_info.make_topic(quake_report(eq_time="2026/11/26 07:36:08.046"), "本文", 0, timedelta(hours=12))
        self.assertEqual(topic["ref"], "quake:2026-11-26T07:36:08")


if __name__ == "__main__":
    unittest.main()
