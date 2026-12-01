"""レジストリ `20261201-unsupervised-regime-cash`（参考なし・枠の外。記録 dev-loop.md）:
ラベルを使わずに **市場の状態 4 本（日ごとに 1 つ・全銘柄で同じ値）** で日を k-means のクラスタに分け、クラスタごとの
訓練分割の「翌日に上がった行の割合」× 100 をそのまま全銘柄共通の買い% にする検知器 RG2（学習器なし）。

- 日ごとの指標（表の `own_ret_1` だけから。その日までの値だけを使う ＝ 評価の日の指標も過去の足だけ）:
  1 指数リターン20日（等ウェイトの断面平均リターンの直近 20 日の和）／ 2 断面の分散（その日の断面の標準偏差）／
  3 平均相関20日（等ウェイト平均の分散から引く近似 ＝ (N²·Var(平均) − Σσ²) ／ ((Σσ)² − Σσ²)。RG1 と同じ式）／
  4 指数のボラティリティ20日（断面平均リターンの直近 20 日の標準偏差）。
  ⚠ structure の「63 本の断面から作った市場の状態」は日ごとに 1 つで全銘柄に同じ値 ＝ 表に列として足さずに検知器の中で作る
  （`ail/features`・`cli/build.py` の `layer_order` を通さない ＝ 表を作り直さない。前例 `i20261125_unsup_regime_cluster`・
  `i20261129_corr_regime_cluster` と同じ扱い）。
- k-means: K ＝ 3 ／ 6（⚠ 事前固定・結果を見て選ばない）・シード 0・n_init 10。訓練分割の日だけで欠損の埋め（訓練の中央値）・標準化・fit。
  評価の日は近い中心へ。
- クラスタの割合: 訓練分割の行の `y`（翌日 log リターン）＞ 0 の割合（行 ＝ 銘柄 × 日 ＝ 「翌日に上がった銘柄の割合」の日をまたいだ平均）。
  行が無いクラスタは 50。
- 買い% ＝ その日のクラスタの割合 × 100。⚠ structure の「較正して」＝ 訓練分割の割合そのものが確率の目盛り（較正の係数は掛けない）。
  ctx の model は呼ばない（Ridge は識別項目の綴りのためだけ）。
- leak 対照: 表に LEAK_ 列があれば、その断面平均を 5 本目の指標として足す（先の値がクラスタを分ける）。
- 記録（`learn_if_null`）: クラスタごとの訓練の日数・行数・割合・評価の日数・中心・買い% の幅・評価の日で買い% が 50 ／ 55 ／ 60 を超える割合・
  **評価の日のクラスタの滞在日数（連続する日数の中央値・平均）**・評価の行のクラスタごとの翌日平均 y（⚠ 記録だけ ＝ 買い% には使わない）。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

from ail.registry import register

KS = (3, 6)            # ⚠ 事前固定（レジストリ）
SEED = 0
WINDOW = 20            # 指標の観測期間
INDICATORS = ("指数リターン20日", "断面の分散", "平均相関20日", "指数のボラティリティ20日")


def name_of(k: int) -> str:
    return f"RG2 市場の状態4本の局面のクラスタごとの翌日の上がる割合（k-means・{k}個）"


def day_indicators(df: pd.DataFrame, leak_cols: list[str] | None = None) -> pd.DataFrame:
    """日ごとの指標（index ＝ 日）。rolling は過去の足だけ。"""
    ts = pd.to_datetime(df["ts"])
    R = pd.DataFrame({"ts": ts.to_numpy(), "s": df["symbol"].astype(str).to_numpy(),
                      "r": df["own_ret_1"].to_numpy(dtype=float)}).pivot_table(index="ts", columns="s", values="r",
                                                                                    aggfunc="mean").sort_index()
    m = R.mean(axis=1)
    out = pd.DataFrame(index=R.index)
    out[INDICATORS[0]] = m.rolling(WINDOW, min_periods=WINDOW).sum()
    out[INDICATORS[1]] = R.std(axis=1)
    sd = R.rolling(WINDOW, min_periods=WINDOW).std()
    sum_var = (sd ** 2).sum(axis=1, min_count=1)
    sum_sd = sd.sum(axis=1, min_count=1)
    n = sd.notna().sum(axis=1).astype(float)
    var_m = m.rolling(WINDOW, min_periods=WINDOW).var()
    den = sum_sd ** 2 - sum_var
    out[INDICATORS[2]] = ((n ** 2) * var_m - sum_var) / den.where(den > 0)
    out[INDICATORS[3]] = m.rolling(WINDOW, min_periods=WINDOW).std()
    for c in leak_cols or []:
        out[c] = pd.Series(df[c].to_numpy(dtype=float), index=ts.to_numpy()).groupby(level=0).mean().reindex(out.index)
    return out


def regimes(tr, te, feats, k: int):
    """(訓練の行のクラスタ, 評価の行のクラスタ, 評価の日のクラスタ, 記録)。埋め・標準化・k-means は訓練分割の日だけ。"""
    lk = [c for c in feats if c.startswith("LEAK_")]
    both = pd.concat([tr, te], ignore_index=True)
    ind = day_indicators(both, lk)
    dtr = np.unique(pd.to_datetime(tr["ts"]).to_numpy())
    dte = np.unique(pd.to_datetime(te["ts"]).to_numpy())
    Itr, Ite = ind.loc[dtr], ind.loc[dte]
    med = Itr.median().fillna(0.0)
    Itr, Ite = Itr.fillna(med), Ite.fillna(med)
    sc = StandardScaler().fit(Itr)
    km = KMeans(n_clusters=k, random_state=SEED, n_init=10).fit(sc.transform(Itr))
    ctr_d = pd.Series(km.labels_.astype(int), index=Itr.index)
    cte_d = pd.Series(km.predict(sc.transform(Ite)).astype(int), index=Ite.index)
    rtr = ctr_d.reindex(pd.to_datetime(tr["ts"]).to_numpy()).to_numpy().astype(int)
    rte = cte_d.reindex(pd.to_datetime(te["ts"]).to_numpy()).to_numpy().astype(int)
    doc = {"K": k, "シード": SEED, "指標": list(INDICATORS) + lk,
           "訓練の日のクラスタ": {str(c): int((ctr_d == c).sum()) for c in range(k)},
           "評価の日のクラスタ": {str(c): int((cte_d == c).sum()) for c in range(k)},
           "中心（標準化）": np.round(km.cluster_centers_, 3).tolist()}
    return rtr, rte, cte_d, doc


def rates(ctr: np.ndarray, y: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """クラスタごとの (y ＞ 0 の割合 × 100, 数えた行)。行が無いクラスタは 50。"""
    pct, cnt = np.full(k, 50.0), np.zeros(k, dtype=int)
    for c in range(k):
        v = y[(ctr == c) & np.isfinite(y)]
        cnt[c] = len(v)
        if len(v):
            pct[c] = 100.0 * float((v > 0).mean())
    return pct, cnt


def run_lengths(labels: np.ndarray) -> list[int]:
    """連続して同じクラスタに居た日数の並び。"""
    if len(labels) == 0:
        return []
    cut = np.flatnonzero(np.diff(labels) != 0) + 1
    edges = np.r_[0, cut, len(labels)]
    return [int(b - a) for a, b in zip(edges[:-1], edges[1:])]


def rg2(k: int, tr, te, feats, ctx):
    ctr, cte, cte_d, rdoc = regimes(tr, te, feats, k)
    pct, cnt = rates(ctr, tr["y"].to_numpy(dtype=float), k)
    buy = pct[cte]
    yte = te["y"].to_numpy(dtype=float) if "y" in te else np.full(len(te), np.nan)
    ev = {}
    for c in range(k):                                   # ⚠ 記録だけ（learn_if_null）。買い% には使わない
        v = yte[(cte == c) & np.isfinite(yte)]
        ev[str(c)] = round(float(v.mean()), 7) if len(v) else None
    runs = run_lengths(cte_d.to_numpy())
    day_buy = pct[cte_d.to_numpy()] if len(cte_d) else np.array([])
    doc = {**rdoc, "columns": ["own_ret_1"] + [c for c in feats if c.startswith("LEAK_")],
           "較正": "訓練分割のクラスタごとの翌日の上がる割合そのもの（係数は掛けない）",
           "クラスタごとの数えた行（訓練）": {str(c): int(cnt[c]) for c in range(k)},
           "クラスタごとの買い%": {str(c): round(float(pct[c]), 4) for c in range(k)},
           "買い%の幅": round(float(pct.max() - pct.min()), 3),
           "評価の日で買い%が超える割合": {str(t): (round(float((day_buy > t).mean()), 4) if len(day_buy) else None)
                                       for t in (50, 55, 60)},
           "評価の日のクラスタの滞在日数": {"中央値": float(np.median(runs)) if runs else None,
                                       "平均": round(float(np.mean(runs)), 3) if runs else None, "回数": len(runs)},
           "評価の行のクラスタごとの翌日平均y（記録だけ）": ev}
    return buy, doc


for _k in KS:
    register("detector", name_of(_k))(lambda tr, te, feats, ctx, _k=_k: rg2(_k, tr, te, feats, ctx))
