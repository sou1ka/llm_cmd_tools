# weekly_diary

rag-server の定期ジョブ（`[[server.job]]`）。前回の実行以降の会話ログをもとに、LLM にキャラクターの一人称の日記を書かせ、`yyyymmdd.md`（実行日の日付）に保存して RAG（`/v1/ingest`）に登録する。

- 話題（stdout）は出さない。ログは stderr だけ
- 週1回の想定。頻度は cron で変えられる（対象は常に「前回から今回まで」）
- LLM は `{LLM_BASE_URL}/chat/completions` を直接呼ぶ。rag-server の chat は会話の順番を取り、音声も出るため使わない

## 動作環境

- Linux (Fedora)
- Python 3.11 以上（標準ライブラリのみ。`tomllib` を使う）
- OpenAI 互換の chat completions API（ローカル LLM 等）
- 登録先の rag-server の `/v1/ingest`（`INGEST_URL` を設定した場合）

## 設置

1. ディレクトリごと配置する（例: `/opt/agent/jobs/weekly_diary/`）
2. `.env.example` を `.env` にコピーして編集する

   ```sh
   cp .env.example .env
   ```

3. キャラ設定の toml を用意する（後述）

同名の環境変数があれば `.env` より優先される。空文字の環境変数は未設定扱い。

## 設定項目

| 項目 | 必須 | 説明 |
| --- | --- | --- |
| `DIARY_LOG_DIR` | 必須 | 会話ログ（`*.json`）のディレクトリ |
| `DIARY_OUT_DIR` | 必須 | 日記の md を書くディレクトリ（無ければ作る）。ファイル名は `yyyymmdd.md` |
| `DIARY_PERSONA_FILE` | 必須 | キャラ設定の toml |
| `LLM_BASE_URL` | 必須 | OpenAI 互換 API のベース URL。`{LLM_BASE_URL}/chat/completions` を呼ぶ |
| `INGEST_URL` | 任意（既定は空） | RAG の登録先。空なら RAG に登録しない（試すとき用） |
| `DIARY_FIRST_DAYS` | 任意（既定 7） | 初回（`last_run.txt` が無いとき）にさかのぼる日数 |
| `DIARY_MAX_CHARS` | 任意（既定 20000） | 会話ログの文字数の上限。超えたら日ごとに要約してから日記を書く |
| `LLM_TIMEOUT` | 任意（既定 1800） | LLM・RAG の呼び出し1回のタイムアウト（秒） |

- `DIARY_FIRST_DAYS`・`DIARY_MAX_CHARS` は 1 以上の整数
- `LLM_TIMEOUT` は 0 より大きい数
- `LLM_BASE_URL`・`INGEST_URL` は末尾の `/` を除いて使う

```
DIARY_LOG_DIR=/path/to/conversations
DIARY_OUT_DIR=/path/to/diary
DIARY_PERSONA_FILE=/path/to/persona.toml
LLM_BASE_URL=http://127.0.0.1:8080/v1
INGEST_URL=http://127.0.0.1:3000/v1/ingest
```

## キャラ設定（toml）

`name` と `system_prompt` を読む。どちらも文字列で、空は不可（前後の空白は除く）。

```toml
name = "アシスタント"
system_prompt = "あなたはユーザーのそばで話を聞く、落ち着いたアシスタントです。"
```

- `name` は md の見出しと、会話ログ中の assistant の発言者名に使う
- `system_prompt` の後ろに空行と日記用の指示（`DIARY_INSTRUCTION`）を足して LLM に渡す
- 日記用の指示は、会話の返事ではなく自分自身の日記であること、ログにあることだけを書くこと、見出しや箇条書きを使わないことを求める。`system_prompt` に返事の長さの制限があっても日記には適用しないよう指示している

## 会話ログの形式

`DIARY_LOG_DIR` 直下の `*.json`。1ファイル1会話。

```json
{
  "messages": [
    {"role": "user", "content": "今日は寒いね", "created_at": 1763200380},
    {"role": "assistant", "content": "上着を着てね", "created_at": 1763200440}
  ]
}
```

- `role` は `user` / `assistant`、`content` は本文、`created_at` は UNIX 秒（整数、または数字の文字列）
- 使うのは `user` と `assistant` の本文だけ。`tool` など他の role、本文が空（空白だけ・null）の発言、`created_at` が読めない発言は飛ばす
- JSON として読めない、`messages` が無いなど形が違うファイルは、stderr に出して飛ばす
- 期間はファイルでなく発言の `created_at` で判定する（`start < created_at <= end`）。複数ファイルの発言は時刻順に並べる
- LLM には1発言1行（`[11/14 18:53] ユーザー: 本文`、assistant は `[11/14 18:54] {name}: 本文`）で渡す。本文中の改行は空白にする

