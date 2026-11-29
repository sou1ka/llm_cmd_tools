#!/usr/bin/env python3
"""rag-server の定期ジョブ: 前回からの会話ログをもとに LLM にキャラクターの日記を書かせ、md に保存して RAG に登録する。"""
import json
import os
import sys
import tomllib
import urllib.request
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
LAST_RUN_FILE = "last_run.txt"
CONFIG_KEYS = (
    "DIARY_LOG_DIR", "DIARY_OUT_DIR", "DIARY_PERSONA_FILE", "LLM_BASE_URL", "INGEST_URL",
    "DIARY_FIRST_DAYS", "DIARY_MAX_CHARS", "LLM_TIMEOUT",
)
DEFAULTS = {"DIARY_FIRST_DAYS": "7", "DIARY_MAX_CHARS": "20000", "LLM_TIMEOUT": "1800"}
USER_LABEL = "ユーザー"
DIARY_INSTRUCTION = """\
これから書くのは会話の返事ではなく、あなた自身の日記です。
- あなたの一人称で、あなたの口調のまま書く。
- 会話ログにある出来事だけを書く。ログに無いことを作らない。
- 返事の長さの制限は日記には適用しない。出来事が多ければ長く、少なければ短く書く。
- 会話が無かった期間は、会話が無かったことをあなたらしく短く書く。
- 見出しや箇条書きは使わず、日記の本文だけを書く。"""
SUMMARY_INSTRUCTION = "次の会話ログの出来事を、後で日記を書くための材料として、事実だけを箇条書きで短くまとめてください。"

# ingest_url は未設定なら ""。first_days・max_chars は int、timeout は float
Settings = namedtuple("Settings", "log_dir out_dir persona_file base_url ingest_url first_days max_chars timeout")
# at: UNIX 秒（int）、role: "user" / "assistant"、content: str
Message = namedtuple("Message", "at role content")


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


def _positive_int(config, key):
    value = int(config.get(key) or DEFAULTS[key])
    if value < 1:
        raise ValueError(f"{key} must be >= 1: {value}")
    return value


def parse_settings(config):
    """既定値を補って Settings を返す。
    DIARY_LOG_DIR・DIARY_OUT_DIR・DIARY_PERSONA_FILE・LLM_BASE_URL が無い（空）なら ValueError。
    base_url・ingest_url は末尾の "/" を除く。
    first_days・max_chars は 1 以上の整数、timeout は 0 より大きい数。そうでなければ ValueError。"""
    required = ("DIARY_LOG_DIR", "DIARY_OUT_DIR", "DIARY_PERSONA_FILE", "LLM_BASE_URL")
    missing = [key for key in required if not config.get(key)]
    if missing:
        raise ValueError(f"not set: {', '.join(missing)}")
    timeout = float(config.get("LLM_TIMEOUT") or DEFAULTS["LLM_TIMEOUT"])
    if not timeout > 0:  # nan も弾く
        raise ValueError(f"LLM_TIMEOUT must be > 0: {timeout}")
    return Settings(
        config["DIARY_LOG_DIR"], config["DIARY_OUT_DIR"], config["DIARY_PERSONA_FILE"],
        config["LLM_BASE_URL"].rstrip("/"), config.get("INGEST_URL", "").rstrip("/"),
        _positive_int(config, "DIARY_FIRST_DAYS"), _positive_int(config, "DIARY_MAX_CHARS"), timeout,
    )


def load_persona(path):
    """キャラ設定の toml から (name, system_prompt) を返す（どちらも前後の空白を除く）。
    どちらかが無い・文字列でない・空なら ValueError。"""
    with open(path, "rb") as f:
        data = tomllib.load(f)
    values = []
    for key in ("name", "system_prompt"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} is required in {path}")
        values.append(value.strip())
    return tuple(values)


def read_last_run(path):
    """前回の期間の終わり（UNIX 秒の int）。ファイルが無い・空・整数でないなら None。"""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except ValueError:
        return None


