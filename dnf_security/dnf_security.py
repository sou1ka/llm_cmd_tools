#!/usr/bin/env python3
"""rag-server の定期ジョブ: dnf のセキュリティ勧告をまとめて話題にする。"""
import hashlib
import json
import subprocess
import sys
from collections import namedtuple
from datetime import datetime

KIND = "vuln"
DNF_ARGS = ["dnf", "updateinfo", "list", "--security", "--json"]
MAX_BODY = 200
Advisory = namedtuple("Advisory", "name severity package")


def log(message):
    print(message, file=sys.stderr)


def run_dnf():
    """DNF_ARGS を subprocess.run(capture_output=True, text=True, encoding="utf-8", errors="replace") で実行し、
    JSON の list を返す。各要素は "name"・"severity"・"nevra" を str で持つ dict。
    起動失敗（OSError）・終了コードが 0 以外・JSON として読めない・list でない・要素の形が違う場合は RuntimeError。"""
    try:
        proc = subprocess.run(DNF_ARGS, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        raise RuntimeError(f"dnf failed to start: {e!r}") from e
    if proc.returncode != 0:
        raise RuntimeError(f"dnf exited with {proc.returncode}: {proc.stderr.strip()}")
    try:
        rows = json.loads(proc.stdout)
    except ValueError as e:
        raise RuntimeError(f"invalid JSON from dnf: {e}") from e
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ("name", "severity", "nevra"))
        for row in rows
    ):
        raise RuntimeError("unexpected dnf output")
    return rows


def package_name(nevra):
    """nevra からパッケージ名を返す。後ろから "-" で2回切った先頭部分。
    "abrt-addon-ccpp-2.17.9-1.fc43.x86_64" → "abrt-addon-ccpp"。"""
    return nevra.rsplit("-", 2)[0]


def group_advisories(rows):
    """run_dnf の行を勧告番号（name）でまとめ、Advisory のリストを返す。
    - severity はその勧告の最初の行の値
    - package はその勧告のパッケージ名（package_name）のうち一番短いもの。同じ長さなら先に出たもの
    - 順番は勧告が最初に出た順"""
    groups = {}
    for row in rows:
        name, package = row["name"], package_name(row["nevra"])
        if name not in groups:
            groups[name] = Advisory(name, row["severity"], package)
        elif len(package) < len(groups[name].package):
            groups[name] = groups[name]._replace(package=package)
    return list(groups.values())


def make_body(advisories):
    """本文（MAX_BODY 文字以内）。advisories は1件以上。
    - 先頭: 「セキュリティ更新が{件数}件（Critical {n}、Important {n}）。」
      0件の深刻度は書かない。Critical も Important も無ければ「セキュリティ更新が{件数}件（Moderate 以下）。」だけ
    - 続けて Critical、Important の勧告の package を、Critical → Important の順、それぞれ出た順に「、」でつなぐ。
      同じ名前は1回だけ
    - MAX_BODY を超えるときは、収まる最大の先頭 k 個だけを書き、残り（N-k 個）を「 ほか{N-k}件」とする。
      k が 0 なら名前を書かず「ほか{N}件」（先頭の空白なし）"""
    counts = [(sev, sum(a.severity == sev for a in advisories)) for sev in ("Critical", "Important")]
    counts = [f"{sev} {n}" for sev, n in counts if n]
    head = f"セキュリティ更新が{len(advisories)}件（{'、'.join(counts) or 'Moderate 以下'}）。"
    names = list(dict.fromkeys(
        a.package for sev in ("Critical", "Important") for a in advisories if a.severity == sev
    ))
    for k in range(len(names), -1, -1):
        rest = len(names) - k
        tail = (" " if k else "") + f"ほか{rest}件" if rest else ""
        body = head + "、".join(names[:k]) + tail
        if len(body) <= MAX_BODY:
            return body
    return body


def priority(advisories):
    """Critical があれば 3、Important があれば 1、それ以外は 0。"""
    severities = {a.severity for a in advisories}
    if "Critical" in severities:
        return 3
    if "Important" in severities:
        return 1
    return 0


def make_ref(advisories):
    """"dnf_security:" + 勧告番号を並べ替えて "," で連結した文字列（UTF-8）の sha1 の16進の先頭12文字。
    同じ勧告番号の組なら順番によらず同じ値。"""
    joined = ",".join(sorted(a.name for a in advisories))
    return "dnf_security:" + hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]


def make_topic(body, prio, ref, now):
    """話題の dict。kind は KIND、expires_at は now の日の 23:59:59（now のタイムゾーン付き isoformat）。"""
    end_of_day = now.replace(hour=23, minute=59, second=59, microsecond=0)
    return {"kind": KIND, "ref": ref, "body": body, "priority": prio, "expires_at": end_of_day.isoformat()}


def main():
    """dnf を実行して話題を最大1行出す。
    - run_dnf が RuntimeError なら、ログを出して exit 1
    - 勧告が0件なら何も出さず終了（exit 0）
    - それ以外は話題を1行（json.dumps(ensure_ascii=False)）出して終了（exit 0）
    now は datetime.now().astimezone()。"""
    try:
        advisories = group_advisories(run_dnf())
    except RuntimeError as e:
        log(str(e))
        sys.exit(1)
    log(f"security advisories: {len(advisories)}")
    if not advisories:
        return
    now = datetime.now().astimezone()
    topic = make_topic(make_body(advisories), priority(advisories), make_ref(advisories), now)
    print(json.dumps(topic, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
