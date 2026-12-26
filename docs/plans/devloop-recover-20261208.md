# 開発ループ: 12/8 の晩に落ちてから 18 晩止まっていたのを戻す・再発を防ぐ

2026-12-26 Sx360（titan へは ssh）・利用者「毎日の処理がエラーメールが来ているのを調べて」→「進めて」

## 1. 目的・背景

12/9（水）〜12/26（土）の 18 晩、開発ループ（titan・毎晩 01:00 PST）がステージ 0 のゲート「作業ツリーが汚れている（未コミット 12 件）」で止まり、毎晩メールが出ていた。発端は 12/8（火）の晩。

起きた順に 1 枚（原因は 1 行の書き損じ・止まり続けた理由はランナーの穴 2 つ）:

```mermaid
flowchart TD
  A["12/8 ステージ 2: 案 expert-trust-online が<br>names.toml の既存の行 EW1 の空白を落とした"] --> B["その案はテストで落ちて捨てられた"]
  B --> C["⚠ 穴 1: names.toml は同じ晩の前の案が<br>先に触っていたので「捨てる」の対象外 ＝ 戻らない"]
  C --> D["ステージ 3: dev_partial_pool_ridge は回り終えた"]
  D --> E["検証結果一覧の再生成で<br>「名前の表記が決まっていない」＝ SystemExit"]
  E --> F["⚠ 穴 2: ランナーごと rc=1 で落ちる<br>＝ ログもコミットも無い・未コミットが残る"]
  F --> G["12/9〜12/26: ゲートが未コミットを見て毎晩止まる"]
```

確かめたこと（2026-12-26・読むだけ）:

- `git diff` ＝ `"EW1 決算の推定日の前営業日から…" = "earn-window-out-a"` が `"EW1決算…"` になっている（HEAD には空白あり）
- その 1 行を戻した写しで、検証結果一覧の全 4,320 行の検証名が引けた（いまは 2 行が引けない）
- 実行 `2026-12-08T01-14-15_dev_partial_pool_ridge` は DB に閉じて入っている（01:14:35 PST）。`ledger.md` は 1,296 行に書き換わったが DB の `ledger_rows` と `ledger_n_trials` は 1,290 のまま
- queue `dev_20261208_2` は 1 本目が `running` のまま・残り 3 本（PP1 の leak・`dev_direct_position_policy` と leak）は未実行
- ランナーは `cli.queue` を同じプロセスで呼ぶ（`_queue.run_queue`）＝ 再生成の `SystemExit` を `except Exception` が拾わない
- 壊したのが expert-trust-online の回だというのは【推測】（壊れた行の真上にこの案の行が足されている・この案のテストは 2 本落ちた）

## 2. 対応方針

### Step 1: 12/8 の半端を戻す（titan）

1. `config/names.toml`: EW1 の行を HEAD の綴りに戻す。捨てられた案 expert-trust-online の行（HG1 2 本・基準線 11 本 × 2 か所）を消す（「その案の変更は全部捨てる」の続き。残すと 2 回目の試行で同じ項目名を足して TOML が壊れうる）
2. テスト: `tests/test_names.py`・`tests/test_catalog.py`・`tests/test_ideas_20261208_partial_pool_ridge.py`
3. queue `dev_20261208_2` の 1 本目を「済み」にする（実行は閉じている ＝ 回し直して同じ識別項目の実行を増やさない）→ 同じコマンドで再開（PP1 の leak・`dev_direct_position_policy` と leak・検証結果一覧の再生成）
4. レジストリ: `cli.devloop register --run … --set …=回した`（2 本）・並べ替えの列（`cli.perm_test --missing`）
5. コミット → push（`main`）

⚠ 数え方は変えない: 回すと決めたのは結果を見る前（`registered_at` 12/7 ・ 12/8 の 01:01 PST）・回したものは全部 `n_trials` に数える・leak 対照を回す。12/8 の晩に予定していた 12 検証のうちの残り。

### Step 2: ランナーの穴 2 つを塞ぐ（テストつき）

- 穴 1: 通らなかった案を捨てるとき、**その案が触る前から未コミットだったファイルも、触る前の中身に戻す**（案の前に中身を控える）
- 穴 2: ステージ 3 の queue が `SystemExit` で止まっても、ランナーは理由を残して先へ進む（ログ・メール・状態）。壊れたままコミットしない

### Step 3（利用者の判断）: 止まった晩が続くときのメール

同じ理由で毎晩止まるとき 2 晩目からは黙る ／ 件名に「N 晩目」を足す、など。決めてから。

## 3. 影響範囲

- titan の作業ツリー・研究の DB（実行 3 本を足す・`ledger_rows` を入れ直す）。本番（13500t）・`prod` には触れない
- `cli/devloop.py`（ステージ 2 の「捨てる」・ステージ 3 の呼び出し）。予測の経路（`cli.build.assemble`・`cli.run.fold_buy_pct`）は触らない

## 4. テスト方針

- Step 1: 上の 3 本 ＋ 再生成の後に `ledger_n_trials` と `ledger.md` の行数が一致すること
- Step 2: `tests/test_devloop*.py` に 2 本足す（先に触られていたファイルが戻ること ／ queue が SystemExit でもランナーが落ちないこと）
