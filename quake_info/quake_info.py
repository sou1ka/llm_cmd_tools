#!/usr/bin/env python3
"""rag-server の定期ジョブ: P2P地震情報 API から、起きた後の地震情報を話題にする。"""
import json
import os
import sys
import urllib.request
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_KEYS = ("QUAKE_MIN_SCALE", "QUAKE_PREFS", "QUAKE_LOCAL_MIN_SCALE", "QUAKE_TTL_HOURS", "QUAKE_TIMEOUT")
DEFAULTS = {"QUAKE_TTL_HOURS": "12", "QUAKE_TIMEOUT": "30"}
KIND = "disaster"
API_URL = "https://api.p2pquake.net/v2/jma/quake"
API_LIMIT = 100
JST = timezone(timedelta(hours=9))
TIME_FORMAT = "%Y/%m/%d %H:%M:%S"
SETTLE = timedelta(minutes=10)  # 続報を待つ時間。発生からこれだけ経った地震だけを話題にする
MAX_BODY = 200
USER_AGENT = "quake_info/1.0"  # 既定の Python-urllib だと 403 になる
# .env の震度表記 → API の数値
SCALES = {"1": 10, "2": 20, "3": 30, "4": 40, "5弱": 45, "5強": 50, "6弱": 55, "6強": 60, "7": 70}
# API の数値 → 本文の震度表記（46 は points だけに出る「5弱以上と推定」）
SCALE_TEXT = {10: "1", 20: "2", 30: "3", 40: "4", 45: "5弱", 46: "5弱以上", 50: "5強", 55: "6弱", 60: "6強", 70: "7"}
# 同じ地震の発表の優先順（小さいほど優先）。これ以外の種類（Foreign、Other）は使わない
TYPE_RANK = {"DetailScale": 0, "ScaleAndDestination": 1, "Destination": 2, "ScalePrompt": 3}
TSUNAMI_TEXT = {
    "None": "津波の心配なし",
    "NonEffective": "若干の海面変動あり（被害の心配なし）",
    "Checking": "津波は調査中",
    "Watch": "津波注意報が発表",
    "Warning": "津波警報が発表",
}
Settings = namedtuple("Settings", "min_scale prefs local_min_scale ttl timeout")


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


def parse_scale(text):
    """震度表記（SCALES のキー。前後の空白は除く）→ API の数値。無い表記は ValueError。"""
    try:
        return SCALES[text.strip()]
    except KeyError:
        raise ValueError(f"invalid scale: {text}") from None


def parse_settings(config):
    """Settings を返す。
    - min_scale: QUAKE_MIN_SCALE（parse_scale）。無い・空なら None
    - prefs: QUAKE_PREFS をカンマで分け、前後の空白を除いた tuple。空要素は飛ばし、重複は除く（順序維持）。無ければ ()
    - local_min_scale: QUAKE_LOCAL_MIN_SCALE（parse_scale）。無い・空なら None
    - ttl: QUAKE_TTL_HOURS 時間の timedelta（既定 12）。0 より大きい数
    - timeout: QUAKE_TIMEOUT 秒の float（既定 30）。0 より大きい数
    ValueError になる場合: 震度表記が不正、数値が不正・0 以下・nan、prefs と local_min_scale の片方だけがある、
    min_scale も（prefs と local_min_scale の組）も無い。"""
    min_scale = parse_scale(config["QUAKE_MIN_SCALE"]) if config.get("QUAKE_MIN_SCALE") else None
    local = config.get("QUAKE_LOCAL_MIN_SCALE")
    local_min_scale = parse_scale(local) if local else None
    prefs = tuple(dict.fromkeys(p.strip() for p in config.get("QUAKE_PREFS", "").split(",") if p.strip()))
    ttl_hours = float(config.get("QUAKE_TTL_HOURS") or DEFAULTS["QUAKE_TTL_HOURS"])
    timeout = float(config.get("QUAKE_TIMEOUT") or DEFAULTS["QUAKE_TIMEOUT"])
    if not ttl_hours > 0:  # nan も弾く
        raise ValueError(f"QUAKE_TTL_HOURS must be > 0: {ttl_hours}")
    if not timeout > 0:
        raise ValueError(f"QUAKE_TIMEOUT must be > 0: {timeout}")
    if bool(prefs) != (local_min_scale is not None):
        raise ValueError("QUAKE_PREFS and QUAKE_LOCAL_MIN_SCALE must be set together")
    if min_scale is None and not prefs:
        raise ValueError("set QUAKE_MIN_SCALE or QUAKE_PREFS with QUAKE_LOCAL_MIN_SCALE")
    return Settings(min_scale, prefs, local_min_scale, timedelta(hours=ttl_hours), timeout)


