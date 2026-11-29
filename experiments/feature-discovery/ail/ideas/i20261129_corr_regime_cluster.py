"""レジストリ `20261129-corr-regime-cluster`（参考なし・枠の外。記録 dev-loop.md）:
ラベルを使わずに **銘柄どうしの相関の形（日ごとの指標 3 本）** で日を k-means のクラスタに分け、訓練分割でクラスタごとの
翌日リターン（`y`）の平均が正のクラスタの日だけ持つ検知器 CR1（買い% ＝ 100 ／ 0・学習器なし・全銘柄で同じ値）。

- 日ごとの指標（表の `own_ret_1` だけから。その日までの直近 20 本だけを使う ＝ 評価の日の指標も過去の足だけ）:
  1 平均相関（直近 20 日の相関行列の対角の外の平均）／ 2 第 1 固有値の寄与率（相関行列の最大の固有値 ÷ 銘柄数）／
  3 第 1 固有値の寄与率の 20 日変化（2 の今日 − 20 本前）。相関行列は 20 本そろった銘柄だけ・2 銘柄未満の日は欠損。
  ⚠ レジストリの structure は「新しい層 corr_」だが、指標は日ごとに 1 つで全銘柄に同じ値 ＝ 表に列として足さずに検知器の中で作る
  （`ail/features`・`cli/build.py` の `layer_order` を通さない ＝ 表を作り直さない。入力も判定も structure と同じ。
  前例 `i20261125_unsup_regime_cluster` と同じ扱い）。
- k-means: K ＝ 3 ／ 5 ／ 8（⚠ 事前固定・結果を見て選ばない）・シード 0・n_init 10。訓練分割の日だけで欠損の埋め（訓練の中央値）・標準化・fit。
  評価の日は近い中心へ。
- クラスタの符号: 訓練分割の行の `y`（翌日 log リターン）のクラスタごとの平均 ＞ 0 なら 100・それ以外（行が無いクラスタも）0。
  ⚠ 較正しない・ctx の model は呼ばない（Ridge は識別項目の綴りのためだけ）。
- leak 対照: 表に LEAK_ 列があれば、その断面平均を 4 本目の指標として足す（先の値がクラスタを分ける）。
- 記録: クラスタごとの訓練の日数・行数・平均 y・買い%・評価の日数・中心・持つ日の割合。
  `learn_if_null` のため、評価の行のクラスタごとの翌日平均 y も記録する（⚠ 記録だけ ＝ 買い% には使わない。テストが見る）。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

from ail.registry import register

KS = (3, 5, 8)         # ⚠ 事前固定（レジストリ）
SEED = 0
WINDOW = 20            # 相関の観測期間
INDICATORS = ("平均相関20日", "第1固有値の寄与率20日", "第1固有値の寄与率の20日変化")


def name_of(k: int) -> str:
    return f"CR1 相関の形の局面のクラスタごとの翌日平均の符号（k-means・{k}個）"


def _corr_shape(block: np.ndarray) -> tuple[float, float]:
    """直近 WINDOW 本 × 銘柄の行列 → (平均相関, 第 1 固有値 ÷ 銘柄数)。20 本そろい・ばらつきのある銘柄だけ。"""
    ok = np.isfinite(block).all(axis=0)
    x = block[:, ok]
    if x.shape[1] >= 2:
        sd = x.std(axis=0)
        x = x[:, sd > 0]
    n = x.shape[1]
    if n < 2:
        return np.nan, np.nan
    c = np.corrcoef(x, rowvar=False)
    avg = float((c.sum() - n) / (n * (n - 1)))
    lam = float(np.linalg.eigvalsh(c)[-1])
    return avg, lam / n


def day_indicators(df: pd.DataFrame, leak_cols: list[str] | None = None) -> pd.DataFrame:
    """日ごとの指標（index ＝ 日）。窓は過去の足だけ。"""
    ts = pd.to_datetime(df["ts"])
    R = pd.DataFrame({"ts": ts.to_numpy(), "s": df["symbol"].astype(str).to_numpy(),
                      "r": df["own_ret_1"].to_numpy(dtype=float)}).pivot_table(index="ts", columns="s", values="r",
                                                                                    aggfunc="mean").sort_index()
    A = R.to_numpy(dtype=float)
    avg = np.full(len(R), np.nan)
    eig = np.full(len(R), np.nan)
    for t in range(WINDOW - 1, len(R)):
        avg[t], eig[t] = _corr_shape(A[t - WINDOW + 1: t + 1])
    out = pd.DataFrame(index=R.index)
    out[INDICATORS[0]] = avg
    out[INDICATORS[1]] = eig
    out[INDICATORS[2]] = out[INDICATORS[1]] - out[INDICATORS[1]].shift(WINDOW)
    for c in leak_cols or []:
        out[c] = pd.Series(df[c].to_numpy(dtype=float), index=ts.to_numpy()).groupby(level=0).mean().reindex(out.index)
    return out


def regimes(tr, te, feats, k: int):
    """(訓練の行のクラスタ, 評価の行のクラスタ, 記録)。埋め・標準化・k-means は訓練分割の日だけ。"""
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
    return rtr, rte, doc


def signs(ctr: np.ndarray, y: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """クラスタごとの (買い% 100 ／ 0, 平均 y, 数えた行)。行が無いクラスタは 0（持たない）。"""
    pct, mu, cnt = np.zeros(k), np.full(k, np.nan), np.zeros(k, dtype=int)
    for c in range(k):
        v = y[(ctr == c) & np.isfinite(y)]
        cnt[c] = len(v)
        if len(v):
            mu[c] = float(v.mean())
            pct[c] = 100.0 if mu[c] > 0 else 0.0
    return pct, mu, cnt


def cr1(k: int, tr, te, feats, ctx):
    ctr, cte, rdoc = regimes(tr, te, feats, k)
    pct, mu, cnt = signs(ctr, tr["y"].to_numpy(dtype=float), k)
    buy = pct[cte]
    yte = te["y"].to_numpy(dtype=float) if "y" in te else np.full(len(te), np.nan)
    ev = {}
    for c in range(k):                                   # ⚠ 記録だけ（learn_if_null）。買い% には使わない
        v = yte[(cte == c) & np.isfinite(yte)]
        ev[str(c)] = round(float(v.mean()), 7) if len(v) else None
    days_te = pd.Series(buy).groupby(pd.to_datetime(te["ts"]).to_numpy()).first()
    doc = {**rdoc, "columns": ["own_ret_1"] + [c for c in feats if c.startswith("LEAK_")],
           "較正": "なし（訓練分割のクラスタごとの翌日平均の符号で 100 ／ 0）",
           "クラスタごとの数えた行（訓練）": {str(c): int(cnt[c]) for c in range(k)},
           "クラスタごとの平均y（訓練）": {str(c): (None if not np.isfinite(mu[c]) else round(float(mu[c]), 7))
                                           for c in range(k)},
           "クラスタごとの買い%": {str(c): float(pct[c]) for c in range(k)},
           "評価の日で持つ割合": round(float((days_te > 50).mean()), 4) if len(days_te) else None,
           "評価の行のクラスタごとの翌日平均y（記録だけ）": ev}
    return buy, doc


for _k in KS:
    register("detector", name_of(_k))(lambda tr, te, feats, ctx, _k=_k: cr1(_k, tr, te, feats, ctx))