def write_last_run(path, epoch):
    Path(path).write_text(str(epoch), encoding="utf-8")


def load_messages(log_dir, start, end):
    """log_dir 直下の *.json（1ファイル1会話、{"messages": [{"role", "content", "created_at"}, ...]}）から、
    start < created_at <= end（UNIX 秒）の user / assistant の発言を Message にして、時刻順（同時刻はファイル名順・出現順）で返す。
    created_at は数字の文字列または整数。content が空（空白だけ・null）の発言、role が他の発言、
    created_at が読めない発言は飛ばす。JSON として読めない・形が違うファイルはログを出して飛ばす。"""
    messages = []
    for path in sorted(Path(log_dir).glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))["messages"]
            if not isinstance(raw, list):
                raise TypeError("messages is not a list")
        except (OSError, ValueError, TypeError, KeyError) as e:
            log(f"skip {path.name}: {e!r}")
            continue
        for item in raw:
            if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
                continue
            content = item.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            try:
                at = int(item.get("created_at"))
            except (TypeError, ValueError):
                continue
            if start < at <= end:
                messages.append(Message(at, item["role"], content.strip()))
    return sorted(messages, key=lambda m: m.at)  # 安定ソートでファイル名順・出現順を保つ


def format_log(messages, name, tz):
    """会話ログの文字列。1発言1行で `[11/14 18:53] ユーザー: 本文`、assistant は `[11/14 18:54] {name}: 本文`。
    時刻は tz に変換、月日はゼロ埋めなし・時分は2桁。本文中の改行は空白に置き換える。空なら ""。"""
    lines = []
    for m in messages:
        t = datetime.fromtimestamp(m.at, tz)
        speaker = USER_LABEL if m.role == "user" else name
        lines.append(f"[{t.month}/{t.day} {t:%H:%M}] {speaker}: {' '.join(m.content.splitlines())}")
    return "\n".join(lines)


def split_by_day(messages, tz):
    """tz での日付ごとに分けた [(date, [Message, ...]), ...]（日付順）。"""
    days = {}
    for m in messages:
        days.setdefault(datetime.fromtimestamp(m.at, tz).date(), []).append(m)
    return sorted(days.items())


def make_material(messages, name, tz, max_chars, summarize):
    """日記の材料の文字列。
    format_log の結果が max_chars 以下ならそれをそのまま返す（発言が無ければ ""）。
    超えるなら日ごとに summarize(その日の format_log の文字列（max_chars で切り詰め）) を呼び、
    `■ 11月14日\\n{要約}` を空行で区切って並べたものを返す。"""
    text = format_log(messages, name, tz)
    if len(text) <= max_chars:
        return text
    return "\n\n".join(
        f"■ {day.month}月{day.day}日\n{summarize(format_log(msgs, name, tz)[:max_chars])}"
        for day, msgs in split_by_day(messages, tz)
    )


def build_system(system_prompt):
    """日記用のシステムプロンプト。system_prompt の後ろに空行と DIARY_INSTRUCTION を付ける。"""
    return f"{system_prompt}\n\n{DIARY_INSTRUCTION}"


def _date_ja(epoch, tz):
    t = datetime.fromtimestamp(epoch, tz)
    return f"{t.year}年{t.month}月{t.day}日"


def build_user(start, end, material, tz):
    """日記を頼むユーザーメッセージ。start・end は UNIX 秒。期間（`2026年11月9日〜2026年11月16日`、tz での日付）を含む。
    material が "" なら「この期間は会話がなかった」ことを伝える文を、そうでなければ material を含む。"""
    head = f"{_date_ja(start, tz)}〜{_date_ja(end, tz)}の日記を書いてください。"
    if not material:
        return f"{head}\nこの期間は会話がなかった。"
    return f"{head}\n以下がこの期間の会話の記録です。\n\n{material}"


