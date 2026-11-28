# cve_watch

rag-server の定期ジョブ（`[[server.job]]`）。NVD の CVE API 2.0 で、`.env` に書いた製品・版の系列に影響する CVE のうち、公開日が直近 `CVE_DAYS` 日以内でまだ伝えていないものを、対象ごとに1件の話題 JSON にまとめて標準出力へ出す。

- 版は「系列」として扱う（`21` なら 21 以上 22 未満）。系列に当たるかどうかは NVD 側が判定する（`virtualMatchString` + `versionStart` / `versionEnd`）。このジョブは判定しない
- 見るのは `.env` で指定した製品・版の系列の CVE。OS パッケージの未適用勧告ではない（それは `dnf_security`）
- LLM は使わない。本文はテンプレート

## 動作環境

- Linux (Fedora)
- Python 3（標準ライブラリのみ）
- NVD（`services.nvd.nist.gov`）に HTTPS で接続できること

## 設置

1. ディレクトリごと配置する（例: `/opt/agent/jobs/cve_watch/`）
2. `.env.example` を `.env` にコピーして編集する

   ```sh
   cp .env.example .env
   ```

3. rag-server の `config.toml` の `[server.topics]` の `kinds` に `"vuln"` が必要（`dnf_security` で追加済みなら不要）

同名の環境変数があれば `.env` より優先される。空文字の環境変数は未設定扱い。

## 設定項目

| 項目 | 必須 | 説明 |
| --- | --- | --- |
| `CVE_TARGETS` | 必須 | 見張る製品と版の系列（カンマ区切り）。書式は下記 |
| `CVE_DAYS` | 任意（既定 30） | 公開日が直近この日数以内の CVE を見る。1〜120 の整数 |
| `NVD_API_KEY` | 任意 | NVD の API キー。空ならキー無し（30秒に5回の制限） |
| `CVE_TIMEOUT` | 任意（既定 30） | NVD への問い合わせのタイムアウト（秒）。0 より大きい数 |

- `CVE_DAYS` の上限 120 は、NVD の公開日範囲の上限。超えると NVD が 404 を返すため、設定時点でエラーにする
- 設定値が不正（`CVE_TARGETS` が空・書式不正、`CVE_DAYS` が範囲外、`CVE_TIMEOUT` が不正）なら、何も出さず exit 1

```
CVE_TARGETS=apache:tomcat:10.1,oracle:jdk:21,oracle:openjdk:21,php:php:8.3
CVE_DAYS=30
NVD_API_KEY=
CVE_TIMEOUT=30
```

## CVE_TARGETS の書式

`vendor:product:version` をカンマ区切りで並べる。

```
CVE_TARGETS=apache:tomcat:10.1,oracle:jdk:21,oracle:openjdk:21,php:php:8.3
```

- 各要素は NVD の CPE `cpe:2.3:a:{vendor}:{product}:...` の `vendor`・`product` と、見る版の系列 `version` に当たる
- 各部分は前後の空白を除いて小文字にする。空要素は無視し、重複は1つにまとめる（順序は維持）
- `:` で3つに分かれない、空の部分がある要素が1つでもあるとエラー（全体が exit 1）
- `version` の最後の部分（`.` 区切り）が数字でない要素（例 `1.8.0_431`、`21.x`）もエラー（全体が exit 1）

### 版は系列で指定する

`version` は系列として扱い、「その版以上、最後の部分に1を足した版未満」の範囲を NVD に問い合わせる。上限は `version` の最後の部分（`.` 区切り）に1を足したもの（`8.9` → `8.10`）。

- 細かく書くほど範囲は狭くなる。`10.1.30` と書けば 10.1.30 以上 10.1.31 未満で、ほぼその版だけを見る
- 修正のたびにマイナー版が上がる製品でも、系列で書けば版を書きっぱなしにできる

### 例

| 指定 | 見る範囲 |
| --- | --- |
| `apache:tomcat:10.1` | Apache Tomcat 10.1 以上 10.2 未満 |
| `oracle:jdk:21` | Oracle JDK 21 以上 22 未満 |
| `oracle:openjdk:21` | OpenJDK 21 以上 22 未満 |
| `php:php:8.3` | PHP 8.3 以上 8.4 未満 |

### Java（OpenJDK）の指定

