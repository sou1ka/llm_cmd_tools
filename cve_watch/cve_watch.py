#!/usr/bin/env python3
"""rag-server の定期ジョブ: NVD で指定した製品・版に影響する新しい CVE を話題にする。"""
import json
import os
import sys
import time
import urllib.request
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_KEYS = ("CVE_TARGETS", "CVE_DAYS", "NVD_API_KEY", "CVE_TIMEOUT")
DEFAULTS = {"CVE_DAYS": "30", "CVE_TIMEOUT": "30"}
MAX_DAYS = 120
KIND = "vuln"
NVD_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
NVD_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.000"
REQUEST_INTERVAL = 6  # キー無しの制限（30秒に5回）に合わせた問い合わせの間隔（秒）
MAX_BODY = 200
METRIC_KEYS = ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2")
Target = namedtuple("Target", "vendor product version")
Cve = namedtuple("Cve", "id published score")


def log(message):
    print(message, file=sys.stderr)


def load_config(env_path):
    """.env を読み、同名の環境変数（空文字は未設定扱い）で上書きした dict を返す。"""
    config = {}
    env_path = Path(env_path)
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            config[key.strip()] = value.strip()
    for key in CONFIG_KEYS:
        if os.environ.get(key):
            config[key] = os.environ[key]
    return config


def parse_targets(text):
    """カンマ区切りの "vendor:product:version" → Target のリスト。
    各部分は前後の空白を除き小文字化する。空要素は飛ばし、重複は除く（順序維持）。
    ":" で3つに分かれない・空の部分がある・version の最後の部分（"." 区切り）が数字でない要素は ValueError。
    version は系列として扱う（"21" は 21 以上 22 未満。version_end を参照）。"""
    targets = []
    for item in text.split(","):
        if not item.strip():
            continue
        parts = [part.strip().lower() for part in item.split(":")]
        if len(parts) != 3 or not all(parts) or not parts[2].rsplit(".", 1)[-1].isdigit():
            raise ValueError(f"invalid target: {item.strip()}")
        targets.append(Target(*parts))
    return list(dict.fromkeys(targets))


def parse_settings(config):
    """既定値を補って (days int, timeout float, api_key str | None) を返す。
    days は 1〜MAX_DAYS の整数、timeout は 0 より大きい数（nan 不可）。違えば ValueError。
    NVD_API_KEY が無い・空なら api_key は None。"""
    days = int(config.get("CVE_DAYS") or DEFAULTS["CVE_DAYS"])
    timeout = float(config.get("CVE_TIMEOUT") or DEFAULTS["CVE_TIMEOUT"])
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"CVE_DAYS must be 1..{MAX_DAYS}: {days}")
    if not timeout > 0:  # nan も弾く
        raise ValueError(f"CVE_TIMEOUT must be > 0: {timeout}")
    return days, timeout, config.get("NVD_API_KEY") or None


def label(target):
    """ログ用の "vendor:product:version"。"""
    return ":".join(target)


def version_end(version):
    """系列の上限（含まない）。最後の部分（"." 区切り）に1を足す。
    "21" → "22"、"10.1" → "10.2"、"10.1.30" → "10.1.31"、"1.8" → "1.9"、"8.9" → "8.10"。"""
    head, _, last = version.rpartition(".")
    return f"{head}.{int(last) + 1}" if head else str(int(last) + 1)


def query_url(target, start, end):
    """NVD の問い合わせ URL。start / end は UTC の datetime（NVD_TIME_FORMAT で書く）。
    f"{NVD_URL}?virtualMatchString={match}&versionStart={version}&versionStartType=including"
    f"&versionEnd={version_end(version)}&versionEndType=excluding&pubStartDate={start}&pubEndDate={end}"
    match は urllib.parse.quote(f"cpe:2.3:a:{vendor}:{product}", safe=":")、version も quote する。"""
    match = quote(f"cpe:2.3:a:{target.vendor}:{target.product}", safe=":")
    version = quote(target.version)
    return (f"{NVD_URL}?virtualMatchString={match}&versionStart={version}&versionStartType=including"
            f"&versionEnd={quote(version_end(target.version))}&versionEndType=excluding"
            f"&pubStartDate={start.strftime(NVD_TIME_FORMAT)}&pubEndDate={end.strftime(NVD_TIME_FORMAT)}")


def fetch_json(url, api_key, timeout):
    """GET して JSON を dict で返す。api_key があれば "apiKey" ヘッダに付ける。
    接続・HTTP の失敗は OSError（urllib の例外）、JSON として読めなければ ValueError をそのまま送出する。"""
    headers = {"apiKey": api_key} if api_key else {}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8"))


def cve_score(metrics):
    """metrics（NVD の cve.metrics）から点数（float）を返す。無ければ None。
    METRIC_KEYS の順に探し、最初に見つかった種類の中で type が "Primary" のもの、無ければ先頭の
    cvssData.baseScore を使う。"""
    for key in METRIC_KEYS:
        entries = metrics.get(key) or []
        if entries:
            entry = next((e for e in entries if e.get("type") == "Primary"), entries[0])
            return float(entry["cvssData"]["baseScore"])
    return None


