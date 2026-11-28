"""tests 配下で共有するヘルパー。"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cve_watch  # noqa: E402

JST = timezone(timedelta(hours=9))
UTC = timezone.utc
NOW_UTC = datetime(2026, 11, 27, 16, 0, 0, tzinfo=UTC)
LOCAL_NOW = NOW_UTC.astimezone(JST)
TOPIC_KEYS = {"kind", "ref", "body", "priority", "expires_at"}
DEFAULT_PUBLISHED = "2026-11-20T10:00:00.000"
CVSS_VERSIONS = {
    "cvssMetricV40": "4.0",
    "cvssMetricV31": "3.1",
    "cvssMetricV30": "3.0",
    "cvssMetricV2": "2.0",
}


def cvss_entry(kind, score, kind_type="Primary"):
    """metrics の1種類分（{種類: [エントリ]}）を作る。"""
    entry = {
        "source": "nvd@nist.gov",
        "type": kind_type,
        "cvssData": {
            "version": CVSS_VERSIONS[kind],
            "baseScore": score,
            "baseSeverity": "HIGH",
        },
    }
    return {kind: [entry]}


def cve_item(cve_id, published=DEFAULT_PUBLISHED, metrics=None):
    """NVD 応答の vulnerabilities の1要素。metrics が None なら metrics キーを作らない。"""
    cve = {
        "id": cve_id,
        "published": published,
        "lastModified": published,
        "vulnStatus": "Analyzed",
        "descriptions": [{"lang": "en", "value": "test description"}],
    }
    if metrics is not None:
        cve["metrics"] = metrics
    return {"cve": cve}


def nvd_response(items):
    """NVD 応答（fetch_json が返す dict）。items は cve_item の list。"""
    return {
        "resultsPerPage": len(items),
        "startIndex": 0,
        "totalResults": len(items),
        "format": "NVD_CVE",
        "version": "2.0",
        "timestamp": "2026-11-27T16:00:00.000",
        "vulnerabilities": list(items),
    }


def cve(cve_id, score, published=DEFAULT_PUBLISHED):
    """cve_watch.Cve を短く作る。"""
    return cve_watch.Cve(cve_id, published, score)


class FixedDatetime(datetime):
    """datetime.now を固定する。now(UTC 指定) は NOW_UTC、引数なしは LOCAL_NOW を返す。"""

    @classmethod
    def now(cls, tz=None):
        return NOW_UTC if tz is not None else LOCAL_NOW


def header_value(request, name):
    """urllib.request.Request のヘッダを大文字小文字を無視して引く。無ければ None。"""
    wanted = name.lower()
    for key, value in request.header_items():
        if key.lower() == wanted:
            return value
    return None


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
    """SCRIPT_DIR を一時ディレクトリへ、datetime.now を固定し、fetch_json / time.sleep を差し替えて main を実行する基底クラス。

    responses は NVD 問い合わせの結果を (製品, 版) で引く dict。値は応答 dict か送出する例外。
    未登録の (製品, 版) は CVE の無い応答を返す。
    """

    def setUp(self):
        tmp = self._tmp_dir()
        self.script_dir = tmp
        self.env_path = tmp / ".env"
        self.seen_path = tmp / "seen.json"

        script_dir_patch = mock.patch.object(cve_watch, "SCRIPT_DIR", tmp)
        script_dir_patch.start()
        self.addCleanup(script_dir_patch.stop)

        datetime_patch = mock.patch.object(cve_watch, "datetime", FixedDatetime)
        datetime_patch.start()
        self.addCleanup(datetime_patch.stop)

        env_patch = mock.patch.dict("os.environ")
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for key in cve_watch.CONFIG_KEYS:
            os.environ.pop(key, None)

        self.events = []
        self.responses = {}
        self.fetch_calls = []
        self.sleep_calls = []

        fetch_patch = mock.patch.object(cve_watch, "fetch_json", new=self._fake_fetch)
        fetch_patch.start()
        self.addCleanup(fetch_patch.stop)

        sleep_patch = mock.patch.object(cve_watch.time, "sleep", side_effect=self._fake_sleep)
        sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

    def _tmp_dir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_env(self, values):
        text = "".join(f"{key}={value}\n" for key, value in values.items())
        self.env_path.write_text(text, encoding="utf-8")

    def write_seen(self, seen):
        self.seen_path.write_text(json.dumps(seen), encoding="utf-8")

    def read_seen(self):
        return json.loads(self.seen_path.read_text(encoding="utf-8"))

    def _fake_fetch(self, url, api_key, timeout):
        self.events.append("fetch")
        self.fetch_calls.append({"url": url, "api_key": api_key, "timeout": timeout})
        product, version = _product_version(url)
        result = self.responses.get((product, version), nvd_response([]))
        if isinstance(result, BaseException):
            raise result
        return result

    def _fake_sleep(self, seconds):
        self.events.append("sleep")
        self.sleep_calls.append(seconds)

    def run_main(self):
        """main を実行し (終了コード, stdout, stderr) を返す。

        終了は sys.exit による SystemExit と、正常 return のどちらも受け付ける。
        """
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                returned = cve_watch.main()
            except SystemExit as e:
                code = 0 if e.code is None else e.code
            else:
                code = 0 if returned is None else returned
        return code, out.getvalue(), err.getvalue()


def _product_version(url):
    """問い合わせ URL の virtualMatchString から製品、versionStart から版を取り出す。"""
    query = parse_qs(urlsplit(url).query)
    product = query["virtualMatchString"][0].split(":")[4]
    return product, query["versionStart"][0]


def one_topic_lines(stdout):
    """stdout の各行を JSON として読み、dict のリストを返す。末尾は改行で終わること。"""
    if stdout == "":
        return []
    assert stdout.endswith("\n"), stdout
    return [json.loads(line) for line in stdout.split("\n")[:-1]]
