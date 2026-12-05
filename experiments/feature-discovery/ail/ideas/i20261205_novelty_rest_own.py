"""レジストリ `20261205-novelty-rest-own`（参考あり・枠の外。記録 dev-loop.md）:
ラベルを 1 度も読まずに、own 列の状態が **訓練の分布からどれだけ遠いか** だけを測り、遠い日だけ休む検知器 NV1 2 本（休む割合 q ＝ 1 割 ／ 2 割）。

- 距離: fold の訓練分割の own_ 列（own_2018 の表では 35 列）を StandardScaler で標準化 → 縮小推定した共分散
  Σ ＝ (1 − a)·S ＋ a·(tr S ／ p)·I（a ＝ 0.1 の 1 種類 ＝ scikit-learn の `ShrunkCovariance` の既定と同じ式・numpy で直接計算）
  → 行ごとのマハラノビス距離の 2 乗（順位しか使わないので 2 乗のまま）。fit は訓練分割だけ・評価の行は当てるだけ。
- 遠い日: その銘柄の直近 252 営業日（その行を含む・前の日だけ）の距離の中での順位（TR1 の `trailing_rank` と同じ作り方）が
  上の q に入った日。評価期間の頭の 252 日ぶんは、訓練の末尾 252 日の距離（同じ 1 回の fit）で埋める。
- 買い% ／ 出口%: 遠い日 ＝ 買い% 0（出口% ＝ 100 − 買い% ＝ 100）・それ以外 ＝ 買い% 100（出口% 0）。0 ／ 100 だけなので θ で数字は変わらない。
  ⚠ **レジストリの structure は「買い% ＝ 100 に固定・出口% ＝ 遠い日に 100」と書いている**が、シミュレーター（`simulate`）は
     未保有の足では買い% だけを読む ＝ 買い% を 100 に固定すると、遠い日が続く間「売る → 翌日買い直す → 売る」の往復になり、
     休む日は遠い日の半分・連続日数は必ず 1 日になる（X1 で見た形）。これは同じ structure の「休む日の割合を先に固定」
     「同じ割合・同じ連続日数の分布で休む日を乱数に置いた基準線」「その日だけ休む（題名）」と両立しない。
     ステージ 2 では **休む日 ＝ 遠い日** になる読み（遠い日の買い% を 0 に）で作った。出口% は structure のとおり（遠い日 100・ほか 0）。
     回す前に決めた読みで、結果を見て変えない。
- 基準線（数えない・登録は model ＝ config の `baselines`）: NV1 の休む日の並びを銘柄ごとに「休む連なり」「持つ連なり」に分け、
  連なりの長さはそのままに順番だけを乱数で入れ替える ＝ 休む日の割合も連続日数の分布も NV1 と同じ。シード 5 本（0〜4）。
- 配線の確かめ: leak 対照の表（feats に `LEAK_` 列がある）では、休む日を **「翌日のリターンが負の日」（LEAK_ 列 ＜ 0）に差し替える**。
  ラベルを使わない検知器は LEAK_ 列を入力に混ぜても跳ねるとは限らないので、休む日 → シミュレーターの配線をこの形で確かめる（structure）。
- 併記（数えない）: 記録に 休む行の割合 ・ 切り替えの回数 ・ 距離と `own_vol_20` の順位相関。
  ⚠ 休んだ日の平均リターンは検知器の中では出さない（評価の y を読まない）＝ 実行が残す `buy_pct.parquet` と y から後で出す。
- 学習器（ctx の model）は呼ばない。config の `model = "Ridge"` は識別項目の表記（レジストリの key_shape）のためだけ。
⚠ 事前固定: N ＝ 252・q ＝ 0.1 ／ 0.2・縮小 0.1（レジストリ）。結果を見て振らない。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler

from ail.ideas import i20261113_score_trailing_rank as trk
from ail.registry import register

N = trk.N              # 252（TR1 ・ TR2 と同じ）
QS = (0.1, 0.2)        # ⚠ 事前固定（レジストリ）。休む割合
SHRINKAGE = 0.1        # ⚠ 事前固定（縮小の強さは 1 種類）
SEEDS = (0, 1, 2, 3, 4)   # 基準線のシード 5 本
VOL_COL = "own_vol_20"    # 併記の相手（直近 20 日のボラティリティ）


def _wari(q: float) -> str:
    return f"{int(round(q * 10))}割"


def name_of(q: float) -> str:
    return f"NV1 訓練の分布から遠い行で休む（own・マハラノビス距離・上の{_wari(q)}）"


def baseline_name_of(q: float, seed: int) -> str:
    return f"遠い日と同じ割合と連続日数で乱数の日に休む（上の{_wari(q)}・シード{int(seed)}）"


NAMES = {q: name_of(q) for q in QS}
BASELINES = {(q, s): baseline_name_of(q, s) for q in QS for s in SEEDS}


def own_columns(feats) -> list[str]:
    cols = [c for c in feats if str(c).startswith("own_")]
    if not cols:
        raise SystemExit("⚠ NV1: feats に own_ の列が無い（距離を作れない）")
    return cols


def shrunk_precision(Z: np.ndarray, shrinkage: float = SHRINKAGE) -> tuple[np.ndarray, np.ndarray]:
    """(平均, 縮小した共分散の逆行列)。Σ ＝ (1 − a)·S ＋ a·(tr S ／ p)·I。"""
    Z = np.asarray(Z, dtype=float)
    loc = Z.mean(axis=0)
    S = np.atleast_2d(np.cov(Z, rowvar=False, bias=True))
    p = S.shape[0]
    mu = float(np.trace(S)) / p
    if not np.isfinite(mu) or mu <= 0.0:
        mu = 1.0                                   # 全部の列が定数（距離は全部 0 になる）
    sig = (1.0 - shrinkage) * S + shrinkage * mu * np.eye(p)
    return loc, np.linalg.pinv(sig, hermitian=True)


def mahalanobis_sq(Z: np.ndarray, loc: np.ndarray, prec: np.ndarray) -> np.ndarray:
    d = np.asarray(Z, dtype=float) - loc
    return np.einsum("ij,jk,ik->i", d, prec, d)


def distances(tr: pd.DataFrame, te: pd.DataFrame, cols: list[str]) -> tuple[np.ndarray, np.ndarray, dict]:
    """(訓練の行の距離², 評価の行の距離², 記録)。fit（標準化・共分散）は訓練分割だけ。欠損は標準化の後に 0（＝ 訓練の平均）。"""
    sc = StandardScaler().fit(tr[cols])
    Ztr = np.nan_to_num(sc.transform(tr[cols]), nan=0.0, posinf=0.0, neginf=0.0)
    Zte = np.nan_to_num(sc.transform(te[cols]), nan=0.0, posinf=0.0, neginf=0.0)
    loc, prec = shrunk_precision(Ztr)
    d_tr = mahalanobis_sq(Ztr, loc, prec)
    d_te = mahalanobis_sq(Zte, loc, prec)
    doc = {"距離": "マハラノビス距離の 2 乗（訓練分割で標準化 ＋ 縮小した共分散）", "縮小": SHRINKAGE, "列の数": len(cols),
           "訓練の距離の中央値": round(float(np.median(d_tr)), 4) if len(d_tr) else None,
           "評価の距離の中央値": round(float(np.median(d_te)), 4) if len(d_te) else None}
    return d_tr, d_te, doc


def _spearman(a, b):
    a = pd.Series(np.asarray(a, dtype=float))
    b = pd.Series(np.asarray(b, dtype=float))
    ok = (a.notna() & b.notna()).to_numpy()
    if ok.sum() < 3:
        return None
    ra, rb = a[ok].rank().to_numpy(), b[ok].rank().to_numpy()
    if ra.std() == 0 or rb.std() == 0:
        return None
    return round(float(np.corrcoef(ra, rb)[0, 1]), 4)


def distance_rank(tr: pd.DataFrame, te: pd.DataFrame, feats) -> tuple[np.ndarray, np.ndarray, dict]:
    """(評価の行の距離², 評価の行の「直近 N 日の距離の中の順位」0〜100, 記録)。頭の N 日ぶんは訓練の末尾の距離で埋める。"""
    cols = own_columns(feats)
    d_tr, d_te, doc = distances(tr, te, cols)
    ts_tr = pd.to_datetime(tr["ts"]).to_numpy()
    tail = np.isin(ts_tr, trk.tail_days(ts_tr)) if len(tr) else np.zeros(0, dtype=bool)
    n_tail = int(tail.sum())
    sym = np.r_[tr["symbol"].to_numpy()[tail], te["symbol"].to_numpy()]
    ts = np.r_[ts_tr[tail], pd.to_datetime(te["ts"]).to_numpy()]
    rank = trk.trailing_rank(sym, ts, np.r_[d_tr[tail], d_te])[n_tail:]
    doc = {**doc, "columns": cols, "N": N, "尻の行": n_tail,
           "距離とown_vol_20の順位相関（評価）": _spearman(d_te, te[VOL_COL]) if VOL_COL in te.columns else None}
    return d_te, rank, doc


def rest_rows(q: float, tr: pd.DataFrame, te: pd.DataFrame, feats) -> tuple[np.ndarray, dict]:
    """(評価の行ごとの「休む」フラグ, 記録)。leak 対照の表では「翌日のリターンが負の日」に差し替える（配線の確かめ）。"""
    _, rank, doc = distance_rank(tr, te, feats)
    far = rank > 100.0 * (1.0 - q)
    leak = sorted(c for c in feats if str(c).startswith("LEAK_"))
    if leak:
        rest = te[leak[0]].to_numpy(dtype=float) < 0.0
        doc = {**doc, "配線の確かめ": f"休む日を {leak[0]} ＜ 0 の行に差し替えた（leak 対照）"}
    else:
        rest = far
    doc = {**doc, "q": q, "遠い行の割合": round(float(far.mean()), 4) if len(far) else None,
           "休む行の割合": round(float(rest.mean()), 4) if len(rest) else None}
    return np.asarray(rest, dtype=bool), doc


def _switches(symbol, ts, rest) -> int:
    d = pd.DataFrame({"s": np.asarray(symbol).astype(str), "t": pd.to_datetime(ts), "b": np.asarray(rest, dtype=float)})
    d = d.sort_values(["s", "t"], kind="stable")
    return int((d.groupby("s", sort=False)["b"].diff().abs() > 0).sum())


def detect(q: float, tr, te, feats, ctx):
    rest, doc = rest_rows(q, tr, te, feats)
    buy = np.where(rest, 0.0, 100.0)
    doc = {**doc, "較正": "なし（遠い日に休む・0 ／ 100）", "学習器": "呼ばない（ラベルを読まない）",
           "出口%": "100 − 買い%（遠い日 100・ほか 0）",
           "切り替えの回数": _switches(te["symbol"].to_numpy(), pd.to_datetime(te["ts"]).to_numpy(), rest) if len(te) else 0}
    return buy, doc


def shuffle_runs(rest, rng) -> np.ndarray:
    """休む ／ 持つの連なりの長さはそのままに、順番だけを入れ替えた並び（休む日の数も連続日数の分布も同じ）。"""
    rest = np.asarray(rest, dtype=bool)
    n = len(rest)
    if n == 0:
        return rest.copy()
    edges = np.flatnonzero(rest[1:] != rest[:-1]) + 1
    starts = np.r_[0, edges]
    lens = np.diff(np.r_[starts, n])
    first = bool(rest[0])
    a = lens[0::2].copy()          # 最初の状態の連なり
    b = lens[1::2].copy()          # もう一方の状態の連なり
    rng.shuffle(a)
    rng.shuffle(b)
    if len(a) == len(b) and len(a) > 0 and rng.random() < 0.5:   # 本数が同じなら、どちらの状態から始めるかも乱数で
        first = not first
        a, b = b, a
    out = np.empty(n, dtype=bool)
    pos = 0
    for i in range(len(a) + len(b)):
        length = int((a if i % 2 == 0 else b)[i // 2])
        out[pos:pos + length] = first if i % 2 == 0 else (not first)
        pos += length
    return out


def random_rest(q: float, seed: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線: NV1（同じ q）の休む日の並びを銘柄ごとに連なりの順番だけ入れ替える。戻り値は ＋1（持つ）／ −1（休む）。"""
    rest, _ = rest_rows(q, tr, te, feats)
    base = int(ctx.get("seed", 0)) if hasattr(ctx, "get") else 0
    first_day = pd.Timestamp(pd.to_datetime(te["ts"]).min()) if len(te) else ""
    rng = np.random.default_rng(zlib.crc32(f"{base}|{q}|{int(seed)}|{first_day}".encode("utf-8")))
    d = pd.DataFrame({"s": te["symbol"].to_numpy().astype(str), "t": pd.to_datetime(te["ts"]).to_numpy(), "r": rest})
    d["_i"] = np.arange(len(d))
    d = d.sort_values(["s", "t", "_i"], kind="stable")
    out = np.zeros(len(d), dtype=bool)
    idx = d["_i"].to_numpy()
    r = d["r"].to_numpy(dtype=bool)
    start = 0
    for n in d.groupby("s", sort=False).size().to_numpy():
        out[idx[start:start + n]] = shuffle_runs(r[start:start + n], rng)
        start += n
    return np.where(out, -1.0, 1.0)


for _q, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _q=_q: detect(_q, tr, te, feats, ctx))

for (_q, _s), _name in BASELINES.items():
    register("model", _name)(lambda tr, te, feats, ctx, _q=_q, _s=_s: random_rest(_q, _s, tr, te, feats, ctx))
