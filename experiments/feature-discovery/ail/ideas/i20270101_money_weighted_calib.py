"""レジストリ `20270101-money-weighted-calib`（参考あり・枠の内。rules.md 31 章）:
先 10 ／ 40 日ゲートの **較正だけ** を「上がる回数の割合」から「上がる金額の割合」に替える検知器 MW1 2 本。

- 予測値 ＝ 既存の `fwd.forward_gate(w, …)` が学習器から受け取るものそのまま（学習器の呼び出しを記録して取り出す ＝ 式をここに書き直さない）。
  列（own 35 列）・標準化・学習器・w 営業日パージした末尾 holdout も既存のまま。
- 較正 ＝ 既存と同じロジスティック回帰 1 変数（予測を標準化・C = 1e6・lbfgs）に、行の重み ＝ |先 w 日の累積対数リターン| ÷ その平均 を渡す。
  上限なし。重みの平均は 1 ＝ 正則化の強さは既存と同じ。重みが全部 1 なら既存の較正に戻る（テスト）。
- 買い% ＝ 100 × σ(a·pred + b) ＝「上がる側の金額 ÷（上がる側 ＋ 下がる側の金額）」の推定。50 が期待リターン 0 に当たる。
- 傾きが学べないとき（片側だけ・予測が定数）は既存と同じく定数に落とす。割合は重みつき（Laplace 平滑化の 1 と 2 も既存と同じ）。
- 併記（数えない・採否に使わない）: 較正の係数（重みあり ／ なし）・重みの上位 1% の行の占有率・重みなしのゲートと片方だけが持つ行の数と
  その翌日リターンの平均（θ ごと。位置は `simulate` のステートマシン）。⚠ 評価の y を読むのは買い% ができた後のこの記録だけ。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない（`fwd.py`・`calibrate.py` は呼ぶだけ）。
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from ail.detectors import fwd
from ail.features import labels
from ail.models import calibrate
from ail.models.holdout import date_holdout
from ail.registry import register
from ail.validation import simulate as sim

WINDOWS = (10, 40)                           # ⚠ 事前固定（レジストリ）。先の期間
THETAS = (50.0, 55.0, 60.0)                  # 併記だけ: 片方だけが持つ行を数える θ（config の水準と同じ）
TOP = 0.01                                   # 併記だけ: 重みの上位 1%


def name_of(w: int) -> str:
    return f"MW1 上がる金額の割合で較正した先{w}日ゲート（own・学習）"


NAMES = {w: name_of(w) for w in WINDOWS}


def money_weights(target) -> np.ndarray:
    """|累積リターン| を平均 1 に割り直す。全部 0 なら 1（重みなし）。"""
    a = np.abs(np.asarray(target, dtype=float))
    m = float(a.mean())
    return a / m if m > 0 else np.ones(len(a))


def fit_weighted(pred, target, weight, source: str) -> calibrate.Calibration:
    """`calibrate.fit_from_predictions` と同じ計算に、行の重みを足したもの。"""
    from sklearn.linear_model import LogisticRegression

    pred, w = np.asarray(pred, dtype=float), np.asarray(weight, dtype=float)
    up = np.asarray(target, dtype=float) > 0
    mu, sd = float(np.mean(pred)), float(np.std(pred))
    if up.all() or (~up).all() or sd == 0:
        p = (float(w[up].sum()) + 1.0) / (float(w.sum()) + 2.0)
        return calibrate.Calibration(a=0.0, b=float(np.log(p / (1.0 - p))), source="constant")
    m = LogisticRegression(C=1e6, solver="lbfgs", max_iter=1000)
    m.fit(((pred - mu) / sd).reshape(-1, 1), up.astype(int), sample_weight=w)
    a_z, b_z = float(m.coef_[0, 0]), float(m.intercept_[0])
    return calibrate.Calibration(a=a_z / sd, b=b_z - a_z * mu / sd, source=source)


def gate_with_predictions(w: int, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    """既存のゲートを 1 度だけ呼ぶ。返すのは (重みなしの買い%, 記録, 較正の行の予測値, 較正の行の実現値, 評価の行の予測値)。"""
    model, calls = ctx["model"], []

    def recorder(Xtr, ytr, Xte, c):
        p = np.asarray(model(Xtr, ytr, Xte, c), dtype=float)
        calls.append(p)
        return p

    ref, doc = fwd.forward_gate(w, tr, te, feats, {**ctx, "model": recorder, "fwd_columns": fwd.COLUMNS_OWN})
    target = f"{labels.SCALE_PREFIX}{w}"
    ok = tr[tr[target].notna().to_numpy()]
    y = ok[target].to_numpy(dtype=float)
    split = date_holdout(ok["ts"], label_bars=w)           # 既存の較正と同じ切り方（決定的）
    y_cal = y if split is None else y[split[1]]
    # ⚠ 既存のゲートの呼び方が変わったら、黙って別の予測を使わずに止まる
    if len(calls) != 2 or len(calls[0]) != len(y_cal) or len(calls[1]) != len(te):
        raise SystemExit("⚠ MW1: forward_gate の学習器の呼び方が想定（較正 → 本番の 2 回）と違う")
    return np.asarray(ref, dtype=float), doc, calls[0], y_cal, calls[1]


def positions(te: pd.DataFrame, buy: np.ndarray, theta: float) -> np.ndarray:
    """併記だけ: 銘柄ごとに `simulate` を通した持ち高（0 ／ 1・te の行の順）。"""
    pos = np.zeros(len(te), dtype=int)
    lay = pd.DataFrame({"s": te["symbol"].astype(str).to_numpy(), "t": pd.to_datetime(te["ts"], utc=True).to_numpy()})
    for _, g in lay.sort_values("t", kind="stable").groupby("s", sort=False):
        i = g.index.to_numpy()
        pos[i] = sim.simulate(buy[i], np.zeros(len(i)), theta)["pos"]
    return pos


def one_sided(te: pd.DataFrame, buy: np.ndarray, ref: np.ndarray) -> dict:
    """併記だけ: 片方だけが持つ行の数・日付の数・翌日リターンの平均（bp。y が無ければ None）。"""
    y = te["y"].to_numpy(dtype=float) if "y" in te else np.full(len(te), np.nan)
    ts = te["ts"].to_numpy()

    def part(m):
        v = y[m & np.isfinite(y)]
        return {"行": int(m.sum()), "日付": int(len(pd.unique(ts[m]))), "翌日リターンの平均bp": round(float(v.mean()) * 1e4, 3) if len(v) else None}

    out = {}
    for th in THETAS:
        a, b = positions(te, buy, th) == 1, positions(te, ref, th) == 1
        out[str(int(th))] = {"保有日率": round(float(a.mean()), 4), "保有日率（重みなし）": round(float(b.mean()), 4),
                             "重みありだけが持つ": part(a & ~b), "重みなしだけが持つ": part(b & ~a)}
    return out


def detect(w: int, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    """戻り値は (買い% 0〜100・te の行数ぶん, 記録)。"""
    ref, doc, p_cal, y_cal, p_te = gate_with_predictions(w, tr, te, feats, ctx)
    weight = money_weights(y_cal)
    cal = fit_weighted(p_cal, y_cal, weight, "train" if doc["source"] == "train" else "holdout")
    buy = cal.buy_pct(p_te)
    top = np.sort(weight)[::-1][: max(1, math.ceil(len(weight) * TOP))]
    return buy, {**doc, **cal.doc, "較正の重み": "先の累積リターンの絶対値（平均 1・上限なし）",
                 "重みなしの較正": {k: doc[k] for k in ("a", "b", "source")}, "較正の行": int(len(y_cal)),
                 "較正の行の上がる割合": round(float((y_cal > 0).mean()), 4),
                 "較正の行の上がる金額の割合": round(float(weight[y_cal > 0].sum() / weight.sum()), 4),
                 "重みの上位1%の占有率": round(float(top.sum() / weight.sum()), 4),
                 "片方だけが持つ": one_sided(te, buy, ref)}


for _w, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _w=_w: detect(_w, tr, te, feats, ctx))