- Oracle の四半期修正（CPU）の CVE は、`oracle:openjdk` では登録されないことが多い。`oracle:jdk` / `oracle:jre` に「影響を受ける最新の版」だけが登録される（例: CVE-2025-21502 は `oracle:jdk:21.0.5`、`oracle:jdk:1.8.0:update431` などで、`oracle:openjdk` には無い）。このため系列で `oracle:jdk` を見ると当たる（2025年1〜4月で `oracle:jdk:21` 系 4件、`oracle:jdk:1.8` 系 3件を確認）
- `oracle:openjdk` には、版の範囲付きで登録される CVE もある（例: CVE-2026-114938 は 21 以上 21.0.13.0.3 以下）
- 推奨は、Java は `oracle:jdk:21,oracle:openjdk:21` のように両方書くこと。同じ CVE が両方に出ても、記録（`seen.json`）は全対象で共有なので、伝えるのは先に書いた対象の1回だけ
- Java 8 は `oracle:jdk:1.8` と書く（NVD では 1.8.0 の表記）
- Adoptium（Temurin）などの OpenJDK ビルドも、この指定で見る
- NVD に `adoptium` という vendor は無い。Temurin は `eclipse:temurin` として CPE 辞書にあるが（版は 20 まで）、OpenJDK の CVE はその名前では登録されていない。確認した CVE では `oracle:jdk`、`oracle:jre`、`oracle:openjdk`、`redhat:build_of_openjdk`、`amazon:corretto` などに登録されていた

### 版の書き方

- 版の範囲で判定されるので、CPE 辞書に載っていない版でも当たる。系列で書けば、CVE ごとの登録の細かい版（`21.0.5` など）も範囲に含まれる
- vendor・product や版の書き方が NVD の登録と違うと、エラーにならず0件になる（気づけない）。新しく対象を足すときは、表記を NVD で調べる
  - NVD の CPE 検索: <https://nvd.nist.gov/products/cpe/search>
  - CPE API: `https://services.nvd.nist.gov/rest/json/cpes/2.0?cpeMatchString=cpe:2.3:a:apache:tomcat`（`apache:tomcat` の部分を vendor:product に替える）

## 動作

1. 期間を決める。`end` = 現在（UTC）、`start` = `end` − `CVE_DAYS` 日
2. `seen.json` を読み、公開日が `start` より前の記録を消す
3. 対象ごとに NVD へ問い合わせる（`virtualMatchString=cpe:2.3:a:{vendor}:{product}`、`versionStart`（including）、`versionEnd`（excluding）、公開日の `start`〜`end`）。問い合わせの間は 6 秒空ける（キー無しの制限が 30 秒に5回のため。最初の前は空けない）
4. 記録に無い CVE（新しい CVE）があれば、対象ごとに話題を1行出し、その CVE を記録に足す
5. 最後に `seen.json` を保存する

`NVD_API_KEY` があれば `apiKey` ヘッダに付けて送る。ただし問い合わせの間隔はキーの有無によらず 6 秒。

## 本文

形式は次のとおり。

```
{product} {version} に影響する新しい CVE が{件数}件。{CVE番号}（{点数}）、{CVE番号}（{点数}）、...
```

- 件数は新しい CVE の数
- CVE は点数の高い順に並べる。点数なしは「（評価なし）」と書き、最後に回す。同点・点数なし同士は NVD の応答の順
- 点数は `9.8`、`10.0` のように小数1桁の表記
- 本文が200文字を超えるときは、収まる最大の先頭の CVE だけを書き、残りを「 ほか◯件」とする
- 1つも収まらないときは、CVE を書かず「ほか◯件」（先頭の空白なし）

### 点数の取り方

1. CVSS の種類を 4.0 → 3.1 → 3.0 → 2 の順に探し、最初に見つかった種類を使う
2. その種類の中では NVD の `Primary` を優先し、無ければ先頭を使う
3. どの種類も無ければ点数なし

## 出力

話題 JSON を、新しい CVE がある対象ごとに1行、標準出力に出す（ログは stderr）。`kind` は `"vuln"`。

| 項目 | 内容 |
| --- | --- |
| `kind` | `vuln` |
| `ref` | `cve:{product}:{version}:{日付}`（日付は実行日、ローカルタイムゾーン） |
| `body` | 上記の本文 |
| `priority` | 新しい CVE の最高点が 9.0 以上 3、7.0 以上 1、それ以外（点数なしのみを含む）0 |
| `expires_at` | 当日の 23:59:59（ローカルタイムゾーン） |

- `expires_at` が当日末なので、日中不在の利用者が聞けるよう、帰宅後の夕方〜夜に実行する想定
- 重複の抑止は `seen.json`（CVE 単位）で行う。`ref` に日付が入るため、`ref` だけでは日をまたぐ重複は防げない

## seen.json

スクリプトの横（`cve_watch.py` と同じディレクトリ）に作られる、伝えた CVE の記録。公開日時は例。

```json
{
 "CVE-2026-114938": "2026-11-20T10:00:00.000"
}
```

- 形式は `{CVE番号: published}`
- 記録は全対象で共有する。同じ CVE が複数の対象に当たっても、伝えるのは先に処理した対象の1回だけ
- 話題に出した CVE だけを記録する。問い合わせに失敗した対象の記録は変えない
- 公開日が期間（`CVE_DAYS` 日）の外になった CVE は、次の実行で消える
- 読めない・形が違う（dict でない、値が文字列でない）ときは空として扱い、stderr にログを出す
- 次の場合は `seen.json` を消す
  - 範囲を一時的に広げて確認した後（記録が残ると、通常の範囲に戻しても伝わらない CVE が出る）
  - 手動実行で見た CVE を、rag-server からも伝えたいとき

