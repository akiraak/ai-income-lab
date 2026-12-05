"""レジストリ `20261205-refit63-in-detector`（参考あり・枠の内。rules.md 31 章・記録 dev-loop.md）:
先 10 ／ 20 日ゲート（`fwd.forward_gate`）を、**評価期間の中で 63 営業日ごとに学び直す**検知器 2 本。

- 評価期間（検知器が受け取る `te`）の日付を先頭から 63 営業日ずつのブロックに切る（最後のブロックは短くてよい）。
- ブロック k の初日 b_k に、訓練 ＝ `tr` ＋ 「`te` のうち先 W 日のラベルが b_k より前に確定している行」で
  既存の `fwd.forward_gate(w, …)` を呼び直し、そのブロックの行の買い% だけを返す（標準化・学習器・較正ともブロックごと）。
  - ラベルが確定する日 ＝ その銘柄の W 本あとの行の `ts`（`y_fwd_W` ＝ log(終値 t+W ／ 終値 t)）。評価期間の中に W 本あとの行が無い行は入れない。
    `cli.predict` と同じ決まり（訓練 ＝ ラベルが asof より前に確定している行）。
  - 最初のブロック（b_0 ＝ 評価期間の初日）は `tr` をそのまま渡す ＝ 既存の H1 ／ H3 と同じ呼び出し（パージは分割の側 ＝ 既存の行と同じ）。
    ＝ ブロック長を評価期間より長くすると既存の H1 ／ H3 と bit で同じ（配線の検査 ＝ テスト）。
  - 2 つ目以降のブロックで訓練に足した `te` の行は「ラベルが確定する日 < b_k」を毎回確かめる（破れたら AssertionError で止まる）。
- 列・学習器・較正は `forward_gate` のまま（`ctx["fwd_columns"]`・`ctx["model"]`）。`LEAK_` の列は feats にあればそのまま入る ＝ leak 対照は既存と同じ形。
- 併記（数えない・記録の辞書に残す）: ブロックごとの初日 ・ 訓練の行 ・ 足した評価の行 ・ 上がる割合、
  θ 50 ／ 55 ／ 60 ごとの「ブロックの境目の日に 買い% > θ が前の日から変わった銘柄の数」と「買い% > θ の行の割合」。
  ⚠ 売買の数・保有日率そのものはシミュレーターの出力（実行の記録）から読む。ここに残すのは買い% の側の数だけ。
⚠ 事前固定（レジストリ）: 先の期間 10 ／ 20 日・ブロック長 63 営業日の 1 種類。結果を見て振らない。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない（`fwd.py` は触らない・呼ぶだけ）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ail.detectors import fwd
from ail.features import labels
from ail.registry import register

BLOCK = 63                       # ⚠ 事前固定（レジストリ）。学び直す間隔（営業日）
WINDOWS = {"H1": 10, "H3": 20}   # ⚠ 事前固定（レジストリ）。対の相手 ＝ 既存の H1 ／ H3
THETAS = (50, 55, 60)            # 併記のためだけ（config の θ と同じ 3 水準）
SYMBOL = "symbol"


def name_of(tag: str, w: int) -> str:
    return f"{tag} 先{w}日ゲート（全列・学習・{BLOCK}日ごと学び直し）"


NAMES = {tag: name_of(tag, w) for tag, w in WINDOWS.items()}


def block_rows(te: pd.DataFrame, block: int = BLOCK):
    """(評価期間の日付の並び, 行ごとの日付の番号, 行ごとのブロックの番号)。ブロック ＝ 日付の番号 // block。"""
    ts = pd.to_datetime(te["ts"])
    days = pd.Index(ts.unique()).sort_values()
    pos = np.asarray(days.get_indexer(pd.Index(ts)), dtype=int)
    return days, pos, pos // int(block)


def confirm_dates(te: pd.DataFrame, w: int) -> pd.Series:
    """評価の行ごとの「先 w 日のラベルが確定する日」＝ その銘柄の w 本あとの行の ts。評価期間の中に無ければ NaT。行の位置（0..n−1）の順。"""
    d = pd.DataFrame({"s": te[SYMBOL].to_numpy(), "t": pd.to_datetime(te["ts"]).reset_index(drop=True)})
    d = d.sort_values(["s", "t"], kind="stable")
    conf = d.groupby("s", sort=False)["t"].shift(-int(w))
    return conf.sort_index()


