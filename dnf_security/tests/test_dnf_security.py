"""dnf_security.py の関数単体テスト。subprocess.run は mock する。"""
import contextlib
import unittest
from datetime import datetime, timezone
from unittest import mock

from helpers import FakeDnf, JST, TOPIC_KEYS, row, dnf_json, expected_ref

import dnf_security

Advisory = dnf_security.Advisory
MAX_BODY = dnf_security.MAX_BODY
DNF_ARGS = dnf_security.DNF_ARGS
HEAD_IMPORTANT_1 = "セキュリティ更新が1件（Important 1）。"


def names_of(count, length, prefix="pkg"):
    """長さ length の互いに異なる ASCII 名を count 個作る（末尾に連番を入れる）。"""
    return [f"{prefix}{i:03d}".ljust(length, "x") for i in range(count)]


class RunDnfTest(unittest.TestCase):
    @contextlib.contextmanager
    def expect_runtime_error(self):
        # NotImplementedError は RuntimeError の子なので、スタブの未実装例外を成功扱いしないよう除外する。
        with self.assertRaises(RuntimeError) as cm:
            yield
        self.assertNotIsInstance(cm.exception, NotImplementedError)

    def run_with(self, stdout="[]", returncode=0, error=None):
        fake = FakeDnf(stdout=stdout, returncode=returncode, error=error)
        with mock.patch("dnf_security.subprocess.run", side_effect=fake):
            result = dnf_security.run_dnf()
        return result, fake

    def test_run_dnf_calls_subprocess_with_dnf_args_and_options(self):
        _, fake = self.run_with()
        self.assertEqual(len(fake.calls), 1)
        args, kwargs = fake.calls[0]
        self.assertEqual(args, DNF_ARGS)
        self.assertIs(kwargs.get("capture_output"), True)
        self.assertIs(kwargs.get("text"), True)
        self.assertEqual(kwargs.get("encoding"), "utf-8")
        self.assertEqual(kwargs.get("errors"), "replace")

    def test_run_dnf_returns_rows_as_list_of_dicts(self):
        rows = [
            row("FEDORA-2026-K1", "Critical", "kernel-6.1.0-1.fc43.x86_64"),
            row("FEDORA-2026-O1", "Important", "openssl-3.2.0-1.fc43.x86_64"),
        ]
        result, _ = self.run_with(stdout=dnf_json(rows))
        self.assertEqual(result, rows)

    def test_run_dnf_empty_list_returns_empty_list(self):
        result, _ = self.run_with(stdout="[]")
        self.assertEqual(result, [])

    def test_run_dnf_accepts_extra_keys(self):
        rows = [{"name": "A", "severity": "Low", "nevra": "foo-1-1.x86_64", "extra": 1}]
        result, _ = self.run_with(stdout=dnf_json(rows))
        self.assertEqual(result, rows)

    def test_run_dnf_oserror_raises_runtime_error(self):
        with self.expect_runtime_error():
            self.run_with(error=OSError("dnf not found"))

    def test_run_dnf_nonzero_returncode_raises_runtime_error(self):
        with self.expect_runtime_error():
            self.run_with(stdout=dnf_json([]), returncode=1)

    def test_run_dnf_invalid_json_raises_runtime_error(self):
        with self.expect_runtime_error():
            self.run_with(stdout="not json")

    def test_run_dnf_empty_stdout_raises_runtime_error(self):
        with self.expect_runtime_error():
            self.run_with(stdout="")

    def test_run_dnf_non_list_json_raises_runtime_error(self):
        for stdout in ['{}', 'null', '"text"', '1']:
            with self.subTest(stdout=stdout):
                with self.expect_runtime_error():
                    self.run_with(stdout=stdout)

    def test_run_dnf_non_dict_element_raises_runtime_error(self):
        for stdout in ['["x"]', "[null]", "[123]", "[[]]"]:
            with self.subTest(stdout=stdout):
                with self.expect_runtime_error():
                    self.run_with(stdout=stdout)

    def test_run_dnf_missing_required_key_raises_runtime_error(self):
        base = row("A", "Low", "foo-1-1.x86_64")
        for key in ("name", "severity", "nevra"):
            with self.subTest(missing=key):
                broken = dict(base)
                del broken[key]
                with self.expect_runtime_error():
                    self.run_with(stdout=dnf_json([broken]))

    def test_run_dnf_non_str_value_raises_runtime_error(self):
        base = row("A", "Low", "foo-1-1.x86_64")
        for key, value in (("name", 1), ("name", None), ("severity", None),
                           ("nevra", ["foo"]), ("nevra", 3)):
            with self.subTest(key=key, value=value):
                broken = dict(base, **{key: value})
                with self.expect_runtime_error():
                    self.run_with(stdout=dnf_json([broken]))


