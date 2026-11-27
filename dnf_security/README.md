# dnf_security

rag-server の定期ジョブ（`[[server.job]]`）。`dnf updateinfo list --security --json`（dnf5、Fedora）で未適用のセキュリティ勧告を取り、まとめた話題 JSON を標準出力へ最大1行出す。

- 見るのは未適用のセキュリティ勧告。ドメインや TLS 証明書の期限ではない（それぞれ `domain_expiry`、`cert_expiry`）
- LLM は使わない。要約はテンプレート

## 動作環境

- Linux (Fedora)
- Python 3（標準ライブラリのみ）
- `dnf`（dnf5）
- 一般ユーザーで動作確認済み。dnf がメタデータを取得するため、数十秒かかることがある

## 設置

1. ディレクトリごと配置する（例: `/opt/agent/jobs/dnf_security/`）
2. rag-server の `config.toml` の `[server.topics]` の `kinds` に `"vuln"` を追加する（ユーザー作業）

`.env` や環境変数による設定は無い（設定項目なし）。状態ファイルも持たない。

## 動作

1. `dnf updateinfo list --security --json` を実行する
2. 行を勧告番号（`name`）でまとめる。1つの勧告に複数パッケージの行があるため
3. 勧告の件数・深刻度・パッケージ名から本文を作り、話題を1行出す

- 深刻度は勧告の最初の行の値
- 代表のパッケージ名は、その勧告内で一番短いパッケージ名（同じ長さなら先に出たもの）。パッケージ名は nevra を後ろから `-` で2回切った先頭部分（`abrt-addon-ccpp-2.17.9-1.fc43.x86_64` なら `abrt-addon-ccpp`）

## 本文

形式は次のとおり。

```
セキュリティ更新が{件数}件（Critical {n}、Important {n}）。{名前}、{名前}、... ほか{N}件
```

- 件数は勧告の数
- 内訳は Critical と Important のみ。0件の深刻度は書かない。どちらも無ければ「（Moderate 以下）」だけを書く
- 名前は Critical の勧告 → Important の勧告の順に並べ、それぞれ出た順。同じ名前は1回だけ（重複除去）。Moderate 以下の勧告の名前は書かない
- 本文が200文字を超えるときは、収まる最大の先頭の名前だけを書き、残りを「 ほか◯件」とする。◯は、重複除去後の書ききれなかった名前の数
- 名前が1つも収まらないときは、名前を書かず「ほか◯件」（先頭の空白なし）

| 状況 | body 例 |
| --- | --- |
| Critical・Important あり | セキュリティ更新が4件（Critical 1、Important 2）。kernel、openssl、curl |
| Important のみ | セキュリティ更新が2件（Important 2）。openssl、curl |
| Moderate 以下のみ | セキュリティ更新が2件（Moderate 以下）。 |

## 出力

話題 JSON を1行、標準出力に出す（ログは stderr）。`kind` は `"vuln"`。

| 項目 | 内容 |
| --- | --- |
| `kind` | `vuln` |
| `ref` | `dnf_security:` + 勧告番号の組の sha1 の先頭12文字 |
| `body` | 上記の本文 |
| `priority` | Critical あり 3、Important あり 1、それ以外 0 |
| `expires_at` | 当日の 23:59:59（ローカルタイムゾーン） |

- `ref` は、勧告番号を並べ替えて `,` で連結した文字列の sha1（16進）の先頭12文字。同じ組なら順番によらず同じ値
- rag-server は `(kind, ref)` で重複を判定する。同じ勧告の組なら二度と話題にならない
- 新しい勧告が増える、または一部を適用して組が変わると `ref` が変わり、全体のまとめを改めて出す（「残り◯件」に相当する）
- 状態ファイルはジョブ側に無い。重複の抑止は `ref` と rag-server に任せている
- `expires_at` が当日末なので、日中不在の利用者が聞けるよう、帰宅後の夕方〜夜に実行する想定

## 終了コード

| 状況 | stdout | 終了コード |
| --- | --- | --- |
| 勧告が0件 | 空 | 0 |
| 勧告がある | 話題の1行 | 0 |
| dnf の起動失敗・終了コード非0・出力の形が不正 | 空（話題なし） | 1 |

出力の形が不正とは、JSON として読めない、list でない、要素が `name`・`severity`・`nevra`（いずれも文字列）を持つ dict でない場合。理由は stderr に出る。

## rag-server への登録（config.toml）

`/path/to` は環境に合わせて置き換える。

```toml
[[server.job]]
name    = "dnf_security"
cron    = "0 0 19 * * *"         # 毎日19時（秒から始まる6フィールド）
cmd     = ["python3", "/path/to/dnf_security/dnf_security.py"]
timeout = 300.0
```

dnf のメタデータ取得に時間がかかることがあるため、`timeout` は余裕を持たせる。

## 単体での確認

```sh
python3 dnf_security.py; echo "exit=$?"
```

標準エラーに `security advisories: N` が出る。実行例（実機の出力）:

```
$ python3 dnf_security.py; echo "exit=$?"
security advisories: 92
{"kind": "vuln", "ref": "dnf_security:3430ab986dd8", "body": "セキュリティ更新が92件（Critical 5、Important 28）。ca-certificates、samba、mod_http2、php、python3-pillow、abrt、bind-libs、brotli、composer、dnf5、firefox、flatpak、libwinpr、gegl04、libgs、glib-networking、iperf3 ほか16件", "priority": 3, "expires_at": "2026-11-28T23:59:59+09:00"}
exit=0
```

出力が JSON として正しいか検証する。

```sh
python3 dnf_security.py 2>/dev/null | python3 -c 'import sys,json; [json.loads(l) for l in sys.stdin if l.strip()]'
```

## テスト

`dnf_security` ディレクトリで実行する。`dnf` は不要（subprocess をモックしている）。

```sh
python -m unittest discover -s tests
```

## ファイル構成

| ファイル | 説明 |
| --- | --- |
| `dnf_security.py` | ジョブ本体 |
| `tests/` | 単体テスト（`helpers.py`、`test_dnf_security.py`、`test_main.py`） |