def _post_json(url, payload, timeout):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def chat(base_url, system, user, timeout):
    """POST {base_url}/chat/completions（JSON、messages は system と user の2件、stream なし）を呼び、
    choices[0].message.content を前後の空白を除いて返す。
    接続・HTTP の失敗は OSError（urllib.error.URLError を含む）をそのまま送出する。
    応答が JSON でない・形が違う・本文が空なら ValueError。"""
    payload = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    body = _post_json(f"{base_url}/chat/completions", payload, timeout)
    try:
        content = json.loads(body)["choices"][0]["message"]["content"].strip()
    except (ValueError, LookupError, TypeError, AttributeError) as e:
        raise ValueError(f"unexpected response: {e!r}") from None
    if not content:
        raise ValueError("empty response")
    return content


def diary_markdown(name, start, end, body, tz):
    """md の全文。
    `# {name}の日記 2026-11-16`（end の tz での日付）、空行、
    `期間: 2026-11-09 〜 2026-11-16`（start・end の tz での日付）、空行、body、末尾に改行1つ。"""
    first, last = (datetime.fromtimestamp(t, tz).date().isoformat() for t in (start, end))
    return f"# {name}の日記 {last}\n\n期間: {first} 〜 {last}\n\n{body}\n"


def ingest(url, path, timeout):
    """POST url に {"path": "<path の文字列>"} を JSON で送る。失敗は OSError をそのまま送出する。"""
    _post_json(url, {"path": str(path)}, timeout)


def main():
    """流れ:
    1. .env を読む。設定・キャラ設定が不正なら exit 1。
    2. {out_dir}/{今日の yyyymmdd}.md が既にあれば何もせず exit 0。
    3. 期間は start = last_run.txt の値（無ければ 今 - first_days 日）、end = 今。
    4. 発言を集めて make_material（要約は chat で行う）→ chat で日記を書かせる。発言が無くても chat を呼ぶ。
       chat の失敗（OSError・ValueError）は md も last_run.txt も変えずに exit 1。
    5. md を書き（out_dir が無ければ作る）、last_run.txt を end に更新する。
    6. 発言があり ingest_url が設定されていれば ingest する。発言が無ければ ingest しない。
       ingest の失敗は md のパスをログに出して exit 1（md と last_run.txt はそのまま）。
    stdout には何も出さない。"""
    try:
        s = parse_settings(load_config(SCRIPT_DIR / ".env"))
        name, system_prompt = load_persona(s.persona_file)
    except Exception as e:
        log(f"invalid config: {e!r}")
        sys.exit(1)
    now = datetime.now().astimezone()
    tz = now.tzinfo
    md_path = Path(s.out_dir) / f"{now:%Y%m%d}.md"
    if md_path.exists():
        log(f"already written: {md_path}")
        return

    last_run_path = SCRIPT_DIR / LAST_RUN_FILE
    end = int(now.timestamp())
    start = read_last_run(last_run_path)
    if start is None:
        start = int((now - timedelta(days=s.first_days)).timestamp())
    messages = load_messages(s.log_dir, start, end)
    log(f"period {start}..{end} messages={len(messages)}")
    try:
        material = make_material(
            messages, name, tz, s.max_chars,
            lambda day_log: chat(s.base_url, SUMMARY_INSTRUCTION, day_log, s.timeout),
        )
        body = chat(s.base_url, build_system(system_prompt), build_user(start, end, material, tz), s.timeout)
    except (OSError, ValueError) as e:
        log(f"llm failed: {e!r}")
        sys.exit(1)

    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(diary_markdown(name, start, end, body, tz), encoding="utf-8")
    write_last_run(last_run_path, end)
    log(f"wrote {md_path}")
    if messages and s.ingest_url:
        try:
            ingest(s.ingest_url, md_path, s.timeout)
        except OSError as e:
            log(f"ingest failed, ingest manually: {md_path}: {e!r}")
            sys.exit(1)


if __name__ == "__main__":
    main()