def parse_cves(data):
    """NVD の応答 dict から Cve のリストを返す（応答の順）。
    id は cve.id、published は cve.published（文字列のまま）、score は cve_score(cve.metrics)。metrics が無ければ score は None。
    vulnerabilities が list でない、要素に cve.id / cve.published（str）が無いなど形が違えば ValueError。"""
    try:
        vulns = data["vulnerabilities"]
        if not isinstance(vulns, list):
            raise ValueError("vulnerabilities is not a list")
        cves = []
        for vuln in vulns:
            cve = vuln["cve"]
            if not isinstance(cve["id"], str) or not isinstance(cve["published"], str):
                raise ValueError("invalid cve entry")
            cves.append(Cve(cve["id"], cve["published"], cve_score(cve.get("metrics") or {})))
        return cves
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"unexpected NVD response: {e!r}") from e


def load_seen(path):
    """記録ファイル（JSON の {CVE番号: published}）を dict で返す。
    無ければ {}。読めない・形が違う（dict でない、値が str でない）ときも {}（ログを出す）。"""
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        seen = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log(f"ignore unreadable {path}: {e!r}")
        return {}
    if not isinstance(seen, dict) or not all(isinstance(v, str) for v in seen.values()):
        log(f"ignore invalid {path}")
        return {}
    return seen


def save_seen(path, seen):
    """seen を JSON で書く（UTF-8、キーを並べ替える）。"""
    Path(path).write_text(json.dumps(seen, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")


def prune_seen(seen, start_text):
    """published が start_text（NVD_TIME_FORMAT の文字列）以上のものだけを残した新しい dict を返す。文字列で比べる。"""
    return {cve_id: published for cve_id, published in seen.items() if published >= start_text}


def make_body(target, cves):
    """本文（MAX_BODY 文字以内）。cves は1件以上。
    - 先頭: 「{product} {version} に影響する新しい CVE が{件数}件。」
    - 続けて CVE を点数の高い順（点数なしは最後。同点・点数なし同士は cves の順）に「、」でつなぐ。
      各項目は「{id}（{score}）」、点数なしは「{id}（評価なし）」。score は str(float)（9.8、10.0）
    - MAX_BODY を超えるときは、収まる最大の先頭 k 個だけを書き、残りを「 ほか{N-k}件」とする。
      k が 0 なら項目を書かず「ほか{N}件」（先頭の空白なし）"""
    head = f"{target.product} {target.version} に影響する新しい CVE が{len(cves)}件。"
    ranked = sorted(cves, key=lambda c: (c.score is None, -(c.score or 0)))
    items = [f"{c.id}（{'評価なし' if c.score is None else c.score}）" for c in ranked]
    for k in range(len(items), -1, -1):
        rest = len(items) - k
        tail = (" " if k else "") + f"ほか{rest}件" if rest else ""
        body = head + "、".join(items[:k]) + tail
        if len(body) <= MAX_BODY:
            return body
    return body


def priority(cves):
    """最高点が 9.0 以上なら 3、7.0 以上なら 1、それ以外（点数なしのみを含む）は 0。"""
    top = max((c.score for c in cves if c.score is not None), default=None)
    if top is None:
        return 0
    if top >= 9.0:
        return 3
    if top >= 7.0:
        return 1
    return 0


def make_topic(target, body, prio, now):
    """話題の dict。kind は KIND、ref は "cve:{product}:{version}:{now の日付}"、
    expires_at は now の日の 23:59:59（now のタイムゾーン付き isoformat）。"""
    end_of_day = now.replace(hour=23, minute=59, second=59, microsecond=0)
    return {
        "kind": KIND,
        "ref": f"cve:{target.product}:{target.version}:{now.date().isoformat()}",
        "body": body,
        "priority": prio,
        "expires_at": end_of_day.isoformat(),
    }


def main():
    """.env を読み、対象ごとに NVD に問い合わせて、まだ伝えていない CVE を対象ごとに1件の話題にまとめて出す。
    - CVE_TARGETS が空・設定値が不正なら exit 1
    - 期間は end = 現在（UTC）、start = end - CVE_DAYS 日
    - 記録は SCRIPT_DIR / "seen.json"。読み込んだ後、start より前に公開されたものを除く（prune_seen）
    - 問い合わせの間は REQUEST_INTERVAL 秒空ける（最初の問い合わせの前は空けない）
    - 対象の問い合わせ・解析の失敗（OSError、ValueError）はログを出して飛ばし、その対象の記録は変えない
    - 新しい CVE（記録に無いもの）があれば話題を1行出し、その CVE を記録に足す
    - 最後に記録を保存する。失敗した対象があれば exit 1
    expires_at 用の now は datetime.now().astimezone()。"""
    config = load_config(SCRIPT_DIR / ".env")
    try:
        targets = parse_targets(config.get("CVE_TARGETS", ""))
        days, timeout, api_key = parse_settings(config)
    except ValueError as e:
        log(f"invalid config: {e}")
        sys.exit(1)
    if not targets:
        log("CVE_TARGETS is not set")
        sys.exit(1)
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    now = datetime.now().astimezone()
    seen_path = SCRIPT_DIR / "seen.json"
    seen = prune_seen(load_seen(seen_path), start.strftime(NVD_TIME_FORMAT))

    failed = False
    for i, target in enumerate(targets):
        if i:
            time.sleep(REQUEST_INTERVAL)
        try:
            cves = parse_cves(fetch_json(query_url(target, start, end), api_key, timeout))
        except (OSError, ValueError) as e:
            log(f"skip {label(target)}: {e!r}")
            failed = True
            continue
        new = [c for c in cves if c.id not in seen]
        log(f"{label(target)}: cves={len(cves)} new={len(new)}")
        if new:
            topic = make_topic(target, make_body(target, new), priority(new), now)
            print(json.dumps(topic, ensure_ascii=False), flush=True)
            seen.update((c.id, c.published) for c in new)
    save_seen(seen_path, seen)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
