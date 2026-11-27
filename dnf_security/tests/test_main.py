"""dnf_security.main() の結合テスト。subprocess.run は FakeDnf で差し替え、datetime.now は固定する。"""
import json
import unittest

from helpers import EXPIRES_AT, FakeDnf, MainTestCase, TOPIC_KEYS, dnf_json, expected_ref, row

import dnf_security

DNF_ARGS = dnf_security.DNF_ARGS
MAX_BODY = dnf_security.MAX_BODY

SAMPLE_ROWS = [
    row("FEDORA-2026-K1", "Critical", "kernel-core-6.1.0-1.fc43.x86_64"),
    row("FEDORA-2026-K1", "Critical", "kernel-6.1.0-1.fc43.x86_64"),
    row("FEDORA-2026-K1", "Critical", "kernel-devel-6.1.0-1.fc43.x86_64"),
    row("FEDORA-2026-O1", "Important", "openssl-3.2.0-1.fc43.x86_64"),
    row("FEDORA-2026-C1", "Important", "curl-8.5.0-1.fc43.x86_64"),
    row("FEDORA-2026-P1", "Moderate", "perl-URI-5.30-1.fc43.noarch"),
]
SAMPLE_BODY = "セキュリティ更新が4件（Critical 1、Important 2）。kernel、openssl、curl"
SAMPLE_REF = expected_ref(["FEDORA-2026-K1", "FEDORA-2026-O1", "FEDORA-2026-C1", "FEDORA-2026-P1"])


def one_line_topic(stdout):
    """stdout がちょうど1行の JSON であることを確かめ、その dict を返す。"""
    lines = stdout.split("\n")
    assert stdout.endswith("\n"), stdout
    assert len(lines) == 2 and lines[1] == "", lines
    return json.loads(lines[0])


class MainErrorTest(MainTestCase):
    def assert_error_exit(self, runner):
        code, out, err = self.run_main(runner)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertTrue(err.strip(), "stderr にログが出ているはず")

    def test_main_oserror_exits_1_with_empty_stdout(self):
        self.assert_error_exit(FakeDnf(error=OSError("dnf not found")))

    def test_main_nonzero_returncode_exits_1_with_empty_stdout(self):
        self.assert_error_exit(FakeDnf(stdout=dnf_json(SAMPLE_ROWS), returncode=1))

    def test_main_invalid_json_exits_1_with_empty_stdout(self):
        self.assert_error_exit(FakeDnf(stdout="not json"))

    def test_main_non_list_json_exits_1_with_empty_stdout(self):
        self.assert_error_exit(FakeDnf(stdout='{"name": "x"}'))

    def test_main_row_missing_key_exits_1_with_empty_stdout(self):
        broken = dict(SAMPLE_ROWS[0])
        del broken["severity"]
        self.assert_error_exit(FakeDnf(stdout=dnf_json([broken])))


class MainNoAdvisoryTest(MainTestCase):
    def test_main_empty_list_prints_nothing_and_exits_0(self):
        runner = FakeDnf(stdout="[]")
        code, out, _ = self.run_main(runner)
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_main_empty_list_calls_dnf_once_with_dnf_args(self):
        runner = FakeDnf(stdout="[]")
        self.run_main(runner)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0][0], DNF_ARGS)


class MainNormalTest(MainTestCase):
    def test_main_prints_exactly_one_json_line(self):
        code, out, _ = self.run_main(FakeDnf(stdout=dnf_json(SAMPLE_ROWS)))
        self.assertEqual(code, 0)
        self.assertTrue(out.endswith("\n"))
        self.assertEqual(out.count("\n"), 1)
        one_line_topic(out)

    def test_main_topic_has_expected_keys_and_kind(self):
        _, out, _ = self.run_main(FakeDnf(stdout=dnf_json(SAMPLE_ROWS)))
        topic = one_line_topic(out)
        self.assertEqual(set(topic), TOPIC_KEYS)
        self.assertEqual(topic["kind"], "vuln")

    def test_main_topic_values_match_sample(self):
        _, out, _ = self.run_main(FakeDnf(stdout=dnf_json(SAMPLE_ROWS)))
        topic = one_line_topic(out)
        self.assertEqual(topic["body"], SAMPLE_BODY)
        self.assertEqual(topic["priority"], 3)
        self.assertEqual(topic["ref"], SAMPLE_REF)
        self.assertEqual(topic["expires_at"], EXPIRES_AT)

    def test_main_important_only_priority_1(self):
        rows = [
            row("FEDORA-2026-O1", "Important", "openssl-3.2.0-1.fc43.x86_64"),
            row("FEDORA-2026-C1", "Important", "curl-8.5.0-1.fc43.x86_64"),
        ]
        _, out, _ = self.run_main(FakeDnf(stdout=dnf_json(rows)))
        topic = one_line_topic(out)
        self.assertEqual(topic["priority"], 1)
        self.assertEqual(topic["body"], "セキュリティ更新が2件（Important 2）。openssl、curl")
        self.assertEqual(topic["ref"], expected_ref(["FEDORA-2026-O1", "FEDORA-2026-C1"]))

    def test_main_moderate_only_priority_0_and_exit_0(self):
        rows = [
            row("FEDORA-2026-P1", "Moderate", "perl-URI-5.30-1.fc43.noarch"),
            row("FEDORA-2026-P2", "Low", "bind-9.18.0-1.fc43.x86_64"),
        ]
        code, out, _ = self.run_main(FakeDnf(stdout=dnf_json(rows)))
        self.assertEqual(code, 0)
        topic = one_line_topic(out)
        self.assertEqual(topic["priority"], 0)
        self.assertEqual(topic["body"], "セキュリティ更新が2件（Moderate 以下）。")
        self.assertEqual(topic["ref"], expected_ref(["FEDORA-2026-P1", "FEDORA-2026-P2"]))

    def test_main_writes_japanese_without_unicode_escapes(self):
        _, out, _ = self.run_main(FakeDnf(stdout=dnf_json(SAMPLE_ROWS)))
        self.assertIn("セキュリティ更新", out)
        self.assertNotIn("\\u", out)

    def test_main_merges_duplicate_advisory_rows_into_one_name(self):
        _, out, _ = self.run_main(FakeDnf(stdout=dnf_json(SAMPLE_ROWS)))
        topic = one_line_topic(out)
        self.assertEqual(topic["body"].count("kernel"), 1)

    def test_main_long_body_is_truncated_within_max_body(self):
        rows = [
            row(f"FEDORA-2026-{i:03d}", "Important", f"pkg{i:03d}" + "x" * 20 + "-1.0-1.fc43.x86_64")
            for i in range(30)
        ]
        code, out, _ = self.run_main(FakeDnf(stdout=dnf_json(rows)))
        self.assertEqual(code, 0)
        topic = one_line_topic(out)
        self.assertLessEqual(len(topic["body"]), MAX_BODY)
        self.assertTrue(topic["body"].startswith("セキュリティ更新が30件（Important 30）。pkg000"))
        self.assertIn(" ほか24件", topic["body"])
        self.assertEqual(topic["priority"], 1)


if __name__ == "__main__":
    unittest.main()