def boundary_switches(symbol, pos, buy, block: int = BLOCK, thetas=THETAS) -> dict:
    """併記: θ ごとに、ブロックの境目の日（各ブロックの初日。最初のブロックを除く）に「買い% > θ」が前の行から変わった銘柄の数。"""
    d = pd.DataFrame({"s": np.asarray(symbol).astype(str), "p": np.asarray(pos, dtype=int), "b": np.asarray(buy, dtype=float)})
    d = d.sort_values(["s", "p"], kind="stable")
    edge = ((d["p"] % int(block) == 0) & (d["p"] > 0)).to_numpy()
    rest = ((d["p"] % int(block) != 0) & (d["p"] > 0)).to_numpy()
    n_edge = int(pd.unique(d["p"].to_numpy()[edge]).size)
    n_rest = int(pd.unique(d["p"].to_numpy()[rest]).size)
    out = {}
    for th in thetas:
        on = (d["b"] > float(th)).astype(float)
        flip = (on.groupby(d["s"], sort=False).diff().abs() > 0).to_numpy()
        n_flip_rest = int((flip & rest).sum())
        out[str(th)] = {"境目の日の切り替え": int((flip & edge).sum()), "境目の日の数": n_edge,
                        "ほかの日の切り替えの1日あたり": round(n_flip_rest / n_rest, 3) if n_rest else None,
                        "買い%がθを超える行の割合": round(float(on.mean()), 4) if len(on) else None}
    return out


def gate_refit(w: int, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict, block: int = BLOCK):
    """先 w 日ゲートをブロックごとに学び直す。戻り値は (買い% 0〜100・te の行数ぶん・te の行の順, 記録)。"""
    block = int(block)
    if block < int(w):
        raise SystemExit(f"⚠ 学び直しのブロック長 {block} が先の期間 {w} より短い（訓練の行のラベルが次のブロックの初日より前に確定しない）")
    if len(te) == 0:
        return fwd.forward_gate(w, tr, te, feats, ctx)
    days, pos, blk = block_rows(te, block)
    n_blocks = int(blk.max()) + 1
    target = f"{labels.SCALE_PREFIX}{w}"
    ts = pd.to_datetime(te["ts"]).reset_index(drop=True)
    conf = confirm_dates(te, w)
    if n_blocks > 1:
        if target not in te:
            raise SystemExit(f"⚠ {target} が評価の行に無い（学び直しの訓練に足せない）。`label_scales` に {w} を入れたテーブルを使う")
        if len(tr) and not (pd.to_datetime(tr["ts"]).max() < days[0]):
            raise SystemExit("⚠ 学び直し: 訓練分割が評価期間より前に無い（walk-forward の分割でだけ使う）")
    buy = np.full(len(te), np.nan)
    doc0, blocks = None, []
    for k in range(n_blocks):
        b = days[k * block]
        idx = np.flatnonzero(blk == k)
        if k == 0:
            tr_k, n_add = tr, 0                      # ⚠ 既存の H1 ／ H3 と同じ訓練（分割の側のパージのまま）
        else:
            add = (conf < b).to_numpy()              # ⚠ NaT（W 本あとの行が無い）は False ＝ 入れない
            if not (bool((conf[add] < b).all()) and bool((ts[add] < b).all())):
                raise AssertionError(f"学び直し: ブロック {k}（初日 {b}）の訓練に、ラベルが初日より前に確定していない行が混ざった")
            n_add = int(add.sum())
            tr_k = pd.concat([tr, te.iloc[np.flatnonzero(add)]], ignore_index=True)
        te_k = te if len(idx) == len(te) else te.iloc[idx]
        bp, doc = fwd.forward_gate(w, tr_k, te_k, feats, ctx)
        buy[idx] = np.asarray(bp, dtype=float)
        if doc0 is None:
            doc0 = doc
        blocks.append({"ブロック": k, "初日": str(pd.Timestamp(b).date()), "評価の行": int(len(idx)), "足した評価の行": n_add,
                       **{key: val for key, val in doc.items() if key != "columns"}})
    doc = {**doc0, "学び直し": {
        "ブロック長": block, "ブロックの数": n_blocks,
        "決まり": "ブロックの初日 b に、tr ＋ te のうちラベルが b より前に確定している行で学び直す（最初のブロックは tr だけ ＝ 既存のゲートと同じ）",
        "blocks": blocks,
        "境目": boundary_switches(te[SYMBOL].to_numpy(), pos, buy, block)}}
    return buy, doc


def _register(tag: str, w: int) -> None:
    @register("detector", name_of(tag, w))
    def _h(tr, te, feats, ctx, _w=w):
        return gate_refit(_w, tr, te, feats, ctx)


for _tag, _w in WINDOWS.items():
    _register(_tag, _w)
