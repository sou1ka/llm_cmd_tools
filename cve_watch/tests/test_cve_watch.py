"""cve_watch.py の関数ごとの単体テスト。ネットワークには出ない（urlopen は mock する）。"""
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from helpers import (
    JST,
    LOCAL_NOW,
    TOPIC_KEYS,
    FakeResponse,
    cve,
    cvss_entry,
    header_value,
)

import cve_watch

Target = cve_watch.Target
Cve = cve_watch.Cve
MAX_BODY = cve_watch.MAX_BODY


def metric_list(kind, *scores_and_types):
    """同じ種類に複数のエントリがある metrics を作る。"""
    return {kind: [cvss_entry(kind, score, kind_type)[kind][0] for score, kind_type in scores_and_types]}


def request_of(call):
    """urlopen の呼び出しから (url, Request か str) を返す。"""
    return call.args[0]


def timeout_of(call):
    if "timeout" in call.kwargs:
        return call.kwargs["timeout"]
    return call.args[2] if len(call.args) > 2 else None


def request_url(request):
    return request.full_url if isinstance(request, urllib.request.Request) else request



class LoadConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env_path = Path(tmp.name) / ".env"
        env_patch = mock.patch.dict(os.environ, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for key in cve_watch.CONFIG_KEYS:
            os.environ.pop(key, None)

    def write_env(self, text):
        self.env_path.write_text(text, encoding="utf-8")

    def test_load_config_reads_key_value_pairs_from_env_file(self):
        self.write_env("CVE_TARGETS=apache:tomcat:10.1.30\nCVE_DAYS=7\n")
        config = cve_watch.load_config(self.env_path)
        self.assertEqual(config["CVE_TARGETS"], "apache:tomcat:10.1.30")
        self.assertEqual(config["CVE_DAYS"], "7")

    def test_load_config_skips_comments_blank_and_lines_without_equal(self):
        self.write_env("# comment\n\nNOEQUALS\nCVE_DAYS=7\n")
        self.assertEqual(cve_watch.load_config(self.env_path), {"CVE_DAYS": "7"})

    def test_load_config_strips_spaces_around_key_and_value(self):
        self.write_env("  CVE_TARGETS  =  apache:tomcat:10.1.30  \n")
        self.assertEqual(cve_watch.load_config(self.env_path), {"CVE_TARGETS": "apache:tomcat:10.1.30"})

    def test_load_config_splits_only_at_first_equal(self):
        self.write_env("NVD_API_KEY=abc=def\n")
        self.assertEqual(cve_watch.load_config(self.env_path), {"NVD_API_KEY": "abc=def"})

    def test_load_config_missing_file_returns_empty_dict(self):
        self.assertEqual(cve_watch.load_config(self.env_path), {})

    def test_load_config_environment_variable_overrides_file(self):
        self.write_env("CVE_DAYS=7\n")
        os.environ["CVE_DAYS"] = "9"
        self.assertEqual(cve_watch.load_config(self.env_path)["CVE_DAYS"], "9")

    def test_load_config_empty_environment_variable_keeps_file_value(self):
        self.write_env("CVE_DAYS=7\n")
        os.environ["CVE_DAYS"] = ""
        self.assertEqual(cve_watch.load_config(self.env_path)["CVE_DAYS"], "7")

    def test_load_config_environment_variable_without_file_value(self):
        os.environ["NVD_API_KEY"] = "from-env"
        self.assertEqual(cve_watch.load_config(self.env_path), {"NVD_API_KEY": "from-env"})

    def test_load_config_ignores_environment_variables_outside_config_keys(self):
        os.environ["CVE_UNRELATED_VALUE"] = "x"
        self.assertNotIn("CVE_UNRELATED_VALUE", cve_watch.load_config(self.env_path))


class ParseTargetsTest(unittest.TestCase):
    def test_parse_targets_single_target(self):
        self.assertEqual(cve_watch.parse_targets("apache:tomcat:10.1.30"), [Target("apache", "tomcat", "10.1.30")])

    def test_parse_targets_multiple_targets_keep_order(self):
        self.assertEqual(
            cve_watch.parse_targets("apache:tomcat:10.1.30,openssl:openssl:3.0.13"),
            [Target("apache", "tomcat", "10.1.30"), Target("openssl", "openssl", "3.0.13")],
        )

    def test_parse_targets_lowercases_parts(self):
        self.assertEqual(cve_watch.parse_targets("Apache:Tomcat:10.1.30"), [Target("apache", "tomcat", "10.1.30")])

    def test_parse_targets_strips_spaces_around_parts(self):
        self.assertEqual(
            cve_watch.parse_targets(" apache : tomcat : 10.1.30 "),
            [Target("apache", "tomcat", "10.1.30")],
        )

    def test_parse_targets_removes_duplicates_after_normalizing(self):
        self.assertEqual(
            cve_watch.parse_targets("apache:tomcat:10.1.30, Apache:TOMCAT:10.1.30 ,apache:tomcat:10.1.30"),
            [Target("apache", "tomcat", "10.1.30")],
        )

    def test_parse_targets_keeps_first_occurrence_order_when_deduplicating(self):
        self.assertEqual(
            cve_watch.parse_targets("a:b:1,c:d:2,a:b:1,c:d:2"),
            [Target("a", "b", "1"), Target("c", "d", "2")],
        )

    def test_parse_targets_same_product_different_version_is_not_duplicate(self):
        self.assertEqual(
            cve_watch.parse_targets("apache:tomcat:10.1.30,apache:tomcat:10.0"),
            [Target("apache", "tomcat", "10.1.30"), Target("apache", "tomcat", "10.0")],
        )

    def test_parse_targets_skips_empty_items(self):
        self.assertEqual(
            cve_watch.parse_targets(",a:b:1,,  ,c:d:2,"),
            [Target("a", "b", "1"), Target("c", "d", "2")],
        )

    def test_parse_targets_empty_text_returns_empty_list(self):
        self.assertEqual(cve_watch.parse_targets(""), [])

    def test_parse_targets_only_separators_returns_empty_list(self):
        self.assertEqual(cve_watch.parse_targets(" , ,"), [])

    def test_parse_targets_two_parts_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_targets("apache:tomcat")

    def test_parse_targets_four_parts_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_targets("apache:tomcat:10.1.30:extra")

    def test_parse_targets_empty_part_raises_value_error(self):
        for text in ("apache:tomcat:", ":tomcat:10.1.30", "apache::10.1.30"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    cve_watch.parse_targets(text)

    def test_parse_targets_part_of_only_spaces_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_targets("apache: :10.1.30")

    def test_parse_targets_one_bad_item_raises_for_whole_text(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_targets("apache:tomcat:10.1.30,apache:tomcat")

    def test_parse_targets_version_last_part_not_digits_raises_value_error(self):
        for text in ("apache:tomcat:1.8.0_431", "apache:tomcat:21.x", "apache:tomcat:10.1.", "apache:tomcat:10.1.3a"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    cve_watch.parse_targets(text)

    def test_parse_targets_version_last_part_digits_accepted(self):
        self.assertEqual(
            cve_watch.parse_targets("apache:tomcat:1.8.0,apache:tomcat:21"),
            [Target("apache", "tomcat", "1.8.0"), Target("apache", "tomcat", "21")],
        )


class ParseSettingsTest(unittest.TestCase):
    def test_parse_settings_defaults_when_config_is_empty(self):
        days, timeout, api_key = cve_watch.parse_settings({})
        self.assertEqual((days, timeout, api_key), (30, 30.0, None))
        self.assertIsInstance(days, int)
        self.assertIsInstance(timeout, float)

    def test_parse_settings_reads_given_values(self):
        days, timeout, api_key = cve_watch.parse_settings(
            {"CVE_DAYS": "7", "CVE_TIMEOUT": "12.5", "NVD_API_KEY": "secret"}
        )
        self.assertEqual((days, timeout, api_key), (7, 12.5, "secret"))
        self.assertIsInstance(days, int)
        self.assertIsInstance(timeout, float)

    def test_parse_settings_days_boundaries_accepted(self):
        for text in ("1", "30", "120"):
            with self.subTest(days=text):
                days, _, _ = cve_watch.parse_settings({"CVE_DAYS": text})
                self.assertEqual(days, int(text))

    def test_parse_settings_days_out_of_range_raises_value_error(self):
        for text in ("0", "121", "-1"):
            with self.subTest(days=text):
                with self.assertRaises(ValueError):
                    cve_watch.parse_settings({"CVE_DAYS": text})

    def test_parse_settings_days_not_integer_raises_value_error(self):
        for text in ("abc", "1.5"):
            with self.subTest(days=text):
                with self.assertRaises(ValueError):
                    cve_watch.parse_settings({"CVE_DAYS": text})

    def test_parse_settings_timeout_positive_accepted(self):
        _, timeout, _ = cve_watch.parse_settings({"CVE_TIMEOUT": "0.5"})
        self.assertEqual(timeout, 0.5)

    def test_parse_settings_timeout_zero_or_negative_raises_value_error(self):
        for text in ("0", "-1"):
            with self.subTest(timeout=text):
                with self.assertRaises(ValueError):
                    cve_watch.parse_settings({"CVE_TIMEOUT": text})

    def test_parse_settings_timeout_nan_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_settings({"CVE_TIMEOUT": "nan"})

    def test_parse_settings_timeout_not_number_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_settings({"CVE_TIMEOUT": "abc"})

    def test_parse_settings_empty_api_key_is_none(self):
        _, _, api_key = cve_watch.parse_settings({"NVD_API_KEY": ""})
        self.assertIsNone(api_key)

    def test_parse_settings_missing_api_key_is_none(self):
        _, _, api_key = cve_watch.parse_settings({"CVE_DAYS": "7"})
        self.assertIsNone(api_key)


class LabelTest(unittest.TestCase):
    def test_label_format(self):
        self.assertEqual(cve_watch.label(Target("apache", "tomcat", "10.1.30")), "apache:tomcat:10.1.30")

    def test_label_uses_version_as_given(self):
        self.assertEqual(cve_watch.label(Target("openssl", "openssl", "3.0")), "openssl:openssl:3.0")


class VersionEndTest(unittest.TestCase):
    def test_version_end_increments_single_part(self):
        self.assertEqual(cve_watch.version_end("21"), "22")

    def test_version_end_increments_last_part(self):
        self.assertEqual(cve_watch.version_end("10.1"), "10.2")
        self.assertEqual(cve_watch.version_end("10.1.30"), "10.1.31")
        self.assertEqual(cve_watch.version_end("1.8"), "1.9")

    def test_version_end_carries_into_two_digits(self):
        self.assertEqual(cve_watch.version_end("9"), "10")
        self.assertEqual(cve_watch.version_end("1.9"), "1.10")
        self.assertEqual(cve_watch.version_end("8.9"), "8.10")


class QueryUrlTest(unittest.TestCase):
    def test_query_url_exact_string(self):
        start = datetime(2026, 10, 28, 16, 0, 0, tzinfo=timezone.utc)
        end = datetime(2026, 11, 27, 16, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            cve_watch.query_url(Target("apache", "tomcat", "10.1"), start, end),
            "https://services.nvd.nist.gov/rest/json/cves/2.0"
            "?virtualMatchString=cpe:2.3:a:apache:tomcat"
            "&versionStart=10.1&versionStartType=including"
            "&versionEnd=10.2&versionEndType=excluding"
            "&pubStartDate=2026-10-28T16:00:00.000"
            "&pubEndDate=2026-11-27T16:00:00.000",
        )

    def test_query_url_version_end_is_next_value_of_last_part(self):
        start = datetime(2026, 10, 28, 16, 0, 0, tzinfo=timezone.utc)
        end = datetime(2026, 11, 27, 16, 0, 0, tzinfo=timezone.utc)
        for version, expected_end in (("10.1.30", "10.1.31"), ("21", "22")):
            with self.subTest(version=version):
                url = cve_watch.query_url(Target("apache", "tomcat", version), start, end)
                self.assertIn(
                    f"&versionStart={version}&versionStartType=including"
                    f"&versionEnd={expected_end}&versionEndType=excluding&",
                    url,
                )

    def test_query_url_quotes_product(self):
        start = datetime(2026, 10, 28, 16, 0, 0, tzinfo=timezone.utc)
        end = datetime(2026, 11, 27, 16, 0, 0, tzinfo=timezone.utc)
        url = cve_watch.query_url(Target("a", "b c", "1"), start, end)
        self.assertIn("?virtualMatchString=cpe:2.3:a:a:b%20c&", url)

    def test_query_url_uses_given_start_and_end_as_is(self):
        start = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        end = datetime(2026, 1, 9, 3, 4, 5, tzinfo=timezone.utc)
        url = cve_watch.query_url(Target("a", "b", "1"), start, end)
        self.assertIn("&pubStartDate=2026-01-02T03:04:05.000&", url)
        self.assertTrue(url.endswith("&pubEndDate=2026-01-09T03:04:05.000"))

    def test_query_url_drops_microseconds_in_time_format(self):
        start = datetime(2026, 10, 28, 16, 0, 0, 123456, tzinfo=timezone.utc)
        end = datetime(2026, 11, 27, 16, 0, 0, tzinfo=timezone.utc)
        url = cve_watch.query_url(Target("apache", "tomcat", "10.1.30"), start, end)
        self.assertIn("&pubStartDate=2026-10-28T16:00:00.000&", url)


class FetchJsonTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("cve_watch.urllib.request.urlopen")
        self.urlopen = patcher.start()
        self.addCleanup(patcher.stop)
        self.urlopen.return_value = FakeResponse(b'{"resultsPerPage": 0, "vulnerabilities": []}')

    def test_fetch_json_returns_parsed_dict(self):
        result = cve_watch.fetch_json("https://example.test/a", None, 30)
        self.assertEqual(result, {"resultsPerPage": 0, "vulnerabilities": []})

    def test_fetch_json_requests_given_url(self):
        cve_watch.fetch_json("https://example.test/a?x=1", None, 30)
        self.assertEqual(request_url(request_of(self.urlopen.call_args)), "https://example.test/a?x=1")

    def test_fetch_json_sends_api_key_header_when_given(self):
        cve_watch.fetch_json("https://example.test/a", "secret-key", 30)
        self.assertEqual(header_value(request_of(self.urlopen.call_args), "apiKey"), "secret-key")

    def test_fetch_json_sends_no_api_key_header_when_none(self):
        cve_watch.fetch_json("https://example.test/a", None, 30)
        self.assertIsNone(header_value(request_of(self.urlopen.call_args), "apiKey"))

    def test_fetch_json_passes_timeout_to_urlopen(self):
        cve_watch.fetch_json("https://example.test/a", None, 12.5)
        self.assertEqual(timeout_of(self.urlopen.call_args), 12.5)

    def test_fetch_json_http_error_raises_os_error(self):
        self.urlopen.side_effect = urllib.error.HTTPError("https://example.test/a", 503, "Unavailable", None, None)
        with self.assertRaises(OSError):
            cve_watch.fetch_json("https://example.test/a", None, 30)

    def test_fetch_json_url_error_raises_os_error(self):
        self.urlopen.side_effect = urllib.error.URLError("name resolution failed")
        with self.assertRaises(OSError):
            cve_watch.fetch_json("https://example.test/a", None, 30)

    def test_fetch_json_invalid_json_raises_value_error(self):
        self.urlopen.return_value = FakeResponse(b"<html>not json</html>")
        with self.assertRaises(ValueError):
            cve_watch.fetch_json("https://example.test/a", None, 30)

    def test_fetch_json_empty_body_raises_value_error(self):
        self.urlopen.return_value = FakeResponse(b"")
        with self.assertRaises(ValueError):
            cve_watch.fetch_json("https://example.test/a", None, 30)


class CveScoreTest(unittest.TestCase):
    def test_cve_score_none_for_empty_metrics(self):
        self.assertIsNone(cve_watch.cve_score({}))

    def test_cve_score_none_when_all_lists_empty(self):
        self.assertIsNone(cve_watch.cve_score({"cvssMetricV31": [], "cvssMetricV2": []}))

    def test_cve_score_returns_float(self):
        score = cve_watch.cve_score(cvss_entry("cvssMetricV31", 10.0))
        self.assertEqual(score, 10.0)
        self.assertIsInstance(score, float)

    def test_cve_score_v40_preferred_over_v31(self):
        metrics = {**cvss_entry("cvssMetricV31", 9.8), **cvss_entry("cvssMetricV40", 7.1)}
        self.assertEqual(cve_watch.cve_score(metrics), 7.1)

    def test_cve_score_v31_preferred_over_v30(self):
        metrics = {**cvss_entry("cvssMetricV30", 9.1), **cvss_entry("cvssMetricV31", 5.5)}
        self.assertEqual(cve_watch.cve_score(metrics), 5.5)

    def test_cve_score_v30_preferred_over_v2(self):
        metrics = {**cvss_entry("cvssMetricV2", 7.5), **cvss_entry("cvssMetricV30", 6.1)}
        self.assertEqual(cve_watch.cve_score(metrics), 6.1)

    def test_cve_score_falls_back_to_v2_when_only_v2(self):
        self.assertEqual(cve_watch.cve_score(cvss_entry("cvssMetricV2", 5.0)), 5.0)

    def test_cve_score_kind_order_beats_primary_flag(self):
        metrics = {
            **cvss_entry("cvssMetricV31", 9.8, "Secondary"),
            **cvss_entry("cvssMetricV2", 5.0, "Primary"),
        }
        self.assertEqual(cve_watch.cve_score(metrics), 9.8)

    def test_cve_score_primary_preferred_within_same_kind(self):
        metrics = metric_list("cvssMetricV31", (5.0, "Secondary"), (9.1, "Primary"))
        self.assertEqual(cve_watch.cve_score(metrics), 9.1)

    def test_cve_score_first_entry_used_when_no_primary(self):
        metrics = metric_list("cvssMetricV31", (5.0, "Secondary"), (9.1, "Secondary"))
        self.assertEqual(cve_watch.cve_score(metrics), 5.0)

    def test_cve_score_primary_in_v40_list_beats_first_secondary(self):
        metrics = metric_list("cvssMetricV40", (4.3, "Secondary"), (8.7, "Primary"))
        self.assertEqual(cve_watch.cve_score(metrics), 8.7)

    def test_cve_score_skips_empty_higher_kind(self):
        metrics = {"cvssMetricV40": [], **cvss_entry("cvssMetricV31", 9.8)}
        self.assertEqual(cve_watch.cve_score(metrics), 9.8)


class ParseCvesTest(unittest.TestCase):
    def test_parse_cves_returns_entries_in_response_order(self):
        data = {
            "vulnerabilities": [
                {"cve": {"id": "CVE-2026-0002", "published": "2026-11-02T00:00:00.000",
                         "metrics": cvss_entry("cvssMetricV31", 9.8)}},
                {"cve": {"id": "CVE-2026-0001", "published": "2026-11-01T00:00:00.000",
                         "metrics": cvss_entry("cvssMetricV2", 4.3)}},
            ]
        }
        self.assertEqual(
            cve_watch.parse_cves(data),
            [
                Cve("CVE-2026-0002", "2026-11-02T00:00:00.000", 9.8),
                Cve("CVE-2026-0001", "2026-11-01T00:00:00.000", 4.3),
            ],
        )

    def test_parse_cves_keeps_published_as_string(self):
        data = {"vulnerabilities": [{"cve": {"id": "CVE-2026-0001", "published": "2026-11-01T00:00:00.000"}}]}
        self.assertEqual(cve_watch.parse_cves(data)[0].published, "2026-11-01T00:00:00.000")

    def test_parse_cves_missing_metrics_gives_none_score(self):
        data = {"vulnerabilities": [{"cve": {"id": "CVE-2026-0001", "published": "2026-11-01T00:00:00.000"}}]}
        self.assertIsNone(cve_watch.parse_cves(data)[0].score)

    def test_parse_cves_empty_vulnerabilities_returns_empty_list(self):
        self.assertEqual(cve_watch.parse_cves({"vulnerabilities": []}), [])

    def test_parse_cves_ignores_extra_keys(self):
        data = {
            "resultsPerPage": 1,
            "vulnerabilities": [
                {"cve": {"id": "CVE-2026-0001", "published": "2026-11-01T00:00:00.000",
                         "vulnStatus": "Analyzed", "ssvcV203": []}}
            ],
        }
        self.assertEqual(cve_watch.parse_cves(data), [Cve("CVE-2026-0001", "2026-11-01T00:00:00.000", None)])

    def test_parse_cves_vulnerabilities_not_list_raises_value_error(self):
        for value in ({}, None, "text"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    cve_watch.parse_cves({"vulnerabilities": value})

    def test_parse_cves_missing_vulnerabilities_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_cves({"resultsPerPage": 0})

    def test_parse_cves_entry_without_cve_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_cves({"vulnerabilities": [{"other": {}}]})

    def test_parse_cves_entry_without_id_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_cves({"vulnerabilities": [{"cve": {"published": "2026-11-01T00:00:00.000"}}]})

    def test_parse_cves_entry_without_published_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_cves({"vulnerabilities": [{"cve": {"id": "CVE-2026-0001"}}]})

    def test_parse_cves_published_not_string_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_cves(
                {"vulnerabilities": [{"cve": {"id": "CVE-2026-0001", "published": None}}]}
            )

    def test_parse_cves_entry_not_dict_raises_value_error(self):
        with self.assertRaises(ValueError):
            cve_watch.parse_cves({"vulnerabilities": ["CVE-2026-0001"]})


class SeenFileTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "seen.json"


class LoadSeenTest(SeenFileTestCase):
    def test_load_seen_missing_file_returns_empty_dict(self):
        self.assertEqual(cve_watch.load_seen(self.path), {})

    def test_load_seen_reads_mapping(self):
        self.path.write_text(json.dumps({"CVE-2026-0001": "2026-11-01T00:00:00.000"}), encoding="utf-8")
        self.assertEqual(cve_watch.load_seen(self.path), {"CVE-2026-0001": "2026-11-01T00:00:00.000"})

    def test_load_seen_broken_json_returns_empty_dict_and_logs(self):
        self.path.write_text("{not json", encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cve_watch.load_seen(self.path), {})
        self.assertTrue(err.getvalue().strip())

    def test_load_seen_empty_file_returns_empty_dict_and_logs(self):
        self.path.write_text("", encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cve_watch.load_seen(self.path), {})
        self.assertTrue(err.getvalue().strip())

    def test_load_seen_list_returns_empty_dict_and_logs(self):
        self.path.write_text('["CVE-2026-0001"]', encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cve_watch.load_seen(self.path), {})
        self.assertTrue(err.getvalue().strip())

    def test_load_seen_non_string_value_returns_empty_dict_and_logs(self):
        for value in ({"CVE-2026-0001": None}, {"CVE-2026-0001": 1}, {"CVE-2026-0001": ["x"]}):
            with self.subTest(value=value):
                self.path.write_text(json.dumps(value), encoding="utf-8")
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(cve_watch.load_seen(self.path), {})
                self.assertTrue(err.getvalue().strip())

    def test_load_seen_one_bad_value_rejects_whole_file(self):
        self.path.write_text(
            json.dumps({"CVE-2026-0001": "2026-11-01T00:00:00.000", "CVE-2026-0002": 5}),
            encoding="utf-8",
        )
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cve_watch.load_seen(self.path), {})


class SaveSeenTest(SeenFileTestCase):
    def test_save_seen_round_trip_with_load_seen(self):
        seen = {"CVE-2026-0001": "2026-11-01T00:00:00.000", "CVE-2026-0002": "2026-11-02T00:00:00.000"}
        cve_watch.save_seen(self.path, seen)
        self.assertEqual(cve_watch.load_seen(self.path), seen)

    def test_save_seen_writes_keys_sorted(self):
        cve_watch.save_seen(
            self.path,
            {"CVE-2026-0002": "2026-11-02T00:00:00.000", "CVE-2026-0001": "2026-11-01T00:00:00.000"},
        )
        text = self.path.read_text(encoding="utf-8")
        self.assertLess(text.index("CVE-2026-0001"), text.index("CVE-2026-0002"))

    def test_save_seen_writes_utf8_json_object(self):
        cve_watch.save_seen(self.path, {"CVE-2026-0001": "2026-11-01T00:00:00.000"})
        self.assertEqual(json.loads(self.path.read_bytes().decode("utf-8")), {"CVE-2026-0001": "2026-11-01T00:00:00.000"})

    def test_save_seen_overwrites_existing_file(self):
        self.path.write_text(json.dumps({"CVE-OLD-0001": "2026-11-01T00:00:00.000"}), encoding="utf-8")
        cve_watch.save_seen(self.path, {"CVE-2026-0002": "2026-11-02T00:00:00.000"})
        self.assertEqual(cve_watch.load_seen(self.path), {"CVE-2026-0002": "2026-11-02T00:00:00.000"})

    def test_save_seen_empty_dict_round_trip(self):
        cve_watch.save_seen(self.path, {})
        self.assertEqual(cve_watch.load_seen(self.path), {})


class PruneSeenTest(unittest.TestCase):
    START = "2026-10-28T16:00:00.000"

    def test_prune_seen_removes_published_before_start(self):
        seen = {"CVE-2026-0001": "2026-10-27T23:59:59.999", "CVE-2026-0002": "2026-11-01T00:00:00.000"}
        self.assertEqual(cve_watch.prune_seen(seen, self.START), {"CVE-2026-0002": "2026-11-01T00:00:00.000"})

    def test_prune_seen_keeps_published_equal_to_start(self):
        seen = {"CVE-2026-0001": self.START}
        self.assertEqual(cve_watch.prune_seen(seen, self.START), {"CVE-2026-0001": self.START})

    def test_prune_seen_removes_one_millisecond_before_start(self):
        seen = {"CVE-2026-0001": "2026-10-28T15:59:59.999"}
        self.assertEqual(cve_watch.prune_seen(seen, self.START), {})

    def test_prune_seen_keeps_one_millisecond_after_start(self):
        seen = {"CVE-2026-0001": "2026-10-28T16:00:00.001"}
        self.assertEqual(cve_watch.prune_seen(seen, self.START), seen)

    def test_prune_seen_returns_new_dict_and_keeps_input(self):
        seen = {"CVE-2026-0001": "2026-10-01T00:00:00.000", "CVE-2026-0002": "2026-11-01T00:00:00.000"}
        result = cve_watch.prune_seen(seen, self.START)
        self.assertIsNot(result, seen)
        self.assertEqual(len(seen), 2)

    def test_prune_seen_empty_dict_returns_empty_dict(self):
        self.assertEqual(cve_watch.prune_seen({}, self.START), {})

    def test_prune_seen_all_old_returns_empty_dict(self):
        seen = {"CVE-2026-0001": "2025-01-01T00:00:00.000", "CVE-2026-0002": "2026-01-01T00:00:00.000"}
        self.assertEqual(cve_watch.prune_seen(seen, self.START), {})


class MakeBodyTest(unittest.TestCase):
    TARGET = Target("apache", "tomcat", "10.1.30")

    def test_make_body_exact_text_sorted_by_score(self):
        cves = [
            cve("CVE-2026-1001", 8.1),
            cve("CVE-2026-1002", 9.8),
            cve("CVE-2026-1003", None),
            cve("CVE-2026-1004", 9.1),
        ]
        self.assertEqual(
            cve_watch.make_body(self.TARGET, cves),
            "tomcat 10.1.30 に影響する新しい CVE が4件。"
            "CVE-2026-1002（9.8）、CVE-2026-1004（9.1）、CVE-2026-1001（8.1）、CVE-2026-1003（評価なし）",
        )

    def test_make_body_single_cve(self):
        self.assertEqual(
            cve_watch.make_body(self.TARGET, [cve("CVE-2026-1001", 8.1)]),
            "tomcat 10.1.30 に影響する新しい CVE が1件。CVE-2026-1001（8.1）",
        )

    def test_make_body_score_10_is_written_with_decimal(self):
        target = Target("apache", "tomcat", "10.0")
        self.assertEqual(
            cve_watch.make_body(target, [cve("CVE-2026-1001", 10.0)]),
            "tomcat 10.0 に影響する新しい CVE が1件。CVE-2026-1001（10.0）",
        )

    def test_make_body_equal_scores_keep_input_order(self):
        cves = [cve("CVE-2026-1001", 9.8), cve("CVE-2026-1002", 9.8)]
        self.assertEqual(
            cve_watch.make_body(self.TARGET, cves),
            "tomcat 10.1.30 に影響する新しい CVE が2件。CVE-2026-1001（9.8）、CVE-2026-1002（9.8）",
        )

    def test_make_body_missing_scores_keep_input_order_and_go_last(self):
        cves = [cve("CVE-2026-1001", None), cve("CVE-2026-1002", 3.1), cve("CVE-2026-1003", None)]
        self.assertEqual(
            cve_watch.make_body(self.TARGET, cves),
            "tomcat 10.1.30 に影響する新しい CVE が3件。"
            "CVE-2026-1002（3.1）、CVE-2026-1001（評価なし）、CVE-2026-1003（評価なし）",
        )

    def test_make_body_exactly_max_length_is_not_truncated(self):
        tail = " 10.1.30 に影響する新しい CVE が2件。"
        joined = "CVE-2026-0001（9.8）、CVE-2026-0002（9.8）"
        product = "p" * (MAX_BODY - len(tail) - len(joined))
        target = Target("apache", product, "10.1.30")
        cves = [cve("CVE-2026-0001", 9.8), cve("CVE-2026-0002", 9.8)]
        body = cve_watch.make_body(target, cves)
        self.assertEqual(body, product + tail + joined)
        self.assertEqual(len(body), MAX_BODY)

    def test_make_body_one_over_max_length_writes_first_item_and_rest_count(self):
        tail = " 10.1.30 に影響する新しい CVE が2件。"
        joined = "CVE-2026-0001（9.8）、CVE-2026-0002（9.8）"
        product = "p" * (MAX_BODY - len(tail) - len(joined) + 1)
        target = Target("apache", product, "10.1.30")
        cves = [cve("CVE-2026-0001", 9.8), cve("CVE-2026-0002", 9.8)]
        body = cve_watch.make_body(target, cves)
        self.assertEqual(body, product + tail + "CVE-2026-0001（9.8） ほか1件")
        self.assertLessEqual(len(body), MAX_BODY)

    def test_make_body_truncates_to_largest_k_that_fits(self):
        cves = [cve(f"CVE-2026-{i:04d}", 9.8) for i in range(1, 5)]
        tail_len = len(" 10.1.30 に影響する新しい CVE が4件。")
        for product_len in range(100, MAX_BODY - tail_len - len("ほか4件") + 1):
            target = Target("apache", "p" * product_len, "10.1.30")
            with self.subTest(product_len=product_len):
                body = cve_watch.make_body(target, cves)
                self.assertLessEqual(len(body), MAX_BODY)
                k = _expected_k(target, cves)
                self.assertEqual(body, _candidate(target, cves, k))

    def test_make_body_k_zero_writes_only_rest_count_after_head(self):
        tail = " 10.1.30 に影響する新しい CVE が2件。"
        # head を 190 文字にして、先頭の1件（18文字＋区切り）が入らない状態にする
        product = "p" * (190 - len(tail))
        target = Target("apache", product, "10.1.30")
        cves = [cve("CVE-2026-0001", 9.8), cve("CVE-2026-0002", 9.8)]
        body = cve_watch.make_body(target, cves)
        self.assertEqual(body, product + " 10.1.30 に影響する新しい CVE が2件。ほか2件")
        self.assertNotIn("CVE-2026", body)
        self.assertLessEqual(len(body), MAX_BODY)


def _expected_k(target, cves):
    """仕様どおり収まる最大の先頭件数 k を求める（テストの期待値計算用）。"""
    best = 0
    for k in range(len(cves)):
        if len(_candidate(target, cves, k)) <= MAX_BODY:
            best = k
    return best


def _candidate(target, cves, k):
    """先頭 k 件を書いたときの本文（テストの期待値計算用）。点数の高い順に並べてから使う。"""
    ordered = sorted(cves, key=lambda c: (c.score is None, -(c.score or 0)))
    head = f"{target.product} {target.version} に影響する新しい CVE が{len(cves)}件。"
    if k == 0:
        return head + f"ほか{len(cves)}件"
    items = "、".join(f"{c.id}（{'評価なし' if c.score is None else str(c.score)}）" for c in ordered[:k])
    rest = len(cves) - k
    if rest == 0:
        return head + items
    return head + items + f" ほか{rest}件"


class PriorityTest(unittest.TestCase):
    def test_priority_9_0_is_3(self):
        self.assertEqual(cve_watch.priority([cve("CVE-2026-0001", 9.0)]), 3)

    def test_priority_just_under_9_is_1(self):
        self.assertEqual(cve_watch.priority([cve("CVE-2026-0001", 8.99)]), 1)

    def test_priority_7_0_is_1(self):
        self.assertEqual(cve_watch.priority([cve("CVE-2026-0001", 7.0)]), 1)

    def test_priority_just_under_7_is_0(self):
        self.assertEqual(cve_watch.priority([cve("CVE-2026-0001", 6.9)]), 0)

    def test_priority_missing_scores_only_is_0(self):
        self.assertEqual(cve_watch.priority([cve("CVE-2026-0001", None), cve("CVE-2026-0002", None)]), 0)

    def test_priority_uses_highest_score(self):
        self.assertEqual(cve_watch.priority([cve("CVE-2026-0001", 6.9), cve("CVE-2026-0002", 9.0)]), 3)
        self.assertEqual(cve_watch.priority([cve("CVE-2026-0001", None), cve("CVE-2026-0002", 7.5)]), 1)


class MakeTopicTest(unittest.TestCase):
    TARGET = Target("apache", "tomcat", "10.1.30")

    def test_make_topic_has_exact_keys(self):
        topic = cve_watch.make_topic(self.TARGET, "B", 3, LOCAL_NOW)
        self.assertEqual(set(topic), TOPIC_KEYS)

    def test_make_topic_exact_values(self):
        topic = cve_watch.make_topic(self.TARGET, "本文", 3, LOCAL_NOW)
        self.assertEqual(
            topic,
            {
                "kind": cve_watch.KIND,
                "ref": "cve:tomcat:10.1.30:2026-11-28",
                "body": "本文",
                "priority": 3,
                "expires_at": "2026-11-28T23:59:59+09:00",
            },
        )

    def test_make_topic_kind_is_vuln(self):
        self.assertEqual(cve_watch.make_topic(self.TARGET, "B", 0, LOCAL_NOW)["kind"], "vuln")

    def test_make_topic_passes_priority_through(self):
        self.assertEqual(cve_watch.make_topic(self.TARGET, "B", 0, LOCAL_NOW)["priority"], 0)
        self.assertEqual(cve_watch.make_topic(self.TARGET, "B", 1, LOCAL_NOW)["priority"], 1)

    def test_make_topic_ref_uses_date_of_now_in_its_own_timezone(self):
        now = datetime(2026, 11, 27, 23, 30, 0, tzinfo=timezone.utc)
        topic = cve_watch.make_topic(self.TARGET, "B", 0, now)
        self.assertEqual(topic["ref"], "cve:tomcat:10.1.30:2026-11-27")
        self.assertEqual(topic["expires_at"], "2026-11-27T23:59:59+00:00")

    def test_make_topic_expires_at_is_end_of_day_ignoring_time_and_micro(self):
        now = datetime(2026, 11, 27, 0, 0, 0, 999999, tzinfo=JST)
        self.assertEqual(
            cve_watch.make_topic(self.TARGET, "B", 0, now)["expires_at"],
            "2026-11-27T23:59:59+09:00",
        )

    def test_make_topic_expires_at_parses_with_timezone(self):
        expires = datetime.fromisoformat(cve_watch.make_topic(self.TARGET, "B", 0, LOCAL_NOW)["expires_at"])
        self.assertIsNotNone(expires.tzinfo)
        self.assertEqual(expires.utcoffset(), timedelta(hours=9))


if __name__ == "__main__":
    unittest.main()
