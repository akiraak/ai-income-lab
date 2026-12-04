"""レジストリ `20261204-analog-regime-knn`（参考なし・枠の外。記録 dev-loop.md）:
ラベルを使わずに **日ごとの断面の要約（18 成分）** を作り、要約が似ている過去の日（訓練分割の中の近い K 日・互いに 20 営業日より
離れた日だけ）の「その後の先 20 日に上がった割合」を Platt 較正して銘柄ごとの買い% にする検知器 AK1（学習器なし・近傍法）。

⚠ `20261127-cs-state-analog-knn`（KN1）との違い（KN1 は 1 ビットも変えない ＝ 部品 `_keys` ／ `_num` ／ `forward_up` を呼ぶだけ）:
  状態の材料（表の own 列 9 本の断面の中央値と四分位の幅）／ 近い日の間引き ／ K は切り捨て ／ 割合を較正する。

- 状態（日ごとに 1 本・全銘柄で同じ値）: 表の `own_ret_{5,20,60}`・`own_vol_{5,20,60}`・`own_vratio_{5,20,60}`（どれも足 i までしか見ない列）の、
  その日の全銘柄の **中央値** と **四分位の幅（75% 点 − 25% 点）** ＝ 9 × 2 ＝ 18 成分。⚠ 表に列として足さない（検知器の中で日ごとに集約する ＝
  `ail/features`・`cli/build.py` を通さない・表を作り直さない）。
- 標準化: 訓練分割の日の平均と標準偏差（評価の日で欠けた成分は訓練の平均 ＝ 0）。
- 候補の日: 訓練分割の日のうち、状態が全成分そろい、先 20 日が訓練分割の中で確定している日（＝ 訓練の終わりの 19 日は候補にならない。
  評価の y を読まない。先 20 日 ＝ 同じ銘柄の訓練分割の中の次の 20 本の y の和 ＝ KN1 と同じ。⚠ own_2018 の表に y_fwd_20 の列は無い）。
- 近い日: K ＝ floor(√訓練分割の日数)（⚠ 1 水準・事前固定）。距離はユークリッド。距離の小さい順に取り、**既に取った日から 20 営業日以内
  （訓練分割の日の並びで |差| ≤ 20）の日は飛ばす**（＝ 互いに 20 営業日以内の日は近いほう 1 つ）。候補が尽きたら K 日に届かなくてもそこで終わる。
- 割合 ＝ 近い日のうち、その銘柄の先 20 日が正だった日の割合（0〜1）。その銘柄の値が 1 つも無ければ、その日々の全銘柄の割合。
- 較正（Platt。`ail.models.calibrate.fit_from_predictions` を呼ぶだけ ＝ 13-2 と同じ計算）: 候補の日の **末尾 10%** を較正の日にし、
  その最初の日より 20 営業日以上前の候補の日だけから同じ規則（同じ K・同じ間引き）で割合を引く ＝ (割合, その銘柄の先 20 日が正か) の対で fit。
  ⚠ 訓練分割の内側だけ。較正の日が 5 日に満たない ／ 前の候補が無いときは較正せず 100 × 割合（記録の `source` ＝ "なし"）。
- 買い% ＝ 100 · σ(a · 割合 + b)。候補が 0 日なら 50。出口% なし。⚠ ctx の model は呼ばない（config の model は識別項目の綴りのためだけ）。
- leak 対照: 表に LEAK_ 列があれば、その断面平均を状態の成分として足す（倍率 ＝ √(18 ÷ LEAK_ の本数) ＝ 18 成分の合計と同じ重み ＝ KN1 と同じ決め方）。
- 記録: K・候補の日数・取れた日数の平均・較正の係数と source・買い% の幅・θ ごとの買い% が超える割合。
  `learn_if_null` のため、評価の日ごとの買い% の平均と市場の先 20 日リターンの相関も記録する（⚠ 記録だけ ＝ 買い% には使わない。テストが見る）。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
⚠ レジストリの「数えない診断」（続く局面の植え込みをこの検知器に通す ＝ `cli/inject_power.py` に読み手の差し替えを足す）は、
   `cli/inject_power.py` がステージ 2 の allowlist の外なので、ここでは作っていない（手動 ／ 別の案）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ail.ideas.i20261127_cs_state_analog_knn import _keys, _num, forward_up
from ail.models import calibrate
from ail.registry import register

FWD = 20               # 先 20 日（⚠ 事前固定）
GAP = 20               # 間引き: 取った日から 20 営業日以内の日は飛ばす（⚠ 事前固定）
TAIL_FRAC = 0.1        # 較正に使う候補の日の末尾の割合（tail_holdout と同じ 10%）
MIN_TAIL = 5           # 較正の日がこれに満たなければ較正しない
THETAS = (50, 55, 60)  # 記録のためだけ（売買の θ は config）
STATE_COLS = tuple(f"own_{a}_{w}" for a in ("ret", "vol", "vratio") for w in (5, 20, 60))
COMPONENTS = tuple(f"{c}の中央値" for c in STATE_COLS) + tuple(f"{c}の四分位の幅" for c in STATE_COLS)
NAME = "AK1 断面の要約が似た過去の日の先20日の上がる割合（近傍法・間引き・較正）"


def day_state(df: pd.DataFrame, leak_cols: list[str] | None = None) -> pd.DataFrame:
    """日ごとの状態（index ＝ 日の識別子の昇順）。その日の行だけを集約する（列はどれも足 i までしか見ない）。"""
    keys = _keys(df)
    x = df[list(STATE_COLS)].astype(float).replace([np.inf, -np.inf], np.nan)
    g = x.groupby(keys)
    med = g.median()
    iqr = g.quantile(0.75) - g.quantile(0.25)
    out = pd.concat([med.add_suffix("の中央値"), iqr.add_suffix("の四分位の幅")], axis=1)[list(COMPONENTS)].copy()
    for c in leak_cols or []:
        out[c] = pd.Series(df[c].to_numpy(dtype=float)).groupby(keys).mean().reindex(out.index)
    return out


def thinned_nearest(Zc: np.ndarray, Zq: np.ndarray, pos_c: np.ndarray, k: int, gap: int = GAP) -> np.ndarray:
    """問い合わせの日ごとに、候補の日の位置を距離の小さい順に k 個まで（同じ距離は古い日が先）。
    既に取った日と訓練分割の日の並びで |差| ≤ gap の日は飛ばす。足りないぶんは -1。"""
    out = np.full((len(Zq), max(int(k), 0)), -1, dtype=np.int64)
    if len(Zc) == 0 or len(Zq) == 0 or k <= 0:
        return out
    d2 = ((Zq[:, None, :] - Zc[None, :, :]) ** 2).sum(axis=2)
    order = np.argsort(d2, axis=1, kind="stable")
    pos = [int(p) for p in np.asarray(pos_c).tolist()]
    width = 2 * gap + 1
    ones = b"\x01" * width
    size = max(pos) + width + 1
    for q in range(len(Zq)):
        blocked = bytearray(size)                 # 添字 ＝ 位置 ＋ gap（位置 p を取ると p − gap 〜 p ＋ gap を塞ぐ）
        n = 0
        for j in order[q].tolist():
            p = pos[j]
            if blocked[p + gap]:
                continue
            out[q, n] = j
            n += 1
            if n == k:
                break
            blocked[p:p + width] = ones
    return out


def fractions(Uv: np.ndarray, idx: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(問い合わせの日 × 銘柄の割合 0〜1, 問い合わせの日ごとの全銘柄の割合)。銘柄の値が無ければ全銘柄の割合・何も無ければ 0.5。"""
    valid = idx >= 0
    sub = Uv[np.maximum(idx, 0)]                                   # (日, k, 銘柄)
    fin = np.isfinite(sub) & valid[:, :, None]
    num = np.where(fin, sub, 0.0).sum(axis=1)
    den = fin.sum(axis=1)
    tot = den.sum(axis=1)
    day_all = np.where(tot > 0, num.sum(axis=1) / np.maximum(tot, 1), 0.5)
    frac = np.where(den > 0, num / np.maximum(den, 1), day_all[:, None])
    return frac, day_all


