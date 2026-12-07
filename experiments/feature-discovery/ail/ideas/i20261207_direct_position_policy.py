"""レジストリ `20261207-direct-position-policy`（参考あり・枠の外。rules.md 31 章・記録 dev-loop.md）:
方向を当てず、**費用を引いた損益そのものを目的関数にして「持つ割合」を直接学ぶ**検知器 DP1 2 本（前日の持ち高の項 あり ／ なし）。

- 持つ割合 p_t ＝ σ(w・x_t ＋ u・p_{t−1} ＋ b)。係数は全銘柄で共通・p は銘柄ごとに時刻の順で計算し、どの銘柄も頭の p_{−1} は 0。
  「なし」は u ＝ 0 に固定。x ＝ 訓練分割で標準化した own 35 列（損切りのための `own_trend*` は見ない。`LEAK_` の列は feats にあればそのまま入る）。
- 訓練分割で 平均（p_t × y_t − 片道の費用 × |p_t − p_{t−1}|）− L2 × (|w|² ＋ u²) を最大にする（単位は bp/行。b に罰は掛けない）。
  y ＝ 翌日の log リターン（`y`）。片道の費用 ＝ シミュレーターと同じ取り方 ＝ 往復 5bp の半分の 2.5bp（`simulate` の `half`）。
  ⚠ シミュレーターの末尾の強制清算の費用は目的関数に入れない（レジストリの式のまま）。
- 最適化は L-BFGS（勾配は手で書いた逆伝播）。|d| は sqrt(d² ＋ ε²) − ε でなめらかにする（併記の目的関数の値は本物の |d| で計算する）。
  初期値は w ＝ 0・u ＝ 0・b ＝ 3（p ≈ 0.95 ＝ ほぼ全部持つ）。乱数は使わない ＝ シードに依らず同じ答え。
- 買い% ＝ 100 × p_t。較正は通さない・出口% は返さない（シミュレーターの既定 ＝ 100 − 買い%）。学習器（config の `model`）は呼ばない。
- 併記（数えない・採否に使わない・買い% には入らない）: 訓練の損益と「全部持つ」の損益の差 ・ p の分布 ・ p > 0.5 の割合 ・
  p > 0.5 の日と以下の日の翌日リターンの差。θ ごとの保有日率と取引回数はシミュレーターの出力（実行の記録）から読む。
⚠ 事前固定（下の定数）: L2 0.1 ・ 反復 200 ・ 初期値 ・ ε 0.01。訓練の末尾で選ばない・結果を見て振らない。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit
from sklearn.preprocessing import StandardScaler

from ail.features import trend
from ail.registry import register

COST_BP = 5.0            # ⚠ 往復の費用（シミュレーターの既定 ・ config の cost_bp と同じ）
HALF_BP = COST_BP / 2.0  # 片道（`simulate` の half と同じ取り方）
L2 = 0.1                 # ⚠ 事前固定。罰の強さ（bp/行。x は標準化済み）
MAX_ITER = 200           # ⚠ 事前固定。L-BFGS の反復の上限
B0 = 3.0                 # ⚠ 事前固定。b の初期値（σ(3) ≈ 0.95 ＝ ほぼ全部持つ）
EPS = 0.01               # ⚠ 事前固定。|d| をなめらかにする幅
NAMES = {True: "DP1 費用を引いた損益が最大になる持つ割合を直接学ぶ（own・学習・前日の持ち高あり）",
         False: "DP1 費用を引いた損益が最大になる持つ割合を直接学ぶ（own・学習・前日の持ち高なし）"}


def input_columns(feats) -> list[str]:
    cols = [c for c in feats if str(c).startswith("LEAK_")
            or (str(c).startswith("own_") and not str(c).startswith(f"{trend.PREFIX}trend"))]
    if not any(c.startswith("own_") for c in cols):
        raise SystemExit("⚠ DP1: feats に own_ の列が無い")
    return cols


class Layout:
    """行 ↔ (銘柄の中で何本目か, 銘柄) の対応。短い銘柄は後ろを埋める（mask ＝ 0）ので、持ち高が銘柄の境目を越えない。"""

    def __init__(self, symbol, ts):
        code, uniq = pd.factorize(np.asarray(symbol))
        order = np.lexsort((pd.DatetimeIndex(pd.to_datetime(ts)).asi8, code))
        c = code[order]
        start = np.searchsorted(c, np.arange(len(uniq)))
        self.row = np.empty(len(code), dtype=int)
        self.row[order] = np.arange(len(code)) - start[c]
        self.col = code
        self.shape = (int(self.row.max()) + 1 if len(code) else 0, len(uniq))
        self.mask = self.grid(np.ones(len(code)))

    def grid(self, v) -> np.ndarray:
        g = np.zeros(self.shape)
        g[self.row, self.col] = v
        return g

    def flat(self, g) -> np.ndarray:
        return g[self.row, self.col]


def positions(z: np.ndarray, u: float, lay: Layout) -> np.ndarray:
    """z ＝ w・x ＋ b（行ごと）→ 持つ割合の格子 (本, 銘柄)。頭の前日の持ち高は 0。"""
    Z = lay.grid(z)
    if u == 0.0:
        return expit(Z) * lay.mask
    P = np.zeros_like(Z)
    prev = np.zeros(Z.shape[1])
    for k in range(Z.shape[0]):
        prev = expit(Z[k] + u * prev)
        P[k] = prev
    return P * lay.mask


def _previous(P: np.ndarray) -> np.ndarray:
    return np.vstack([np.zeros((1, P.shape[1])), P[:-1]])


def net_bp(P: np.ndarray, Y: np.ndarray, lay: Layout) -> float:
    """費用を引いた損益の平均（bp/行・罰なし・本物の |d|）。Y は log リターンの格子。"""
    d = np.abs(P - _previous(P)) * lay.mask
    return float((P * Y * lay.mask * 1e4 - HALF_BP * d).sum() / lay.mask.sum())


def loss_grad(theta: np.ndarray, X: np.ndarray, Y: np.ndarray, lay: Layout, memory: bool):
    """最小化する値（− 目的関数。bp/行）と勾配。theta ＝ [w..., b]（memory なら末尾に u）。"""
    m = X.shape[1]
    w, b, u = theta[:m], theta[m], (float(theta[m + 1]) if memory else 0.0)
    n, M = lay.mask.sum(), lay.mask
    P = positions(X @ w + b, u, lay)
    prev = _previous(P)
    D = (P - prev) * M
    R = np.sqrt(D * D + EPS * EPS)
    value = (P * Y * 1e4 - HALF_BP * (R - EPS)).sum() / n - L2 * (float(w @ w) + u * u)   # 埋めた所は P ＝ 0 ・ R ＝ ε で 0
    S = HALF_BP * D / R                       # 費用の傾き（埋めた所は 0）
    A = (Y * 1e4 - S) * M                     # p_k が自分の日に効くぶん
    A[:-1] += S[1:]                           # p_k が翌日の切り替えに効くぶん
    slope = P * (1.0 - P)
    if u != 0.0:
        for k in range(A.shape[0] - 2, -1, -1):
            A[k] += u * slope[k + 1] * A[k + 1]   # 前日の持ち高の項を通って翌日以降に効くぶん
    dz = A * slope * M / n
    v = lay.flat(dz)
    grad = np.concatenate([X.T @ v - 2.0 * L2 * w, [v.sum()]])
    if memory:
        grad = np.append(grad, float((dz * prev).sum()) - 2.0 * L2 * u)
    return -float(value), -grad


def fit_policy(X: np.ndarray, y: np.ndarray, lay: Layout, memory: bool):
    """(w, b, u, 記録)。"""
    m = X.shape[1]
    theta0 = np.zeros(m + (2 if memory else 1))
    theta0[m] = B0
    res = minimize(loss_grad, theta0, args=(X, lay.grid(y), lay, memory), jac=True, method="L-BFGS-B",
                   options={"maxiter": MAX_ITER})
    if not np.isfinite(res.x).all():
        raise SystemExit("⚠ DP1: 係数が有限でない")
    doc = {"反復": int(res.nit), "収束": bool(res.success), "罰こみの目的関数bp": round(-float(res.fun), 4)}
    return res.x[:m], float(res.x[m]), (float(res.x[m + 1]) if memory else 0.0), doc


def _share_and_gap(p: np.ndarray, y: np.ndarray) -> dict:
    ok = np.isfinite(y)
    hold = p > 0.5
    a, b = y[ok & hold], y[ok & ~hold]
    return {"持つ日（p>0.5）の平均bp": round(float(a.mean()) * 1e4, 3) if len(a) else None,
            "休む日の平均bp": round(float(b.mean()) * 1e4, 3) if len(b) else None,
            "差bp": round(float(a.mean() - b.mean()) * 1e4, 3) if len(a) and len(b) else None}


def _distribution(p: np.ndarray) -> dict:
    if not len(p):
        return {}
    return {"分位": {str(q): round(float(np.percentile(p, q)), 4) for q in (1, 5, 25, 50, 75, 95, 99)},
            "p>0.5 の割合": round(float((p > 0.5).mean()), 4)}


def detect(memory: bool, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx):
    """戻り値は (買い% 0〜100・te の行数ぶん・te の行の順, 記録)。"""
    cols = input_columns(feats)
    tr = tr.loc[tr["y"].notna().to_numpy()]
    sc = StandardScaler().fit(tr[cols])
    Xtr, Xte = np.asarray(sc.transform(tr[cols]), dtype=float), np.asarray(sc.transform(te[cols]), dtype=float)
    ytr = tr["y"].to_numpy(dtype=float)
    ltr, lte = Layout(tr["symbol"], tr["ts"]), Layout(te["symbol"], te["ts"])
    w, b, u, fit_doc = fit_policy(Xtr, ytr, ltr, memory)
    Ptr = positions(Xtr @ w + b, u, ltr)
    p = lte.flat(positions(Xte @ w + b, u, lte))      # ⚠ 評価の y は読まない（特徴量だけから順に計算する）
    learned, full = net_bp(Ptr, ltr.grid(ytr), ltr), net_bp(ltr.mask, ltr.grid(ytr), ltr)
    ptr = ltr.flat(Ptr)
    doc = {"columns": cols, "較正": "なし（持つ割合がそのまま買い%）", "前日の持ち高の項": "あり" if memory else "なし",
           "片道の費用bp": HALF_BP, "L2": L2, "反復の上限": MAX_ITER, "bの初期値": B0, "訓練の行": int(len(tr)),
           "b": round(b, 5), "u": round(u, 5), "係数": {c: round(float(v), 5) for c, v in zip(cols, w)}, **fit_doc,
           "訓練の損益bp": round(learned, 4), "訓練の全部持つ損益bp": round(full, 4), "訓練の差bp": round(learned - full, 4),
           "訓練のp": {**_distribution(ptr), **_share_and_gap(ptr, ytr)}, "評価のp": _distribution(p)}
    if "y" in te.columns and len(te):                # 併記だけ（買い% ができた後に読む）
        doc["評価のp"].update(_share_and_gap(p, te["y"].to_numpy(dtype=float)))
    return 100.0 * p, doc


for _m, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _m=_m: detect(_m, tr, te, feats, ctx))
