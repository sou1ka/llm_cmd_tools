"""tests 配下で共有するヘルパー。"""
import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import quake_info  # noqa: E402

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 19, 9, 0, 0, tzinfo=JST)
TOPIC_KEYS = {"kind", "ref", "body", "priority", "expires_at"}
API_URL = "https://api.p2pquake.net/v2/jma/quake"

# 2026/11/19 02:36 ごろの地震（実データから必要な項目だけ抜粋。県ごとの最大震度に圧縮）
REAL_DETAIL_1119 = {
    "earthquake": {
        "time": "2026/11/19 02:36:00",
        "maxScale": 30,
        "domesticTsunami": "None",
        "hypocenter": {"name": "熊本県天草・芦北地方", "magnitude": 3.7, "depth": 10},
    },
    "issue": {"type": "DetailScale", "time": "2026/11/19 02:39:36"},
    "points": [
        {"pref": "熊本県", "scale": 30},
        {"pref": "鹿児島県", "scale": 20},
        {"pref": "長崎県", "scale": 10},
        {"pref": "宮崎県", "scale": 10},
    ],
}
REAL_SCALEPROMPT_1119 = {
    "earthquake": {
        "time": "2026/11/19 02:36:00",
        "maxScale": 30,
        "domesticTsunami": "Checking",
        "hypocenter": {"name": "", "magnitude": -1, "depth": -1},
    },
    "issue": {"type": "ScalePrompt", "time": "2026/11/19 02:40:29"},
    "points": [{"pref": "熊本県", "scale": 30}],
}


def settings(min_scale=None, prefs=(), local_min_scale=None, ttl=timedelta(hours=12), timeout=30.0):
    """quake_info.Settings を短く作る。"""
    return quake_info.Settings(min_scale, tuple(prefs), local_min_scale, ttl, timeout)


def quake_report(
    eq_time="2026/11/26 07:31:00",
    issue_type="DetailScale",
    issue_time="2026/11/26 07:36:07",
    max_scale=30,
    magnitude=4,
    depth=0,
    name="熊本県天草・芦北地方",
    tsunami="None",
    points=(("熊本県", 30),),
):
    """API の応答 1 件（発表）を作る。points は (都道府県, 震度) の並び。"""
    return {
        "earthquake": {
            "time": eq_time,
            "maxScale": max_scale,
            "domesticTsunami": tsunami,
            "hypocenter": {"name": name, "magnitude": magnitude, "depth": depth},
        },
        "issue": {"type": issue_type, "time": issue_time},
        "points": [{"pref": pref, "scale": scale} for pref, scale in points],
    }


def without(report, *path):
    """深いコピーから path（キーの並び）を消した dict を返す。"""
    copied = copy.deepcopy(report)
    target = copied
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return copied


class FixedDatetime(datetime):
    """datetime.now を固定する。now(tz) は NOW を tz に変換した値を返す。"""

    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW


class FakeResponse:
    """urlopen の戻り値の代役（with 文でも直接 read() でも使える）。"""

    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self, *args):
        return self.body


class MainTestCase(unittest.TestCase):
    """SCRIPT_DIR を一時ディレクトリへ、datetime.now を固定し、urlopen を差し替えて main を実行する基底クラス。

    set_api で API 応答（発表の list）を、set_raw で任意の本文を、set_error で送出する例外を決める。
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.script_dir = Path(tmp.name)
        self.env_path = self.script_dir / ".env"
        self.response_body = b"[]"
        self.response_error = None

        self._start(mock.patch.object(quake_info, "SCRIPT_DIR", self.script_dir))
        self._start(mock.patch.object(quake_info, "datetime", FixedDatetime))
        self._start(mock.patch.dict(os.environ))
        for key in quake_info.CONFIG_KEYS:
            os.environ.pop(key, None)
        self.urlopen = self._start(mock.patch.object(urllib.request, "urlopen", side_effect=self._fake_urlopen))

    def _start(self, patcher):
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def write_env(self, values):
        text = "".join(f"{key}={value}\n" for key, value in values.items())
        self.env_path.write_text(text, encoding="utf-8")

    def set_api(self, reports):
        self.response_body = json.dumps(reports, ensure_ascii=False).encode("utf-8")

    def set_raw(self, text):
        self.response_body = text.encode("utf-8")

    def set_error(self, error):
        self.response_error = error

    def _fake_urlopen(self, request, *args, **kwargs):
        if self.response_error is not None:
            raise self.response_error
        return FakeResponse(self.response_body)

    def requested_url(self):
        """urlopen に渡された URL（Request なら full_url）。"""
        request = self.urlopen.call_args.args[0]
        return request.full_url if isinstance(request, urllib.request.Request) else request

    def run_main(self):
        """main を実行し (終了コード, stdout, stderr) を返す。

        終了は sys.exit による SystemExit と、正常 return のどちらも受け付ける。
        """
        out = StringIO()
        err = StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                returned = quake_info.main()
            except SystemExit as e:
                code = 0 if e.code is None else e.code
            else:
                code = 0 if returned is None else returned
        return code, out.getvalue(), err.getvalue()


def one_topic_lines(stdout):
    """stdout の各行を JSON として読み、dict のリストを返す。末尾は改行で終わること。"""
    if stdout == "":
        return []
    assert stdout.endswith("\n"), stdout
    return [json.loads(line) for line in stdout.split("\n")[:-1]]