def fit_calibration(Zc: np.ndarray, Uv: np.ndarray, pos_c: np.ndarray, k: int):
    """候補の日の末尾 10% で Platt 較正を fit する（訓練分割の内側だけ）。取れなければ None。返り値 (較正 or None, 記録)。"""
    n_c = len(Zc)
    n_tail = int(n_c * TAIL_FRAC)
    info = {"較正の日数": 0, "較正の前の候補の日数": 0, "較正の対の数": 0}
    if n_tail < MIN_TAIL:
        return None, info
    start = n_c - n_tail
    n_head = int((pos_c <= pos_c[start] - FWD).sum())              # 候補は日付の昇順 ＝ 前の候補は頭の n_head 日
    info.update({"較正の日数": int(n_tail), "較正の前の候補の日数": n_head})
    if n_head == 0:
        return None, info
    idx = thinned_nearest(Zc[:n_head], Zc[start:], pos_c[:n_head], min(int(k), n_head))
    frac, _all = fractions(Uv[:n_head], idx)
    tgt = Uv[start:]
    m = np.isfinite(tgt)
    info["較正の対の数"] = int(m.sum())
    if int(m.sum()) < 2:
        return None, info
    return calibrate.fit_from_predictions(frac[m], tgt[m], "holdout"), info


def analog(tr, te, feats, ctx):
    """(評価の行ごとの買い%, 記録)。"""
    lk = [c for c in feats if c.startswith("LEAK_")]
    missing = [c for c in STATE_COLS if c not in tr.columns or c not in te.columns]
    if missing:
        raise ValueError(f"AK1 は表の own 列が要る（無い列: {missing}）")
    Str, Ste = day_state(tr, lk), day_state(te, lk)
    ktr, kte = _keys(tr), _keys(te)
    dtr, dte = Str.index.to_numpy(), Ste.index.to_numpy()
    mu = Str.mean().fillna(0.0)
    sd = Str.std(ddof=0)
    sd = sd.where(sd > 0, 1.0).fillna(1.0)
    w = pd.Series(1.0, index=Str.columns)
    if lk:
        w[lk] = float(np.sqrt(len(COMPONENTS) / len(lk)))
    Ztr = (Str - mu) / sd * w
    Zte = ((Ste - mu) / sd * w).fillna(0.0)

    k_plan = max(1, int(np.floor(np.sqrt(len(dtr)))))
    buy = np.full(len(te), 50.0)
    doc = {"columns": list(STATE_COLS) + lk, "成分": list(COMPONENTS) + lk, "先の日数": FWD, "間引き（営業日）": GAP,
           "K": k_plan, "使ったK": 0, "訓練の日数": int(len(dtr)), "候補の日数": 0, "評価の日数": int(len(dte)),
           "較正": {"a": None, "b": None, "source": "なし"}}

    rows = pd.DataFrame({"d": ktr, "s": tr["symbol"].astype(str).to_numpy(), "u": forward_up(tr)}).dropna(subset=["u"])
    if len(rows):
        U = rows.pivot_table(index="d", columns="s", values="u", aggfunc="mean").sort_index()
        ok = np.isfinite(Ztr.reindex(U.index).to_numpy(dtype=float)).all(axis=1)
        U = U.loc[ok]
        if len(U):
            Zc = Ztr.loc[U.index].to_numpy(dtype=float)
            Uv = U.to_numpy(dtype=float)
            pos_c = np.searchsorted(dtr, U.index.to_numpy())
            k = min(k_plan, len(U))
            cal, info = fit_calibration(Zc, Uv, pos_c, k)
            idx = thinned_nearest(Zc, Zte.to_numpy(dtype=float), pos_c, k)
            frac, day_all = fractions(Uv, idx)
            pos = np.searchsorted(dte, kte)
            col = pd.Index([str(c) for c in U.columns]).get_indexer(te["symbol"].astype(str).to_numpy())
            f_row = np.where(col >= 0, frac[pos, np.maximum(col, 0)], day_all[pos]).astype(float)
            if cal is None:
                buy = 100.0 * f_row
            else:
                buy = np.asarray(cal.buy_pct(f_row), dtype=float)
                doc["較正"] = {"a": _num(cal.a, 6), "b": _num(cal.b, 6), "source": cal.source}
            doc.update(info)
            doc.update({"使ったK": int(k), "候補の日数": int(len(U)),
                        "取れた日数（評価の日の平均）": _num((idx >= 0).sum(axis=1).mean(), 3),
                        "割合の幅（評価の行・較正の前）": _num(f_row.max() - f_row.min(), 4) if len(f_row) else None})

    doc["買い%の幅"] = _num(buy.max() - buy.min(), 3) if len(buy) else None
    doc["評価の行で買い%が閾値を超える割合"] = {str(t): (_num((buy > t).mean()) if len(buy) else None) for t in THETAS}
    if len(buy):
        g = pd.Series(buy).groupby(kte)
        doc["日の中の買い%の標準偏差（評価の日の平均）"] = _num(g.std().mean(), 3)
        corr = None
        if "y" in te:                                                # ⚠ 記録だけ（learn_if_null）。買い% には使わない
            my = pd.Series(te["y"].to_numpy(dtype=float)).groupby(kte).mean()
            fwd = my[::-1].rolling(FWD, min_periods=FWD).sum()[::-1]
            m = fwd.notna().to_numpy()
            a, b = g.mean().to_numpy(dtype=float)[m], fwd.to_numpy(dtype=float)[m]
            if len(a) >= 3 and a.std() > 0 and b.std() > 0:          # 定数どうしの相関は出さない
                corr = _num(np.corrcoef(a, b)[0, 1])
        doc["評価の日ごとの買い%の平均と市場の先20日リターンの相関（記録だけ）"] = corr
    return buy, doc


def ak1(tr, te, feats, ctx):
    return analog(tr, te, feats, ctx)


register("detector", NAME)(ak1)
