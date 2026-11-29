# quake_info

rag-server の定期ジョブ（`[[server.job]]`）。P2P地震情報 API v2（`GET https://api.p2pquake.net/v2/jma/quake`、code 551 の地震情報）から、起きた後の地震情報を話題 JSON にして、1行1件で標準出力へ出す。

- 緊急地震速報の代わりではない。API の情報は約60秒遅れのうえ、続報を待つため、発生から10分以上たった地震だけを出す
- 国内で震度を観測した遠地の地震（例: カムチャツカ）も対象になる
- LLM は使わない。本文はテンプレート

## 動作環境

- Python 3（標準ライブラリのみ）
- P2P地震情報 API（`api.p2pquake.net`）に HTTPS で接続できること（ネットワーク接続が要る）

## 設置

1. ディレクトリごと配置する（例: `/opt/agent/jobs/quake_info/`）
2. `.env.example` を `.env` にコピーして編集する

   ```sh
   cp .env.example .env
   ```

3. rag-server の `config.toml` の `[server.topics]` の `kinds` に `"disaster"` を追加する（ユーザー作業）

同名の環境変数があれば `.env` より優先される。空文字の環境変数は未設定扱い。

## 設定項目

| 項目 | 必須 | 説明 |
| --- | --- | --- |
| `QUAKE_MIN_SCALE` | 条件のどちらかが必要 | 全国のどこかでこの震度以上なら伝える |
| `QUAKE_PREFS` | `QUAKE_LOCAL_MIN_SCALE` と組 | 都道府県（カンマ区切り）。ここで `QUAKE_LOCAL_MIN_SCALE` 以上なら伝える |
| `QUAKE_LOCAL_MIN_SCALE` | `QUAKE_PREFS` と組 | `QUAKE_PREFS` の都道府県で伝える震度の下限 |
| `QUAKE_TTL_HOURS` | 任意（既定 12） | 話題の期限。発生からの時間。0 より大きい数 |
| `QUAKE_TIMEOUT` | 任意（既定 30） | API への問い合わせのタイムアウト（秒）。0 より大きい数 |

- 震度は `1`、`2`、`3`、`4`、`5弱`、`5強`、`6弱`、`6強`、`7` で書く
- 都道府県は API の表記どおり、「県」「都」「府」「道」まで書く（例: `〇〇県`）
- `QUAKE_PREFS` と `QUAKE_LOCAL_MIN_SCALE` は組でだけ有効。片方だけならエラー
- `QUAKE_MIN_SCALE` も（`QUAKE_PREFS` と `QUAKE_LOCAL_MIN_SCALE` の組）も無ければエラー
- 設定値が不正なら、何も出さず exit 1

```
QUAKE_MIN_SCALE=5弱
QUAKE_PREFS=
QUAKE_LOCAL_MIN_SCALE=
QUAKE_TTL_HOURS=12
QUAKE_TIMEOUT=30
```

都道府県を指定する例（`〇〇県` は仮の名前）。

```
QUAKE_MIN_SCALE=5弱
QUAKE_PREFS=〇〇県,△△府
QUAKE_LOCAL_MIN_SCALE=3
```

## 動作

1. 新しい順に100件を API から取得する。問い合わせの `min_scale` は、`QUAKE_MIN_SCALE` と `QUAKE_LOCAL_MIN_SCALE` のうち小さいほう（片方だけならそれ）
2. 地震（発生時刻）ごとに発表を1つ選ぶ
3. 発生から10分以上・ttl 未満で、条件に当てはまる地震を、古い順に1行ずつ出す

- 発表の優先順は `DetailScale` > `ScaleAndDestination` > `Destination` > `ScalePrompt`。同じ種類なら新しい発表。`Foreign` と `Other` は使わない。各地の震度のあとに震度速報が届くことがあるため、この選び方にしている
- 条件は次のどちらか
  - `QUAKE_MIN_SCALE` があり、地震の最大震度がそれ以上
  - `QUAKE_LOCAL_MIN_SCALE` があり、`QUAKE_PREFS` のどれかの都道府県の最大震度がそれ以上
- 状態ファイルは持たない。重複の抑止は `ref` と rag-server の `(kind, ref)` に任せている
- User-Agent `quake_info/1.0` を付けて問い合わせる。既定の Python-urllib では API が 403 を返すため

## 本文

形式は次のとおり。

```
{月}月{日}日{時}時{分}分ごろ、{震源}で地震。最大震度{s}、M{マグニチュード}、深さ{深さ}km。{津波}。{都道府県}は震度{s}、{都道府県}は震度{s}。
```

例:

```
11月26日7時31分ごろ、熊本県天草・芦北地方で地震。最大震度3、M4.0、深さごく浅い。津波の心配なし。熊本県は震度3。
```

震度速報のみ（震源・マグニチュード・深さが無い）の例:

```
11月26日7時31分ごろ、地震。最大震度3。津波は調査中。
```

