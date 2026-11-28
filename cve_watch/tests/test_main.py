"""cve_watch.main() の結合テスト。fetch_json と time.sleep は差し替え、SCRIPT_DIR は一時ディレクトリ、datetime.now は固定する。"""
import unittest

from helpers import (
    DEFAULT_PUBLISHED,
    MainTestCase,
    TOPIC_KEYS,
    cve_item,
    nvd_response,
    one_topic_lines,
    cvss_entry,
)

import cve_watch

BASE_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
PERIOD_30 = "&pubStartDate=2026-10-28T16:00:00.000&pubEndDate=2026-11-27T16:00:00.000"
TOMCAT_URL = (
    BASE_URL
    + "?virtualMatchString=cpe:2.3:a:apache:tomcat&versionStart=10.1.30&versionStartType=including"
    + "&versionEnd=10.1.31&versionEndType=excluding"
    + PERIOD_30
)
HTTPD_URL = (
    BASE_URL
    + "?virtualMatchString=cpe:2.3:a:apache:httpd&versionStart=2.4.58&versionStartType=including"
    + "&versionEnd=2.4.59&versionEndType=excluding"
    + PERIOD_30
)
TOMCAT_REF = "cve:tomcat:10.1.30:2026-11-28"
HTTPD_REF = "cve:httpd:2.4.58:2026-11-28"
TOMCAT = ("apache:tomcat:10.1.30",)
TWO_TARGETS = "apache:tomcat:10.1.30,apache:httpd:2.4.58"
OLD_PUBLISHED = "2026-10-27T23:59:59.000"
EDGE_PUBLISHED = "2026-10-28T16:00:00.000"


def tomcat_item(cve_id, score=9.8, published=DEFAULT_PUBLISHED):
    return cve_item(cve_id, published=published, metrics=cvss_entry("cvssMetricV31", score))


class MainConfigErrorTest(MainTestCase):
    def assert_config_error(self, values):
        self.write_env(values)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(self.fetch_calls, [])

    def test_main_without_env_file_exits_1_without_request(self):
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(self.fetch_calls, [])

    def test_main_empty_cve_targets_exits_1_without_request(self):
        self.assert_config_error({"CVE_TARGETS": ""})

    def test_main_only_separators_in_cve_targets_exits_1_without_request(self):
        self.assert_config_error({"CVE_TARGETS": " , ,"})

    def test_main_malformed_target_exits_1_without_request(self):
        self.assert_config_error({"CVE_TARGETS": "apache:tomcat"})

    def test_main_invalid_cve_days_exits_1_without_request(self):
        for days in ("0", "121", "abc"):
            with self.subTest(days=days):
                self.assert_config_error({"CVE_TARGETS": TOMCAT[0], "CVE_DAYS": days})

    def test_main_invalid_cve_timeout_exits_1_without_request(self):
        for timeout in ("0", "-1", "nan"):
            with self.subTest(timeout=timeout):
                self.assert_config_error({"CVE_TARGETS": TOMCAT[0], "CVE_TIMEOUT": timeout})


class MainRequestTest(MainTestCase):
    def test_main_queries_each_target_in_order_with_default_period(self):
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        self.run_main()
        self.assertEqual([call["url"] for call in self.fetch_calls], [TOMCAT_URL, HTTPD_URL])

    def test_main_period_is_cve_days_before_now_in_utc(self):
        self.write_env({"CVE_TARGETS": TOMCAT[0], "CVE_DAYS": "7"})
        self.run_main()
        self.assertEqual(
            self.fetch_calls[0]["url"],
            BASE_URL
            + "?virtualMatchString=cpe:2.3:a:apache:tomcat&versionStart=10.1.30&versionStartType=including"
            + "&versionEnd=10.1.31&versionEndType=excluding"
            + "&pubStartDate=2026-11-20T16:00:00.000&pubEndDate=2026-11-27T16:00:00.000",
        )

    def test_main_lowercases_target_in_query(self):
        self.write_env({"CVE_TARGETS": " Apache : Tomcat : 10.1.30 "})
        self.run_main()
        self.assertEqual(self.fetch_calls[0]["url"], TOMCAT_URL)

    def test_main_passes_api_key_to_every_request(self):
        self.write_env({"CVE_TARGETS": TWO_TARGETS, "NVD_API_KEY": "secret-key"})
        self.run_main()
        self.assertEqual([call["api_key"] for call in self.fetch_calls], ["secret-key", "secret-key"])

    def test_main_passes_none_api_key_when_not_configured(self):
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        self.run_main()
        self.assertIsNone(self.fetch_calls[0]["api_key"])

    def test_main_passes_configured_timeout_to_every_request(self):
        self.write_env({"CVE_TARGETS": TWO_TARGETS, "CVE_TIMEOUT": "12.5"})
        self.run_main()
        self.assertEqual([call["timeout"] for call in self.fetch_calls], [12.5, 12.5])

    def test_main_default_timeout_is_30_seconds(self):
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        self.run_main()
        self.assertEqual(self.fetch_calls[0]["timeout"], 30.0)

    def test_main_sleeps_between_requests_but_not_before_first(self):
        self.write_env({"CVE_TARGETS": "a:b:1,c:d:2,e:f:3"})
        self.run_main()
        self.assertEqual(self.events, ["fetch", "sleep", "fetch", "sleep", "fetch"])
        self.assertEqual(self.sleep_calls, [cve_watch.REQUEST_INTERVAL, cve_watch.REQUEST_INTERVAL])

    def test_main_single_target_does_not_sleep(self):
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        self.run_main()
        self.assertEqual(self.sleep_calls, [])