def query_url(settings):
    """API の問い合わせ URL。min_scale は settings の min_scale と local_min_scale のうち、ある方の小さい値。
    f"{API_URL}?limit={API_LIMIT}&order=-1&min_scale={min_scale}" """
    min_scale = min(s for s in (settings.min_scale, settings.local_min_scale) if s is not None)
    return f"{API_URL}?limit={API_LIMIT}&order=-1&min_scale={min_scale}"


def fetch_json(url, timeout):
    """GET（User-Agent は USER_AGENT）して JSON を返す。list でなければ ValueError。
    接続・HTTP の失敗は OSError（urllib の例外）、JSON として読めなければ ValueError をそのまま送出する。"""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as res:
        data = json.loads(res.read().decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError("response is not a list")
    return data


def parse_time(text):
    """API の時刻 "2026/11/26 07:31:00"（小数秒が付くことがある: "2026/11/26 07:36:08.046"）→ JST の aware datetime。
    小数秒は捨てる。読めなければ ValueError。"""
    return datetime.strptime(text.split(".", 1)[0], TIME_FORMAT).replace(tzinfo=JST)


def select_reports(items):
    """同じ地震（earthquake.time が同じ）の発表から1つ選び、発生時刻の古い順のリストで返す。
    - issue.type が TYPE_RANK に無い発表は使わない
    - TYPE_RANK の小さいものを優先し、同じ種類なら issue.time（parse_time）の新しいもの
    要素が dict でない、issue.type / issue.time / earthquake.time が無いなど形が違えば ValueError。"""
    chosen = {}
    try:
        for item in items:
            issue_type = item["issue"]["type"]
            issued = parse_time(item["issue"]["time"])
            occurred = parse_time(item["earthquake"]["time"])
            if issue_type not in TYPE_RANK:
                continue
            key = (TYPE_RANK[issue_type], -issued.timestamp())
            if occurred not in chosen or key < chosen[occurred][0]:
                chosen[occurred] = (key, item)
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"unexpected API response: {e!r}") from e
    return [chosen[t][1] for t in sorted(chosen)]


def local_scales(report, prefs):
    """report の points から、prefs の都道府県ごとの最大震度を返す。{pref: scale}（prefs の順。points に無い都道府県は含めない）。"""
    found = {}
    for point in report.get("points") or []:
        if point.get("pref") in prefs:
            found[point["pref"]] = max(found.get(point["pref"], -1), point["scale"])
    return {pref: found[pref] for pref in prefs if pref in found}


def matches(report, settings, local):
    """話題にするか。次のどちらかなら True。
    - settings.min_scale があり、earthquake.maxScale >= min_scale
    - settings.local_min_scale があり、local（local_scales の結果）のどれかの震度 >= local_min_scale"""
    if settings.min_scale is not None and report["earthquake"]["maxScale"] >= settings.min_scale:
        return True
    return settings.local_min_scale is not None and any(s >= settings.local_min_scale for s in local.values())


