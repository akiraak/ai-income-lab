"""レジストリ `20261201-freeze-on-high-vol-days`（参考なし・枠の外。記録 dev-loop.md）:
値動きの大きい日を予測して、その日は **ポジションを変えない**（前日の保有を持ち越す）検知器 FZ1。

- 売買の判定: 素の own × Ridge と同じ計算（`cli/run.py` の形式 (A) ＝ 訓練分割で StandardScaler → `calibrate.fit` →
  `cal.buy_pct(model(...))`・選別は「全部使う」＝ feats 全部・学習器は ctx の model ＝ config の Ridge）。
- 凍結の判定器（日ごとに 1 値）:
  - ラベル ＝ 翌日の 63 本の等加重指数の |r|（その日の行の y〔翌日の log リターン〕の断面平均の絶対値）が、
    訓練分割の日々の値の **上位 20%**（80 分位を超える）なら 1。分位は fold の訓練分割の日だけで決める。
  - 入力 ＝ own_ のボラティリティ系の列（`own_vol_5/20/60`・`own_park_5/20/60`）の断面平均 ＋ カレンダーの列
    （`cal_` で始まる列があればその断面平均。own_2018 の表には `cal_` 層が無いので `own_dow` で代える ＝ 記録に残す）。
    leak 対照の表の `LEAK_` 列は断面平均と絶対値の断面平均の 2 本を足す（翌日の値動きを混ぜる ＝ 跳ねるかで配線を確かめる）。
  - 学習器 ＝ ロジスティック回帰（訓練分割の日だけで欠損の埋め〔中央値〕・標準化・fit。出力は確率 ＝ 較正済みとして扱う）。
  - しきい値 ＝ **凍結確率が訓練分割の日々の凍結確率の中央値を超えた日**（1 種類だけ・事前固定・結果を見て動かさない）。
- 凍結の日は買い% ＝ 50 ちょうどにする。⚠ シミュレーター（`ail/validation/simulate.py`）は 買い% ＞ θ で建て、
  出口%（＝ 100 − 買い%）＞ θ で降りるので、θ ≥ 50 なら 50 ちょうどの日は **建ても降りもしない** ＝ 前日の保有を持ち越す。
  シミュレーターは変えない。
- 記録（`learn_if_null`）: 訓練の末尾 10% を外して fit し直したときの末尾の AUC（⚠ 記録だけ ＝ 判定には使わない）・
  訓練内 AUC・凍結日の割合（訓練 ／ 評価）・凍結した日のうち素の判定が建てる ／ 降りる側だった行の割合。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler

from ail.registry import register

NAME = "FZ1 値動きの大きい日の予測で売買を凍結（素の判定 ＋ 翌日の指数の絶対リターン上位20%・ロジスティック回帰）"   # ⚠ 名前に | を書かない（検証結果一覧の表が壊れる）
QUANTILE = 0.80        # ⚠ 事前固定（上位 20%）。結果を見て振らない
FREEZE_PCT = 50.0      # 凍結の日の買い%（θ ≥ 50 で建ても降りもしない値）
VOL_COLS = ("own_vol_5", "own_vol_20", "own_vol_60", "own_park_5", "own_park_20", "own_park_60")
HOLDOUT = 0.10         # 記録だけの AUC に使う訓練の末尾


def base_buy(tr: pd.DataFrame, te: pd.DataFrame, feats: list[str], ctx: dict) -> tuple[np.ndarray, dict]:
    """素の own × Ridge の買い%（`cli/run.py` の形式 (A)・選別「全部使う」と同じ計算）。"""
    from ail.models import calibrate

    model = ctx["model"]
    sc = StandardScaler().fit(tr[feats])
    Xtr = pd.DataFrame(sc.transform(tr[feats]), columns=feats)
    Xte = pd.DataFrame(sc.transform(te[feats]), columns=feats)
    ytr = tr["y"].values
    cal = calibrate.fit(model, Xtr, ytr, ctx)
    pred = model(Xtr, ytr, Xte, ctx)
    return np.asarray(cal.buy_pct(pred), dtype=float), cal.doc


def day_inputs(df: pd.DataFrame, feats: list[str]) -> tuple[pd.DataFrame, list[str], str]:
    """日ごとの入力（index ＝ 日）と使った列・カレンダーの列の出どころ。"""
    vol = [c for c in VOL_COLS if c in feats]
    cal = [c for c in feats if c.startswith("cal_")]
    cal_src = "cal_"
    if not cal:
        cal = [c for c in ("own_dow",) if c in feats]
        cal_src = "own_dow（表に cal_ が無いので代わり）"
    leak = [c for c in feats if c.startswith("LEAK_")]
    ts = pd.to_datetime(df["ts"])
    g = df[vol + cal + leak].groupby(ts)
    out = g[vol + cal].mean() if (vol or cal) else pd.DataFrame(index=g.size().index)
    for c in leak:
        out[c] = g[c].mean()
        out[c + "|abs"] = df[c].abs().groupby(ts).mean()
    return out, list(out.columns), cal_src


def big_move_label(tr: pd.DataFrame) -> tuple[pd.Series, float]:
    """(日ごとの 0/1, 分位の値)。翌日の等加重指数の |r| ＞ 訓練分割の日々の 80 分位。"""
    idx = tr["y"].astype(float).groupby(pd.to_datetime(tr["ts"])).mean().abs()
    q = float(idx.quantile(QUANTILE))
    return (idx > q).astype(int), q


def _fit_logit(X: np.ndarray, y: np.ndarray):
    if len(np.unique(y)) < 2:
        return None
    return LogisticRegression(C=1.0, max_iter=1000).fit(X, y)


def _prob(m, X: np.ndarray, y_fallback: np.ndarray) -> np.ndarray:
    if m is None:
        return np.full(len(X), float(np.mean(y_fallback)) if len(y_fallback) else 0.0)
    return m.predict_proba(X)[:, 1]


def freeze_days(tr, te, feats) -> tuple[pd.Series, dict]:
    """評価の日ごとの凍結（True ＝ 凍結）と記録。fit は訓練分割の日だけ。"""
    lab, q = big_move_label(tr)
    Dtr, cols, cal_src = day_inputs(tr, feats)
    Dte, _, _ = day_inputs(te, feats)
    Dtr = Dtr.reindex(lab.index)
    med = Dtr.median().fillna(0.0)
    Dtr, Dte = Dtr.fillna(med), Dte.fillna(med)
    sc = StandardScaler().fit(Dtr[cols])
    Xtr, Xte = sc.transform(Dtr[cols]), sc.transform(Dte[cols])
    y = lab.to_numpy()
    m = _fit_logit(Xtr, y)
    p_tr = _prob(m, Xtr, y)
    p_te = _prob(m, Xte, y)
    cut = float(np.median(p_tr))
    frz = pd.Series(p_te > cut, index=Dte.index)
    # ⚠ 記録だけ: 末尾 10% を外して fit し直した末尾の AUC（判定には使わない）
    n_h = max(int(len(y) * HOLDOUT), 1)
    auc_tail = None
    if len(y) > 2 * n_h:
        m_h = _fit_logit(Xtr[:-n_h], y[:-n_h])
        if m_h is not None and len(np.unique(y[-n_h:])) == 2:
            auc_tail = round(float(roc_auc_score(y[-n_h:], _prob(m_h, Xtr[-n_h:], y[:-n_h]))), 4)
    auc_in = round(float(roc_auc_score(y, p_tr)), 4) if len(np.unique(y)) == 2 else None
    doc = {"ラベル": f"翌日の等加重指数の |r| > 訓練の {int(QUANTILE * 100)} 分位", "分位の値": round(q, 6),
           "凍結の判定器の列": cols, "カレンダーの列": cal_src,
           "訓練の日": int(len(y)), "大きく動く日の割合（訓練）": round(float(y.mean()), 4) if len(y) else None,
           "凍結のしきい値（訓練の凍結確率の中央値）": round(cut, 6),
           "凍結日の割合（訓練）": round(float((p_tr > cut).mean()), 4) if len(p_tr) else None,
           "凍結日の割合（評価）": round(float(frz.mean()), 4) if len(frz) else None,
           "訓練内AUC": auc_in, "訓練の末尾10%のAUC（記録だけ）": auc_tail,
           "係数": (np.round(m.coef_[0], 4).tolist() if m is not None else None)}
    return frz, doc


@register("detector", NAME)
def fz1(tr, te, feats, ctx):
    base, cal_doc = base_buy(tr, te, feats, ctx)
    frz_d, fdoc = freeze_days(tr, te, feats)
    mask = frz_d.reindex(pd.to_datetime(te["ts"]).to_numpy()).fillna(False).to_numpy(dtype=bool)
    buy = np.where(mask, FREEZE_PCT, base)
    doc = {**cal_doc, **fdoc, "columns": list(feats),
           "凍結した行": int(mask.sum()), "評価の行": int(len(mask)),
           "凍結した行のうち素の買い%が50超": round(float((base[mask] > 50).mean()), 4) if mask.any() else None}
    return buy, doc