## 動作の流れ

1. `.env` とキャラ設定を読む。不正なら exit 1
2. `{DIARY_OUT_DIR}/{今日の yyyymmdd}.md` が既にあれば、何もせず終わる（exit 0）
3. 期間を決める。`start` は `last_run.txt` の値（無い・読めないときは `DIARY_FIRST_DAYS` 日前）、`end` は現在
4. 期間の発言を集める。会話ログが `DIARY_MAX_CHARS` 以下ならそのまま材料にする。超えたら日ごとに LLM で要約し、日付見出し付きで並べて材料にする
5. LLM に日記を書かせる
6. md を保存し、`last_run.txt` を `end` に更新する
7. 発言があり `INGEST_URL` が設定されていれば、md のパスを `/v1/ingest` に登録する

`last_run.txt` はスクリプトの横に作られる（UNIX 秒）。

### 会話が無い期間

LLM に「会話が無かった」日記を書かせ、md は作る。RAG には登録しない（`INGEST_URL` が設定されていても）。

### 会話ログが長いとき

`DIARY_MAX_CHARS` を超えたら、日ごとに要約してから日記を書く。1日分のログも `DIARY_MAX_CHARS` 文字で切り詰めて要約に渡す。LLM の呼び出しは日数+1回になり、その分時間がかかる。

## md の形式

```markdown
# アシスタントの日記 2026-11-16

期間: 2026-11-09 〜 2026-11-16

（日記の本文）
```

- 見出しは `# {name}の日記 {end の日付}`
- 期間の行は `start` と `end` の日付（ローカルタイムゾーン）
- 本文は LLM の応答（前後の空白を除く）

## 終了コード

| 状況 | md | `last_run.txt` | 終了コード |
| --- | --- | --- | --- |
| 日記を保存し、必要な登録も成功 | 作成 | 更新 | 0 |
| 今日の md が既にある | 変更なし | 変更なし | 0 |
| 設定・キャラ設定が不正 | 変更なし | 変更なし | 1 |
| LLM の呼び出し失敗（接続・HTTP エラー、応答が不正・空） | 変更なし | 変更なし | 1 |
| ingest 失敗 | 作成済み | 更新済み | 1 |

- LLM の失敗では何も変えないので、次回は同じ期間をやり直す
- ingest の失敗では stderr に md のパスが出る。md と `last_run.txt` は更新済みなので、手動で登録する

  ```sh
  curl -s -X POST http://127.0.0.1:<port>/v1/ingest \
    -H 'Content-Type: application/json' \
    -d '{"path":"/path/to/diary/20261116.md"}'
  ```

## やり直し方

その日の md と `last_run.txt` を消して再実行する。

- md が残っていると、何もしない
- `last_run.txt` が残っていると、前回以降だけが対象になる（消すと `DIARY_FIRST_DAYS` 日前からになる）

## 注意

- 生成に時間がかかる。ローカル LLM では数分以上かかるので、`timeout` を必ず延ばす（共通の既定は 300 秒）
- 要約が入ると LLM の呼び出しが増え、さらに延びる
- LLM を使う他の処理が無い時間帯に置く
- 同じ日に2回目を実行しても、md があれば何もしない

## rag-server への登録（config.toml）

`/path/to` は環境に合わせて置き換える。

```toml
[[server.job]]
name    = "weekly_diary"
cron    = "0 0 4 * * Mon"        # 毎週月曜4時（秒から始まる6フィールド）
cmd     = ["python3", "/path/to/weekly_diary/weekly_diary.py"]
timeout = 3600.0
```

話題を出さないジョブなので、`[server.topics]` の `kinds` への追加は要らない。

## 単体での確認

最初は `.env` の `INGEST_URL` を空にする（またはコメントアウトする）。空の環境変数は未設定として扱われ `.env` の値が使われるため、`INGEST_URL= python3 weekly_diary.py` では RAG への登録は止まらない。

```sh
python3 weekly_diary.py; echo $?
```

標準エラーに `period 開始..終了 messages=N` と `wrote /path/to/diary/yyyymmdd.md` が出る。md の中身を確認し、問題なければ `INGEST_URL` を設定して実行する（やり直し方を参照）。

## テスト

`weekly_diary` ディレクトリで実行する。LLM・RAG への接続は不要。

```sh
python -m unittest discover -s tests
```

## ファイル構成

| ファイル | 説明 |
| --- | --- |
| `weekly_diary.py` | ジョブ本体 |
| `.env.example` | 設定の例。`.env` にコピーして使う |
| `last_run.txt` | 前回の期間の終わり（UNIX 秒）。実行時に作られる |
| `tests/` | 単体テスト（`helpers.py`、`test_weekly_diary.py`、`test_main_cli.py`） |
