"""tests 配下で共有するヘルパー。"""
import hashlib
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dnf_security  # noqa: E402

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 27, 15, 30, 0, tzinfo=JST)
EXPIRES_AT = "2026-11-27T23:59:59+09:00"
TOPIC_KEYS = {"kind", "ref", "body", "priority", "expires_at"}


def row(name, severity, nevra):
    """dnf updateinfo list --json の1行相当（実際の出力と同じキーを持つ）。"""
    return {
        "name": name,
        "type": "security",
        "severity": severity,
        "nevra": nevra,
        "buildtime": "2026-08-07 01:36:33",
    }


def dnf_json(rows):
    return json.dumps(rows, ensure_ascii=False)


def expected_ref(names):
    """make_ref の仕様どおりの期待値（勧告番号を並べ替えて "," で連結し sha1 の先頭12文字）。"""
    digest = hashlib.sha1(",".join(sorted(names)).encode("utf-8")).hexdigest()
    return "dnf_security:" + digest[:12]


class FakeDnf:
    """subprocess.run の代役。

    stdout / returncode を持つ CompletedProcess を返す。error があれば送出する。
    呼び出しは self.calls に (引数の list, kwargs) として残す。
    """

    def __init__(self, stdout="[]", returncode=0, error=None):
        self.stdout = stdout
        self.returncode = returncode
        self.error = error
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(args, self.returncode, stdout=self.stdout, stderr="")


class MainTestCase(unittest.TestCase):
    """datetime.now を NOW に固定し、subprocess.run を差し替えて main を実行する基底クラス。"""

    def setUp(self):
        patcher = mock.patch.object(dnf_security, "datetime")
        fake_datetime = patcher.start()
        fake_datetime.now.return_value.astimezone.return_value = NOW
        self.addCleanup(patcher.stop)

    def run_main(self, runner):
        """main を実行し (終了コード, stdout, stderr) を返す。

        終了は sys.exit による SystemExit と、正常 return のどちらも受け付ける。
        """
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch("dnf_security.subprocess.run", side_effect=runner):
            try:
                returned = dnf_security.main()
            except SystemExit as e:
                code = 0 if e.code is None else e.code
            else:
                code = 0 if returned is None else returned
        return code, out.getvalue(), err.getvalue()