## 終了コード

| 状況 | stdout | 終了コード |
| --- | --- | --- |
| 新しい CVE が無い | 空 | 0 |
| 新しい CVE がある | 話題の行 | 0 |
| 対象の問い合わせ・応答の解析に失敗 | 他の対象の出力のみ | 1 |
| 設定が不正（`CVE_TARGETS` 未設定・書式不正、`CVE_DAYS`・`CVE_TIMEOUT` が不正） | 空 | 1 |

失敗した対象は理由を stderr に出して飛ばし（記録も変えない）、他の対象を処理して `seen.json` を保存した後に exit 1 にする。出力済みの行は取り込まれる。

## 注意

- 版は系列で見るため、今使っている細かい版ではすでに直っている CVE も含まれる。直近 `CVE_DAYS` 日に公開されたものだけなので、「その系列に新しい CVE が出た＝版を上げる時期」の知らせとして使う想定
- NVD は、公開から CPE が付くまで数日〜数週間かかることがあり、その間はその CVE は当たらない
- `CVE_DAYS` を短くしすぎると、CPE が遅れて付いた CVE を、公開日が期間外になるまでに拾えず取りこぼす。既定の 30 日程度は残す
- 対象が増えると、問い合わせ間隔（6 秒）の分だけ実行時間が延びる。`timeout` は対象数に応じて余裕を持たせる
- 実行は1日1回で十分

## rag-server への登録（config.toml）

`/path/to` は環境に合わせて置き換える。

```toml
[[server.job]]
name    = "cve_watch"
cron    = "0 0 19 * * *"         # 毎日19時（秒から始まる6フィールド）
cmd     = ["python3", "/path/to/cve_watch/cve_watch.py"]
timeout = 300.0
```

## 単体での確認

```sh
python3 cve_watch.py; echo "exit=$?"
```

標準エラーに `{vendor}:{product}:{version}: cves=N new=M` が対象ごとに出る。実行例（実機の出力。範囲 120 日での実行）。`oracle:jdk:21` と `oracle:openjdk:21` の両方に出た CVE は先の対象（jdk）だけに出て、openjdk は new=0 になっている。

```
$ CVE_DAYS=120 python3 cve_watch.py; echo "exit=$?"
apache:tomcat:10.1: cves=10 new=10
{"kind": "vuln", "ref": "cve:tomcat:10.1:2026-11-28", "body": "tomcat 10.1 に影響する新しい CVE が10件。CVE-2026-65637（9.8）、CVE-2026-65905（9.8）、CVE-2026-65182（9.1）、CVE-2026-68525（9.1）、CVE-2026-65183（8.1）、CVE-2026-66422（8.1）、CVE-2026-68569（8.1）、CVE-2026-65927（7.5） ほか2件", "priority": 3, "expires_at": "2026-11-28T23:59:59+09:00"}
oracle:jdk:21: cves=1 new=1
{"kind": "vuln", "ref": "cve:jdk:21:2026-11-28", "body": "jdk 21 に影響する新しい CVE が1件。CVE-2026-114938（8.1）", "priority": 1, "expires_at": "2026-11-28T23:59:59+09:00"}
oracle:openjdk:21: cves=1 new=0
php:php:8.3: cves=13 new=13
{"kind": "vuln", "ref": "cve:php:8.3:2026-11-28", "body": "php 8.3 に影響する新しい CVE が13件。CVE-2026-109618（9.2）、CVE-2026-109619（9.2）、CVE-2026-91765（7.5）、CVE-2026-17545（6.9）、CVE-2025-14181（6.5）、CVE-2026-91767（6.5）、CVE-2026-91768（6.5）、CVE-2025-1218（5.9） ほか5件", "priority": 3, "expires_at": "2026-11-28T23:59:59+09:00"}
exit=0
```

範囲を広げた確認の後は `seen.json` を消す。

```sh
rm seen.json
```

出力が JSON として正しいか検証する。

```sh
python3 cve_watch.py 2>/dev/null | python3 -c 'import sys,json; [json.loads(l) for l in sys.stdin if l.strip()]'
```

## テスト

`cve_watch` ディレクトリで実行する。ネットワークは不要。

```sh
python -m unittest discover -s tests
```

## ファイル構成

| ファイル | 説明 |
| --- | --- |
| `cve_watch.py` | ジョブ本体 |
| `.env.example` | 設定の例。`.env` にコピーして使う |
| `seen.json` | 伝えた CVE の記録（実行時に作られる） |
| `tests/` | 単体テスト（`helpers.py`、`test_cve_watch.py`、`test_main.py`） |
