"""レジストリ `20261202-path-cluster-regime`（参考なし・枠の外。記録 dev-loop.md）:
過去 60 日の値動きの形を **ラベルを見ずに k-means でクラスタに分け**、クラスタごとの訓練分割の「先 20 日リターンの平均 − 訓練全体の平均」を、
訓練分割の中の順位で 0〜100 に写して買い% にする検知器 PF1（k ＝ 4 ／ 8 ／ 16・学習器なし）。

- 形: 表の `own_seq60_r0..r59`（r0 ＝ 足 i のリターン）を古い順に累積した 60 点を、行ごとに z スコア（平均 0・標準偏差 1）にする
  ＝ 20261107 の P1（`path-kmeans8`）と同じ読み（水準と振れ幅を消して形だけを残す。標準偏差 0 の行は 0 の並び）。
- k-means: K ＝ 4 ／ 8 ／ 16（⚠ 事前固定・結果を見て選ばない）・シード 0・n_init 10。訓練分割の行だけで fit（ラベルは見ない）。評価の行は近い重心へ。
- 先 20 日リターン: 訓練分割の行ごとに、同じ銘柄の **訓練分割の中の** 次の 20 本の `y`（翌日 log リターン）の和 ＝ y_fwd_20。
  20 本そろわない行（訓練の終わりの 19 本）は数えない（評価の y を読まない ＝ テーブルに `y_fwd_20` の列は要らない）。
- クラスタの差 ＝ クラスタの中の数えた行の平均 − 訓練全体の数えた行の平均（数える行が 0 のクラスタは 0 ＝ 全体と同じ）。
- 買い% ＝ クラスタの差を、訓練分割の行の差の分布の中の順位（中央順位 ＝ (＜ の数 ＋ ≦ の数) ÷ 2 ÷ 行数 × 100）で 0〜100 に写したもの
  （レジストリの「順位で 0〜100 に写す」をこの読みで事前固定 ＝ 20261124 の A1 と同じ式）。
  ⚠ 較正しない・ctx の model は呼ばない（config の Ridge は識別項目の表記のためだけ）。
- leak 対照: 表に LEAK_ 列があれば、訓練分割で標準化した LEAK_ 列を √60 倍して k-means の入力に足す（P1 と同じ ＝ クラスタの割り当てに先の値を混ぜる）。
- 記録: クラスタごとの訓練の行数・数えた行・差・買い%・評価の行の分布・買い% の幅・評価の行で買い% が 50 ／ 55 ／ 60 を超える割合。
  `learn_if_null`（写さないのか・差が小さいのか）のため、クラスタごとの翌日平均 y（訓練 ／ 評価）も記録する
  （⚠ 記録だけ ＝ 買い% には使わない。テストが見る）。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans

from ail.features import seq
from ail.registry import register

KS = (4, 8, 16)        # ⚠ 事前固定（レジストリ）
SEED = 0
FWD = 20               # 先 20 日
THETAS = (50, 55, 60)  # 記録に出す水準（config の thresholds と同じ）


def name_of(k: int) -> str:
    return f"PF1 60日の形のクラスタごとの先20日平均の順位（k-means・{k}個）"


def paths(df: pd.DataFrame, cols: list[str]) -> np.ndarray:
    """(行, 60) の形。cols は新しい順（r0..r59）。古い順に累積して行ごとに z スコア（P1 と同じ式）。"""
    r = df[cols].to_numpy(dtype=float)[:, ::-1]
    r = np.nan_to_num(r, nan=0.0)
    p = np.cumsum(r, axis=1)
    mu = p.mean(1, keepdims=True)
    sd = p.std(1, keepdims=True)
    return np.where(sd > 0, (p - mu) / np.where(sd > 0, sd, 1.0), 0.0)


def leak_block(tr: pd.DataFrame, te: pd.DataFrame, feats) -> tuple[np.ndarray, np.ndarray]:
    lk = [c for c in feats if c.startswith("LEAK_")]
    if not lk:
        return np.zeros((len(tr), 0)), np.zeros((len(te), 0))
    a, b = tr[lk].to_numpy(dtype=float), te[lk].to_numpy(dtype=float)
    mu, sd = np.nanmean(a, 0), np.nanstd(a, 0)
    sd = np.where(sd > 0, sd, 1.0)
    w = np.sqrt(seq.WINDOW)
    return np.nan_to_num((a - mu) / sd) * w, np.nan_to_num((b - mu) / sd) * w


def clusters(tr, te, feats, k: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """(訓練の行のクラスタ, 評価の行のクラスタ, 使った列)。fit は訓練分割の行だけ。"""
    cols = seq.window_columns(feats)
    ltr, lte = leak_block(tr, te, feats)
    km = KMeans(n_clusters=k, random_state=SEED, n_init=10).fit(np.hstack([paths(tr, cols), ltr]))
    cte = km.predict(np.hstack([paths(te, cols), lte])).astype(int) if len(te) else np.zeros(0, dtype=int)
    lk = [c for c in feats if c.startswith("LEAK_")]
    return km.labels_.astype(int), cte, cols + lk


def forward_sum(tr: pd.DataFrame, h: int = FWD) -> np.ndarray:
    """訓練分割の行ごとの「同じ銘柄の訓練分割の中の次の h 本の y の和」（そろわなければ NaN）。"""
    d = pd.DataFrame({"s": tr["symbol"].astype(str).to_numpy(), "ts": tr["ts"].to_numpy(),
                      "y": tr["y"].to_numpy(dtype=float), "_i": np.arange(len(tr))})
    d = d.sort_values(["s", "ts"], kind="mergesort")
    fwd = d.groupby("s", sort=False)["y"].transform(
        lambda y: y[::-1].rolling(h, min_periods=h).sum()[::-1])
    out = np.full(len(tr), np.nan)
    out[d["_i"].to_numpy()] = fwd.to_numpy(dtype=float)
    return out


def cluster_diffs(ctr: np.ndarray, fwd: np.ndarray, k: int) -> tuple[float, np.ndarray, np.ndarray]:
    """(訓練全体の平均, クラスタごとの「平均 − 全体の平均」, 数えた行)。数える行が 0 のクラスタの差は 0。"""
    ok = np.isfinite(fwd)
    base = float(fwd[ok].mean()) if ok.any() else 0.0
    diff, cnt = np.zeros(k), np.zeros(k, dtype=int)
    for c in range(k):
        v = fwd[(ctr == c) & ok]
        cnt[c] = len(v)
        if len(v):
            diff[c] = float(v.mean()) - base
    return base, diff, cnt


def rank_pct(diff: np.ndarray, ctr: np.ndarray, k: int) -> np.ndarray:
    """クラスタごとの買い% ＝ クラスタの差の、訓練分割の行の差の分布の中の中央順位 × 100。"""
    row = diff[ctr]
    n = len(row)
    if n == 0:
        return np.full(k, 50.0)
    out = np.empty(k)
    for c in range(k):
        lt = float((row < diff[c]).sum())
        le = float((row <= diff[c]).sum())
        out[c] = 100.0 * (lt + le) / (2.0 * n)
    return out


def _mean_by(c_arr: np.ndarray, y: np.ndarray, k: int) -> dict:
    out = {}
    for c in range(k):
        v = y[(c_arr == c) & np.isfinite(y)]
        out[str(c)] = round(float(v.mean()), 7) if len(v) else None
    return out


def pf1(k: int, tr, te, feats, ctx):
    ctr, cte, cols = clusters(tr, te, feats, k)
    fwd = forward_sum(tr)
    base, diff, cnt = cluster_diffs(ctr, fwd, k)
    pct = rank_pct(diff, ctr, k)
    buy = pct[cte]
    ytr = tr["y"].to_numpy(dtype=float)
    yte = te["y"].to_numpy(dtype=float) if "y" in te else np.full(len(te), np.nan)
    doc = {"columns": cols, "K": k, "シード": SEED, "先の日数": FWD,
           "較正": "なし（訓練分割のクラスタごとの先20日平均と全体の平均の差の順位）",
           "訓練の行のクラスタ": {str(c): int((ctr == c).sum()) for c in range(k)},
           "クラスタごとの数えた行（訓練）": {str(c): int(cnt[c]) for c in range(k)},
           "訓練全体の先20日平均": round(base, 7),
           "クラスタごとの先20日平均との差": {str(c): round(float(diff[c]), 7) for c in range(k)},
           "クラスタごとの買い%": {str(c): round(float(pct[c]), 4) for c in range(k)},
           "評価の行のクラスタ": {str(c): int((cte == c).sum()) for c in range(k)},
           "買い%の幅": round(float(pct.max() - pct.min()), 3),
           "評価の行で買い%が水準を超える割合": {str(t): (round(float((buy > t).mean()), 4) if len(buy) else None) for t in THETAS},
           # ⚠ 下の 2 つは記録だけ（learn_if_null・leak の確かめ）。買い% には使わない
           "クラスタごとの翌日平均y（訓練・記録だけ）": _mean_by(ctr, ytr, k),
           "クラスタごとの翌日平均y（評価・記録だけ）": _mean_by(cte, yte, k)}
    return buy, doc


for _k in KS:
    register("detector", name_of(_k))(lambda tr, te, feats, ctx, _k=_k: pf1(_k, tr, te, feats, ctx))