class PackageNameTest(unittest.TestCase):
    def test_package_name_strips_version_and_arch(self):
        self.assertEqual(dnf_security.package_name("abrt-addon-ccpp-2.17.9-1.fc43.x86_64"), "abrt-addon-ccpp")

    def test_package_name_single_word_name(self):
        self.assertEqual(dnf_security.package_name("curl-8.5.0-1.fc43.x86_64"), "curl")

    def test_package_name_keeps_hyphen_inside_name(self):
        self.assertEqual(dnf_security.package_name("perl-URI-5.30-1.fc43.noarch"), "perl-URI")

    def test_package_name_keeps_digits_in_name(self):
        self.assertEqual(dnf_security.package_name("python3-libs-3.12.0-1.fc43.x86_64"), "python3-libs")

    def test_package_name_with_epoch(self):
        self.assertEqual(dnf_security.package_name("foo-1:2.0-1.fc43.x86_64"), "foo")


class GroupAdvisoriesTest(unittest.TestCase):
    def test_group_advisories_empty_rows_returns_empty_list(self):
        self.assertEqual(dnf_security.group_advisories([]), [])

    def test_group_advisories_single_row(self):
        rows = [row("FEDORA-2026-O1", "Important", "openssl-3.2.0-1.fc43.x86_64")]
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [Advisory("FEDORA-2026-O1", "Important", "openssl")],
        )

    def test_group_advisories_merges_rows_with_same_name(self):
        rows = [
            row("FEDORA-2026-K1", "Critical", "kernel-core-6.1.0-1.fc43.x86_64"),
            row("FEDORA-2026-K1", "Critical", "kernel-6.1.0-1.fc43.x86_64"),
            row("FEDORA-2026-K1", "Critical", "kernel-devel-6.1.0-1.fc43.x86_64"),
        ]
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [Advisory("FEDORA-2026-K1", "Critical", "kernel")],
        )

    def test_group_advisories_package_is_shortest_even_if_last(self):
        rows = [
            row("FEDORA-2026-A", "Important", "abrt-addon-ccpp-2.17.9-1.fc43.x86_64"),
            row("FEDORA-2026-A", "Important", "abrt-2.17.9-1.fc43.x86_64"),
        ]
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [Advisory("FEDORA-2026-A", "Important", "abrt")],
        )

    def test_group_advisories_same_length_package_keeps_first_seen(self):
        rows = [
            row("FEDORA-2026-T", "Low", "foo-1-1.x86_64"),
            row("FEDORA-2026-T", "Low", "bar-1-1.x86_64"),
        ]
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [Advisory("FEDORA-2026-T", "Low", "foo")],
        )
        rows.reverse()
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [Advisory("FEDORA-2026-T", "Low", "bar")],
        )

    def test_group_advisories_severity_is_from_first_row(self):
        rows = [
            row("FEDORA-2026-S", "Important", "foo-1-1.x86_64"),
            row("FEDORA-2026-S", "Critical", "foo-libs-1-1.x86_64"),
        ]
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [Advisory("FEDORA-2026-S", "Important", "foo")],
        )

    def test_group_advisories_keeps_first_seen_order(self):
        rows = [
            row("FEDORA-2026-B", "Low", "bbb-1-1.x86_64"),
            row("FEDORA-2026-A", "Low", "aaa-1-1.x86_64"),
            row("FEDORA-2026-B", "Low", "bbb-libs-1-1.x86_64"),
        ]
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [Advisory("FEDORA-2026-B", "Low", "bbb"), Advisory("FEDORA-2026-A", "Low", "aaa")],
        )

    def test_group_advisories_different_names_with_same_package_stay_separate(self):
        rows = [
            row("FEDORA-2026-1", "Important", "kernel-6.1.0-1.fc43.x86_64"),
            row("FEDORA-2026-2", "Important", "kernel-6.1.1-1.fc43.x86_64"),
        ]
        self.assertEqual(
            dnf_security.group_advisories(rows),
            [
                Advisory("FEDORA-2026-1", "Important", "kernel"),
                Advisory("FEDORA-2026-2", "Important", "kernel"),
            ],
        )