- 時刻は発生時刻。分は2桁（`14時05分`）
- 震源名が空なら「、地震。」と書く（「{震源}で」を書かない）
- 2文目は、ある項目だけを「、」でつなぐ。全部無ければ2文目を書かない
  - 最大震度: 値が無い（-1 など）なら書かない
  - M: 値が無い（-1）なら書かない。`4` は `4.0` と書く
  - 深さ: 値が無い（-1）なら書かない。0 は「深さごく浅い」
- 津波は下表。表に無い値（`Unknown` など）なら書かない
- 最後の文は、`QUAKE_PREFS` の都道府県のうち、その地震の各地の震度に出たものを書く。無ければ書かない。震度が `5弱以上と推定` の地点だけの場合は「5弱以上」と書く
- 本文が200文字を超えるときは、収まる先頭の都道府県だけを書く。1つも収まらなければ最後の文を書かない

### 津波の表記

| `domesticTsunami` | 本文 |
| --- | --- |
| `None` | 津波の心配なし |
| `NonEffective` | 若干の海面変動あり（被害の心配なし） |
| `Checking` | 津波は調査中 |
| `Watch` | 津波注意報が発表 |
| `Warning` | 津波警報が発表 |

## 出力

話題 JSON を、1地震につき1行、標準出力に出す（ログは stderr）。

| 項目 | 内容 |
| --- | --- |
| `kind` | `disaster` |
| `ref` | `quake:{発生時刻}`（タイムゾーンなしの isoformat。例 `quake:2026-11-26T07:31:00`） |
| `body` | 上記の本文 |
| `priority` | 最大震度が 5弱以上で 3、4以上で 1、それ以外 0。設定した都道府県で条件に当てはまったら最低でも 1 |
| `expires_at` | 発生時刻 + `QUAKE_TTL_HOURS`（JST） |

## 終了コード

| 状況 | stdout | 終了コード |
| --- | --- | --- |
| 設定が不正 | 空 | 1 |
| 取得・解析に失敗（接続・HTTP の失敗、JSON や応答の形が不正） | 空 | 1 |
| それ以外（話題が0件のときも） | 話題の行 | 0 |

失敗の理由は stderr に出る。

## 注意

- 緊急地震速報の代わりにはならない。約60秒遅れのうえ、続報を待つため発生から10分以上たった地震だけを出す。発生直後の警報には使えない
- `/jma` は1分に10回までの制限がある。実行間隔は短くしすぎない

## rag-server への登録（config.toml）

`/path/to` は環境に合わせて置き換える。

```toml
[[server.job]]
name    = "quake_info"
cron    = "0 */5 * * * *"         # 5分おき（秒から始まる6フィールド）
cmd     = ["python3", "/path/to/quake_info/quake_info.py"]
timeout = 60.0
```

API の `/jma` は1分に10回までの制限がある。5分おきなら余裕がある。

## 単体での確認

```sh
python3 quake_info.py; echo "exit=$?"
```

標準エラーに `quakes: N topics: M` が出る。N は発表を1つに絞ったあとの地震の数、M は出力した話題の数。実行例（実機の出力。全国 震度1以上の設定で実行）:

```
$ python3 quake_info.py; echo "exit=$?"
{"kind": "disaster", "ref": "quake:2026-11-28T16:14:00", "body": "11月28日16時14分ごろ、熊本県天草・芦北地方で地震。最大震度1、M2.5、深さごく浅い。津波の心配なし。", "priority": 0, "expires_at": "2026-11-29T04:14:00+09:00"}
{"kind": "disaster", "ref": "quake:2026-11-28T18:39:00", "body": "11月28日18時39分ごろ、熊本県天草・芦北地方で地震。最大震度2、M3.1、深さ10km。津波の心配なし。", "priority": 0, "expires_at": "2026-11-29T06:39:00+09:00"}
{"kind": "disaster", "ref": "quake:2026-11-28T21:28:00", "body": "11月28日21時28分ごろ、和歌山県北部で地震。最大震度1、M2.3、深さ10km。津波の心配なし。", "priority": 0, "expires_at": "2026-11-29T09:28:00+09:00"}
{"kind": "disaster", "ref": "quake:2026-11-28T22:15:00", "body": "11月28日22時15分ごろ、カムチャツカ半島付近で地震。最大震度1、M6.8、深さ180km。津波の心配なし。", "priority": 0, "expires_at": "2026-11-29T10:15:00+09:00"}
quakes: 94 topics: 4
exit=0
```

出力が JSON として正しいか検証する。

```sh
python3 quake_info.py 2>/dev/null | python3 -c 'import sys,json; [json.loads(l) for l in sys.stdin if l.strip()]'
```

## テスト

`quake_info` ディレクトリで実行する。ネットワークは不要。

```sh
python -m unittest discover -s tests
```

## ファイル構成

| ファイル | 説明 |
| --- | --- |
| `quake_info.py` | ジョブ本体 |
| `.env.example` | 設定の例。`.env` にコピーして使う |
| `tests/` | 単体テスト（`helpers.py`、`test_quake_info.py`、`test_main.py`） |