class MainTopicTest(MainTestCase):
    def test_main_prints_only_cves_not_yet_seen(self):
        self.write_seen({"CVE-2026-1001": DEFAULT_PUBLISHED})
        self.responses[("tomcat", "10.1.30")] = nvd_response(
            [tomcat_item("CVE-2026-1001"), tomcat_item("CVE-2026-1002", score=7.5)]
        )
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        topics = one_topic_lines(out)
        self.assertEqual(len(topics), 1)
        self.assertEqual(topics[0]["body"], "tomcat 10.1.30 に影響する新しい CVE が1件。CVE-2026-1002（7.5）")
        self.assertEqual(topics[0]["priority"], 1)

    def test_main_all_known_prints_nothing_and_exits_0(self):
        self.write_seen({"CVE-2026-1001": DEFAULT_PUBLISHED})
        self.responses[("tomcat", "10.1.30")] = nvd_response([tomcat_item("CVE-2026-1001")])
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_main_topic_has_expected_keys_and_values(self):
        self.responses[("tomcat", "10.1.30")] = nvd_response([tomcat_item("CVE-2026-1001", score=9.8)])
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        _, out, _ = self.run_main()
        topic = one_topic_lines(out)[0]
        self.assertEqual(set(topic), TOPIC_KEYS)
        self.assertEqual(
            topic,
            {
                "kind": "vuln",
                "ref": TOMCAT_REF,
                "body": "tomcat 10.1.30 に影響する新しい CVE が1件。CVE-2026-1001（9.8）",
                "priority": 3,
                "expires_at": "2026-11-28T23:59:59+09:00",
            },
        )

    def test_main_prints_one_line_per_target_in_target_order(self):
        self.responses[("tomcat", "10.1.30")] = nvd_response([tomcat_item("CVE-2026-1001")])
        self.responses[("httpd", "2.4.58")] = nvd_response([tomcat_item("CVE-2026-2001", score=5.3)])
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        topics = one_topic_lines(out)
        self.assertEqual([topic["ref"] for topic in topics], [TOMCAT_REF, HTTPD_REF])
        self.assertEqual(topics[1]["priority"], 0)

    def test_main_target_without_new_cves_prints_no_line(self):
        self.write_seen({"CVE-2026-2001": DEFAULT_PUBLISHED})
        self.responses[("tomcat", "10.1.30")] = nvd_response([tomcat_item("CVE-2026-1001")])
        self.responses[("httpd", "2.4.58")] = nvd_response([tomcat_item("CVE-2026-2001")])
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        _, out, _ = self.run_main()
        self.assertEqual([topic["ref"] for topic in one_topic_lines(out)], [TOMCAT_REF])

    def test_main_cve_without_metrics_is_written_as_no_score(self):
        self.responses[("tomcat", "10.1.30")] = nvd_response([cve_item("CVE-2026-1001")])
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        _, out, _ = self.run_main()
        topic = one_topic_lines(out)[0]
        self.assertEqual(topic["body"], "tomcat 10.1.30 に影響する新しい CVE が1件。CVE-2026-1001（評価なし）")
        self.assertEqual(topic["priority"], 0)

    def test_main_log_names_each_target_by_label(self):
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        _, _, err = self.run_main()
        self.assertIn("apache:tomcat:10.1.30", err)
        self.assertIn("apache:httpd:2.4.58", err)

    def test_main_empty_vulnerabilities_prints_nothing_and_exits_0(self):
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(out, "")