class MakeBodyTest(unittest.TestCase):
    def test_make_body_critical_important_moderate_example(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Critical", "kernel"),
            Advisory("FEDORA-2026-2", "Important", "openssl"),
            Advisory("FEDORA-2026-3", "Important", "curl"),
            Advisory("FEDORA-2026-4", "Moderate", "perl-URI"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が4件（Critical 1、Important 2）。kernel、openssl、curl",
        )

    def test_make_body_important_only(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Important", "openssl"),
            Advisory("FEDORA-2026-2", "Important", "curl"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が2件（Important 2）。openssl、curl",
        )

    def test_make_body_critical_only(self):
        advisories = [Advisory("FEDORA-2026-1", "Critical", "kernel")]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が1件（Critical 1）。kernel",
        )

    def test_make_body_moderate_only_has_no_names(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Moderate", "perl-URI"),
            Advisory("FEDORA-2026-2", "Moderate", "bind"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が2件（Moderate 以下）。",
        )

    def test_make_body_low_and_other_severity_are_moderate_or_below(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Low", "foo"),
            Advisory("FEDORA-2026-2", "None", "bar"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が2件（Moderate 以下）。",
        )

    def test_make_body_single_moderate_or_below(self):
        advisories = [Advisory("FEDORA-2026-1", "Low", "foo")]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が1件（Moderate 以下）。",
        )

    def test_make_body_critical_names_come_before_important(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Important", "openssl"),
            Advisory("FEDORA-2026-2", "Critical", "kernel"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が2件（Critical 1、Important 1）。kernel、openssl",
        )

    def test_make_body_names_keep_first_seen_order_within_severity(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Important", "openssl"),
            Advisory("FEDORA-2026-2", "Important", "curl"),
            Advisory("FEDORA-2026-3", "Important", "bash"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が3件（Important 3）。openssl、curl、bash",
        )

    def test_make_body_duplicate_names_are_written_once(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Important", "kernel"),
            Advisory("FEDORA-2026-2", "Important", "kernel"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が2件（Important 2）。kernel",
        )

    def test_make_body_duplicate_name_across_critical_and_important_written_once(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Critical", "kernel"),
            Advisory("FEDORA-2026-2", "Important", "kernel"),
            Advisory("FEDORA-2026-3", "Important", "curl"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が3件（Critical 1、Important 2）。kernel、curl",
        )

    def test_make_body_moderate_package_is_not_named(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Critical", "kernel"),
            Advisory("FEDORA-2026-2", "Moderate", "perl-URI"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が2件（Critical 1）。kernel",
        )

    def test_make_body_exactly_max_body_is_not_truncated(self):
        name = "x" * (MAX_BODY - len(HEAD_IMPORTANT_1))
        body = dnf_security.make_body([Advisory("FEDORA-2026-1", "Important", name)])
        self.assertEqual(len(body), MAX_BODY)
        self.assertEqual(body, HEAD_IMPORTANT_1 + name)

    def test_make_body_one_char_over_max_body_gives_hoka_only(self):
        name = "x" * (MAX_BODY - len(HEAD_IMPORTANT_1) + 1)
        body = dnf_security.make_body([Advisory("FEDORA-2026-1", "Important", name)])
        self.assertEqual(body, HEAD_IMPORTANT_1 + "ほか1件")
        self.assertLessEqual(len(body), MAX_BODY)

    def test_make_body_first_name_too_long_gives_hoka_without_leading_space(self):
        long_name = "x" * (MAX_BODY - len(HEAD_IMPORTANT_1) + 1)
        advisories = [
            Advisory("FEDORA-2026-1", "Important", long_name),
            Advisory("FEDORA-2026-2", "Important", "curl"),
        ]
        body = dnf_security.make_body(advisories)
        self.assertEqual(body, "セキュリティ更新が2件（Important 2）。ほか2件")

    def test_make_body_truncation_uses_leading_prefix_only(self):
        # 先頭が収まらなければ k=0。後ろに短い名前があっても飛ばして入れない。
        advisories = [
            Advisory("FEDORA-2026-1", "Important", "y" * 200),
            Advisory("FEDORA-2026-2", "Important", "curl"),
            Advisory("FEDORA-2026-3", "Important", "bash"),
        ]
        self.assertEqual(
            dnf_security.make_body(advisories),
            "セキュリティ更新が3件（Important 3）。ほか3件",
        )

    def test_make_body_truncates_with_hoka_suffix_at_max_k(self):
        # 名前は 26 文字 × 30 個。収まるのは先頭 6 個（body 194 文字）。7 個だと 221 文字で超える。
        names = names_of(30, 26)
        advisories = [Advisory(f"FEDORA-2026-{i}", "Important", n) for i, n in enumerate(names)]
        head = "セキュリティ更新が30件（Important 30）。"
        k = 6
        expected = head + "、".join(names[:k]) + " ほか24件"
        self.assertEqual(len(expected), 194)
        self.assertGreater(len(head + "、".join(names[:k + 1]) + " ほか23件"), MAX_BODY)
        body = dnf_security.make_body(advisories)
        self.assertEqual(body, expected)
        self.assertLessEqual(len(body), MAX_BODY)

    def test_make_body_one_name_around_limit_switches_at_exact_length(self):
        for length in range(MAX_BODY - len(HEAD_IMPORTANT_1) - 2, MAX_BODY - len(HEAD_IMPORTANT_1) + 3):
            with self.subTest(length=length):
                body = dnf_security.make_body([Advisory("FEDORA-2026-1", "Important", "a" * length)])
                self.assertLessEqual(len(body), MAX_BODY)
                if length <= MAX_BODY - len(HEAD_IMPORTANT_1):
                    self.assertEqual(body, HEAD_IMPORTANT_1 + "a" * length)
                else:
                    self.assertEqual(body, HEAD_IMPORTANT_1 + "ほか1件")

    def test_make_body_truncation_puts_criticals_first(self):
        names = names_of(30, 26)
        advisories = [Advisory(f"FEDORA-2026-I{i}", "Important", n) for i, n in enumerate(names)]
        advisories.insert(0, Advisory("FEDORA-2026-C", "Critical", "zcrit-kernel"))
        body = dnf_security.make_body(advisories)
        self.assertLessEqual(len(body), MAX_BODY)
        self.assertTrue(body.startswith("セキュリティ更新が31件（Critical 1、Important 30）。zcrit-kernel、"))
        self.assertNotIn(names[-1], body)


class MakeRefTest(unittest.TestCase):
    def test_make_ref_format_prefix_and_12_hex_chars(self):
        ref = dnf_security.make_ref([Advisory("FEDORA-2026-1", "Important", "openssl")])
        self.assertRegex(ref, r"^dnf_security:[0-9a-f]{12}$")
        self.assertEqual(len(ref), len("dnf_security:") + 12)

    def test_make_ref_matches_sha1_of_sorted_joined_names(self):
        advisories = [
            Advisory("FEDORA-2026-B", "Important", "openssl"),
            Advisory("FEDORA-2026-A", "Critical", "kernel"),
        ]
        self.assertEqual(dnf_security.make_ref(advisories), expected_ref(["FEDORA-2026-A", "FEDORA-2026-B"]))

    def test_make_ref_single_advisory(self):
        advisories = [Advisory("FEDORA-2026-1", "Important", "openssl")]
        self.assertEqual(dnf_security.make_ref(advisories), expected_ref(["FEDORA-2026-1"]))

    def test_make_ref_is_independent_of_order(self):
        a = [
            Advisory("FEDORA-2026-1", "Critical", "kernel"),
            Advisory("FEDORA-2026-2", "Important", "openssl"),
            Advisory("FEDORA-2026-3", "Moderate", "curl"),
        ]
        b = list(reversed(a))
        self.assertEqual(dnf_security.make_ref(a), dnf_security.make_ref(b))

    def test_make_ref_differs_for_different_name_sets(self):
        base = [Advisory("FEDORA-2026-1", "Important", "openssl")]
        more = base + [Advisory("FEDORA-2026-2", "Important", "openssl")]
        other = [Advisory("FEDORA-2026-9", "Important", "openssl")]
        self.assertNotEqual(dnf_security.make_ref(base), dnf_security.make_ref(more))
        self.assertNotEqual(dnf_security.make_ref(base), dnf_security.make_ref(other))

    def test_make_ref_separator_prevents_concatenation_collision(self):
        ab_c = [Advisory("ab", "Low", "x"), Advisory("c", "Low", "x")]
        a_bc = [Advisory("a", "Low", "x"), Advisory("bc", "Low", "x")]
        self.assertNotEqual(dnf_security.make_ref(ab_c), dnf_security.make_ref(a_bc))

    def test_make_ref_ignores_severity_and_package(self):
        a = [Advisory("FEDORA-2026-1", "Critical", "kernel")]
        b = [Advisory("FEDORA-2026-1", "Low", "kernel-core")]
        self.assertEqual(dnf_security.make_ref(a), dnf_security.make_ref(b))


class MakeTopicTest(unittest.TestCase):
    def test_make_topic_has_exactly_the_five_keys(self):
        topic = dnf_security.make_topic("本文", 1, "dnf_security:abcdef012345", datetime(2026, 11, 27, 9, 0, tzinfo=JST))
        self.assertEqual(set(topic), TOPIC_KEYS)

    def test_make_topic_passes_values_through(self):
        topic = dnf_security.make_topic("本文", 3, "dnf_security:abcdef012345", datetime(2026, 11, 27, 9, 0, tzinfo=JST))
        self.assertEqual(topic["kind"], dnf_security.KIND)
        self.assertEqual(topic["kind"], "vuln")
        self.assertEqual(topic["body"], "本文")
        self.assertEqual(topic["priority"], 3)
        self.assertEqual(topic["ref"], "dnf_security:abcdef012345")

    def test_make_topic_expires_at_is_end_of_same_day_with_offset(self):
        now = datetime(2026, 11, 27, 15, 30, 12, tzinfo=JST)
        topic = dnf_security.make_topic("本文", 0, "dnf_security:abcdef012345", now)
        self.assertEqual(topic["expires_at"], "2026-11-27T23:59:59+09:00")

    def test_make_topic_expires_at_at_midnight_is_same_day(self):
        now = datetime(2026, 11, 27, 0, 0, 0, tzinfo=JST)
        topic = dnf_security.make_topic("本文", 0, "dnf_security:abcdef012345", now)
        self.assertEqual(topic["expires_at"], "2026-11-27T23:59:59+09:00")

    def test_make_topic_expires_at_just_before_midnight_is_same_day(self):
        now = datetime(2026, 11, 27, 23, 59, 59, 999999, tzinfo=JST)
        topic = dnf_security.make_topic("本文", 0, "dnf_security:abcdef012345", now)
        self.assertEqual(topic["expires_at"], "2026-11-27T23:59:59+09:00")

    def test_make_topic_expires_at_uses_given_timezone(self):
        utc = timezone.utc
        now = datetime(2026, 11, 27, 3, 0, 0, tzinfo=utc)
        topic = dnf_security.make_topic("本文", 0, "dnf_security:abcdef012345", now)
        self.assertEqual(topic["expires_at"], "2026-11-27T23:59:59+00:00")

    def test_make_topic_expires_at_year_end(self):
        now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=JST)
        topic = dnf_security.make_topic("本文", 0, "dnf_security:abcdef012345", now)
        self.assertEqual(topic["expires_at"], "2026-12-31T23:59:59+09:00")


class PriorityTest(unittest.TestCase):
    def test_priority_critical_is_3(self):
        advisories = [Advisory("FEDORA-2026-1", "Critical", "kernel")]
        self.assertEqual(dnf_security.priority(advisories), 3)

    def test_priority_critical_wins_over_important(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Important", "openssl"),
            Advisory("FEDORA-2026-2", "Critical", "kernel"),
        ]
        self.assertEqual(dnf_security.priority(advisories), 3)

    def test_priority_important_is_1(self):
        advisories = [Advisory("FEDORA-2026-1", "Important", "openssl")]
        self.assertEqual(dnf_security.priority(advisories), 1)

    def test_priority_important_with_moderate_is_1(self):
        advisories = [
            Advisory("FEDORA-2026-1", "Moderate", "perl-URI"),
            Advisory("FEDORA-2026-2", "Important", "openssl"),
        ]
        self.assertEqual(dnf_security.priority(advisories), 1)

    def test_priority_moderate_low_and_other_are_0(self):
        for severity in ("Moderate", "Low", "None", ""):
            with self.subTest(severity=severity):
                advisories = [Advisory("FEDORA-2026-1", severity, "foo")]
                self.assertEqual(dnf_security.priority(advisories), 0)

    def test_priority_empty_list_is_0(self):
        self.assertEqual(dnf_security.priority([]), 0)


if __name__ == "__main__":
    unittest.main()