def make_body(report, local):
    """本文（MAX_BODY 文字以内）。
    「{M}月{D}日{H}時{MM}分ごろ、{震源}で地震。最大震度{s}、M{mag}、深さ{depth}km。{津波}。{pref}は震度{s}、{pref}は震度{s}。」
    - 時刻は earthquake.time。分は2桁（"14時05分"）
    - 震源名が空なら「、地震。」（「{震源}で」を書かない）
    - 2文目は、ある項目だけを「、」でつなぐ。maxScale が SCALE_TEXT に無い（-1 など）なら最大震度を書かない。
      magnitude が -1 なら M を書かない（M は str(float)。4 → "4.0"）。depth が -1 なら深さを書かない、0 なら「深さごく浅い」。
      全部無ければ2文目を書かない
    - 津波は domesticTsunami の TSUNAMI_TEXT。無い値（Unknown など）なら書かない
    - 最後の文は local の都道府県（震度は SCALE_TEXT）。local が空なら書かない。
      MAX_BODY を超えるときは、収まる先頭の都道府県だけを書く（1つも収まらなければ最後の文を書かない）"""
    quake = report["earthquake"]
    hypo = quake.get("hypocenter") or {}
    t = parse_time(quake["time"])
    name = hypo.get("name") or ""
    body = f"{t.month}月{t.day}日{t.hour}時{t.minute:02d}分ごろ、" + (f"{name}で地震。" if name else "地震。")
    items = []
    if quake.get("maxScale") in SCALE_TEXT:
        items.append(f"最大震度{SCALE_TEXT[quake['maxScale']]}")
    magnitude = hypo.get("magnitude", -1)
    if magnitude != -1:
        items.append(f"M{float(magnitude)}")
    depth = hypo.get("depth", -1)
    if depth == 0:
        items.append("深さごく浅い")
    elif depth != -1:
        items.append(f"深さ{depth}km")
    if items:
        body += "、".join(items) + "。"
    if quake.get("domesticTsunami") in TSUNAMI_TEXT:
        body += TSUNAMI_TEXT[quake["domesticTsunami"]] + "。"
    parts = [f"{pref}は震度{SCALE_TEXT.get(scale, scale)}" for pref, scale in local.items()]
    for k in range(len(parts), 0, -1):
        candidate = body + "、".join(parts[:k]) + "。"
        if len(candidate) <= MAX_BODY:
            return candidate
    return body


def priority(report, local_hit):
    """最大震度が 5弱（45）以上なら 3、4（40）以上なら 1、それ以外は 0。local_hit なら最低でも 1。"""
    max_scale = report["earthquake"]["maxScale"]
    prio = 3 if max_scale >= 45 else 1 if max_scale >= 40 else 0
    return max(prio, 1) if local_hit else prio


def make_topic(report, body, prio, ttl):
    """話題の dict。ref は "quake:{発生時刻の isoformat（タイムゾーンなし、例 2026-11-26T07:31:00）}"、
    expires_at は発生時刻 + ttl（JST の isoformat）。"""
    occurred = parse_time(report["earthquake"]["time"])
    return {
        "kind": KIND,
        "ref": f"quake:{occurred.replace(tzinfo=None).isoformat()}",
        "body": body,
        "priority": prio,
        "expires_at": (occurred + ttl).isoformat(),
    }


def main():
    """.env を読み、API から地震情報を取り、話題にする地震を1行1件で出す。
    - 設定が不正なら exit 1
    - 問い合わせ・解析の失敗（OSError、ValueError）はログを出して exit 1
    - 地震ごとに発表を1つ選び（select_reports）、発生から SETTLE 以上・ttl 未満で、matches が True のものを古い順に出す
    - local_hit は settings.local_min_scale があり local のどれかが local_min_scale 以上
    now は datetime.now(JST)。状態は持たない（重複は rag-server の (kind, ref) に任せる）。"""
    config = load_config(SCRIPT_DIR / ".env")
    try:
        settings = parse_settings(config)
    except ValueError as e:
        log(f"invalid config: {e}")
        sys.exit(1)
    try:
        reports = select_reports(fetch_json(query_url(settings), settings.timeout))
    except (OSError, ValueError) as e:
        log(f"fetch failed: {e!r}")
        sys.exit(1)
    now = datetime.now(JST)
    count = 0
    for report in reports:
        age = now - parse_time(report["earthquake"]["time"])
        if not SETTLE <= age < settings.ttl:
            continue
        local = local_scales(report, settings.prefs)
        if not matches(report, settings, local):
            continue
        local_hit = settings.local_min_scale is not None and any(
            s >= settings.local_min_scale for s in local.values())
        topic = make_topic(report, make_body(report, local), priority(report, local_hit), settings.ttl)
        print(json.dumps(topic, ensure_ascii=False), flush=True)
        count += 1
    log(f"quakes: {len(reports)} topics: {count}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