class MainSeenFileTest(MainTestCase):
    def test_main_adds_new_cves_to_seen_file(self):
        self.write_seen({"CVE-2026-1001": DEFAULT_PUBLISHED})
        self.responses[("tomcat", "10.1.30")] = nvd_response(
            [tomcat_item("CVE-2026-1001"), tomcat_item("CVE-2026-1002", published="2026-11-21T00:00:00.000")]
        )
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        self.run_main()
        self.assertEqual(
            self.read_seen(),
            {"CVE-2026-1001": DEFAULT_PUBLISHED, "CVE-2026-1002": "2026-11-21T00:00:00.000"},
        )

    def test_main_prunes_records_published_before_period_start(self):
        self.write_seen({"CVE-2026-0001": OLD_PUBLISHED, "CVE-2026-0002": EDGE_PUBLISHED})
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        self.run_main()
        self.assertEqual(self.read_seen(), {"CVE-2026-0002": EDGE_PUBLISHED})

    def test_main_saves_seen_file_when_nothing_is_new(self):
        self.write_seen({"CVE-2026-0002": EDGE_PUBLISHED, "CVE-2026-0001": OLD_PUBLISHED})
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        self.run_main()
        self.assertEqual(self.read_seen(), {"CVE-2026-0002": EDGE_PUBLISHED})

    def test_main_broken_seen_file_is_treated_as_empty(self):
        self.seen_path.write_text("{broken", encoding="utf-8")
        self.responses[("tomcat", "10.1.30")] = nvd_response([tomcat_item("CVE-2026-1001")])
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        code, out, err = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(len(one_topic_lines(out)), 1)
        self.assertTrue(err.strip())
        self.assertEqual(self.read_seen(), {"CVE-2026-1001": DEFAULT_PUBLISHED})


class MainFailureTest(MainTestCase):
    def run_with_failing_tomcat(self, failure):
        self.responses[("tomcat", "10.1.30")] = failure
        self.responses[("httpd", "2.4.58")] = nvd_response([tomcat_item("CVE-2026-2001", score=7.5)])
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        return self.run_main()

    def test_main_os_error_skips_target_and_continues(self):
        code, out, err = self.run_with_failing_tomcat(OSError("connection reset"))
        self.assertEqual(code, 1)
        topics = one_topic_lines(out)
        self.assertEqual([topic["ref"] for topic in topics], [HTTPD_REF])
        self.assertTrue(err.strip())

    def test_main_value_error_skips_target_and_continues(self):
        code, out, err = self.run_with_failing_tomcat(ValueError("not json"))
        self.assertEqual(code, 1)
        self.assertEqual([topic["ref"] for topic in one_topic_lines(out)], [HTTPD_REF])
        self.assertTrue(err.strip())

    def test_main_malformed_response_is_value_error_and_skips_target(self):
        code, out, _ = self.run_with_failing_tomcat({"vulnerabilities": "not a list"})
        self.assertEqual(code, 1)
        self.assertEqual([topic["ref"] for topic in one_topic_lines(out)], [HTTPD_REF])

    def test_main_failed_target_cves_are_not_recorded(self):
        self.responses[("tomcat", "10.1.30")] = OSError("timeout")
        self.responses[("httpd", "2.4.58")] = nvd_response([tomcat_item("CVE-2026-2001", score=7.5)])
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        self.run_main()
        self.assertEqual(self.read_seen(), {"CVE-2026-2001": DEFAULT_PUBLISHED})

    def test_main_failed_target_keeps_existing_records(self):
        self.write_seen({"CVE-2026-0900": DEFAULT_PUBLISHED})
        self.responses[("tomcat", "10.1.30")] = OSError("timeout")
        self.write_env({"CVE_TARGETS": TOMCAT[0]})
        code, _, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(self.read_seen(), {"CVE-2026-0900": DEFAULT_PUBLISHED})

    def test_main_all_targets_failing_exits_1_with_empty_stdout(self):
        self.responses[("tomcat", "10.1.30")] = OSError("timeout")
        self.responses[("httpd", "2.4.58")] = ValueError("bad json")
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertTrue(err.strip())

    def test_main_failed_target_is_logged_by_label(self):
        code, _, err = self.run_with_failing_tomcat(OSError("timeout"))
        self.assertEqual(code, 1)
        self.assertIn("apache:tomcat:10.1.30", err)

    def test_main_failed_target_still_sleeps_before_next_request(self):
        self.responses[("tomcat", "10.1.30")] = OSError("timeout")
        self.write_env({"CVE_TARGETS": TWO_TARGETS})
        self.run_main()
        self.assertEqual(self.events, ["fetch", "sleep", "fetch"])


if __name__ == "__main__":
    unittest.main()
