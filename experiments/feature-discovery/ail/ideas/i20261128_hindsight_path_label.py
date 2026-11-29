"""レジストリ `20261128-hindsight-path-label`（参考あり・枠の外。rules.md 31 章・記録 dev-loop.md）:
訓練分割の中で「後から見て最適だった持つ／休むの経路」を作り、その状態を own 列 × 学習器で当てる検知器 OP1。

- 銘柄ごとに、訓練分割の日次の log リターン r_t（表の `y` ＝ t から t+1 の 1 日のリターン）と切り替え 1 回の罰 c から、
  Σ s_t × r_t − c × (切り替えの回数) が最大になる 2 状態（s_t ＝ 1 持つ ／ 0 休む）の経路を動的計画法で 1 本求める
  （最初の状態は罰なし）。各行の状態をラベル（持つ ＋1 ／ 休む −1）にして学習器（config の `model` ＝ Ridge）で当て、
  較正した「持つ」の確率を買い% にする。出口% は返さない（閾値売買の 100 − θ で売る）。2 つ返す（買い%・記録）。
- 罰 c は 2 種類（5bp ＝ シミュレーターの費用と同じ ／ 100bp）。⚠ 事前固定（レジストリ）・結果を見て振らない。
- ⚠ 訓練の末尾 60 日（日付で数える）は経路の端の効果があるので学習から捨てる。評価期間の価格は経路に入れない。
- 較正は `scale._fit_calibration`（訓練の末尾を日付で切る holdout・60 営業日ぶんパージ）。⚠ 経路は訓練分割全体で 1 本なので、
  holdout の前の行のラベルも holdout のリターンを見ている（較正の内側だけの話・評価期間には届かない）。
- 列 ＝ 表の説明変数から `y_fwd_` と `own_trend*` を外したもの（own 35 列。`LEAK_` の列は残る ＝ leak 対照で跳ねる）。
- 併記（記録だけ・買い% に使わない）: 評価期間の `y` で同じ経路を後から作り、買い% ＞ 50 との一致率と、
  買い% ＞ 50 の日と以下の日の日次リターンの差（bp/日）。
- 基準線（数えない）: 訓練の経路と同じ平均滞在日数（持つ ／ 休む）の 2 状態マルコフ連鎖の乱数の局面（銘柄ごと）。
⚠ 登録するだけ ＝ この検知器・基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler

from ail.detectors.scale import _fit_calibration
from ail.features import labels, trend
from ail.registry import register

PENALTIES_BP = (5, 100)   # ⚠ 事前固定（レジストリ）
TAIL_DAYS = 60            # ⚠ 事前固定（レジストリ）: 訓練の末尾から捨てる日数・較正のパージ


def name_of(c_bp: int) -> str:
    return f"OP1 後から見て最適な持つ／休むの経路を当てる（own・学習・罰{int(c_bp)}bp）"


def baseline_name_of(c_bp: int) -> str:
    return f"経路と同じ滞在の乱数の局面（罰{int(c_bp)}bp）"


NAMES = tuple(name_of(c) for c in PENALTIES_BP)
BASELINES = tuple(baseline_name_of(c) for c in PENALTIES_BP)


def optimal_path(r, c: float) -> np.ndarray:
    """Σ s_t r_t − c × 切り替え回数 を最大にする 0 ／ 1 の列（最初の状態は罰なし）。NaN のリターンは 0 として扱う。"""
    r = np.nan_to_num(np.asarray(r, dtype=float), nan=0.0)
    n = len(r)
    if n == 0:
        return np.zeros(0, dtype=int)
    from_h = np.zeros((n, 2), dtype=bool)   # from_h[t, s] ＝ t で状態 s のとき t−1 が「持つ」だったか
    v_rest, v_hold = 0.0, float(r[0])
    for t in range(1, n):
        # 休む: 前が休む（そのまま）か 持つ（罰）
        if v_hold - c > v_rest:
            nr, from_h[t, 0] = v_hold - c, True
        else:
            nr = v_rest
        # 持つ: 前が持つ（そのまま）か 休む（罰）
        if v_hold >= v_rest - c:
            nh, from_h[t, 1] = v_hold + r[t], True
        else:
            nh = v_rest - c + r[t]
        v_rest, v_hold = nr, nh
    s = np.zeros(n, dtype=int)
    cur = 1 if v_hold > v_rest else 0
    for t in range(n - 1, -1, -1):
        s[t] = cur
        if t > 0:
            cur = 1 if from_h[t, cur] else 0
    return s


def path_objective(r, s, c: float) -> float:
    r = np.nan_to_num(np.asarray(r, dtype=float), nan=0.0)
    s = np.asarray(s, dtype=int)
    return float((s * r).sum() - c * np.abs(np.diff(s)).sum())


def path_labels(df: pd.DataFrame, c: float) -> pd.Series:
    """銘柄ごとに時刻の順で経路を作り、行の index にそろえた 0 ／ 1 を返す（`df` は書き換えない）。"""
    out = pd.Series(0, index=df.index, dtype=int)
    for _sym, g in df.groupby("symbol", sort=True):
        g = g.sort_values("ts")
        out.loc[g.index] = optimal_path(g["y"].to_numpy(dtype=float), c)
    return out


def run_lengths(s) -> dict:
    """持つ ／ 休むの平均滞在日数（区間の数で割る）。"""
    s = np.asarray(s, dtype=int)
    if len(s) == 0:
        return {"hold": None, "rest": None}
    cut = np.flatnonzero(np.diff(s)) + 1
    seg = np.split(s, cut)
    h = [len(x) for x in seg if x[0] == 1]
    z = [len(x) for x in seg if x[0] == 0]
    return {"hold": float(np.mean(h)) if h else None, "rest": float(np.mean(z)) if z else None}


def _train_rows(tr: pd.DataFrame) -> pd.DataFrame:
    """訓練の末尾 TAIL_DAYS 日（日付）を捨てた行。日付が足りなければ全部。"""
    dates = tr["ts"].drop_duplicates().sort_values()
    if len(dates) <= 2 * TAIL_DAYS:
        return tr
    return tr[tr["ts"] < dates.iloc[-TAIL_DAYS]]


def _columns(feats, ctx) -> list[str]:
    cols = [c for c in feats if not c.startswith(labels.SCALE_PREFIX)]
    return [c for c in cols if not c.startswith(f"{trend.PREFIX}trend")]


def _path_stats(tr: pd.DataFrame, lab: pd.Series) -> dict:
    holds, rests, sw = [], [], 0
    for _sym, g in tr.assign(_s=lab).groupby("symbol", sort=True):
        s = g.sort_values("ts")["_s"].to_numpy()
        rl = run_lengths(s)
        if rl["hold"] is not None:
            holds.append(rl["hold"])
        if rl["rest"] is not None:
            rests.append(rl["rest"])
        sw += int(np.abs(np.diff(s)).sum())
    return {"持つ割合": round(float(lab.mean()), 4) if len(lab) else None,
            "持つの平均滞在": round(float(np.mean(holds)), 2) if holds else None,
            "休むの平均滞在": round(float(np.mean(rests)), 2) if rests else None,
            "切り替え": sw}


def hindsight_gate(c_bp: int, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    c = c_bp / 1e4
    cols = _columns(feats, ctx)
    full = path_labels(tr, c)                               # ⚠ 経路は訓練分割の価格だけ
    tr_ok = _train_rows(tr)
    tr_ok = tr_ok.sort_values("ts", kind="mergesort")       # ⚠ 較正の holdout は日付で切るので時刻の順に
    lab = full.loc[tr_ok.index]
    ytr = np.where(lab.to_numpy() == 1, 1.0, -1.0)
    model = ctx["model"]
    sc = StandardScaler().fit(tr_ok[cols])
    Xtr = pd.DataFrame(sc.transform(tr_ok[cols]), columns=cols)
    Xte = pd.DataFrame(sc.transform(te[cols]), columns=cols)
    cal = _fit_calibration(model, Xtr, ytr, tr_ok["ts"].reset_index(drop=True), TAIL_DAYS, ctx)
    pred = model(Xtr, ytr, Xte, ctx)
    buy = np.asarray(cal.buy_pct(pred), dtype=float)
    doc = {"罰bp": c_bp, "columns": cols, "訓練の行": int(len(tr_ok)), "末尾で捨てた日": TAIL_DAYS,
           "訓練の経路": _path_stats(tr, full), **cal.doc}
    # 併記（診断・買い% に使わない）: 評価期間の経路を後から作る
    if "y" in te and len(te):
        te_ok = te[te["y"].notna()]
        if len(te_ok):
            ev = path_labels(te_ok, c).to_numpy()
            b = buy[te.index.get_indexer(te_ok.index)] > 50
            y = te_ok["y"].to_numpy(dtype=float)
            diff = (float(y[b].mean() - y[~b].mean()) * 1e4) if b.any() and (~b).any() else None
            doc["併記"] = {"評価期間の経路との一致率": round(float((b == (ev == 1)).mean()), 4),
                         "評価期間の経路の持つ割合": round(float(ev.mean()), 4),
                         "買い%>50 と以下の日次リターンの差bp": round(diff, 3) if diff is not None else None,
                         "買い%>50 の割合": round(float(b.mean()), 4)}
    return buy, doc


def random_regime(c_bp: int, tr: pd.DataFrame, te: pd.DataFrame, ctx) -> np.ndarray:
    """基準線: 訓練の経路と同じ平均滞在の 2 状態マルコフ連鎖を銘柄ごとに乱数で作る。持つ ＋1 ／ 休む −1（te の行の順）。"""
    c = c_bp / 1e4
    lab = path_labels(tr, c)
    st = _path_stats(tr, lab)
    lh = max(float(st["持つの平均滞在"] or 1.0), 1.0)
    lr = max(float(st["休むの平均滞在"] or 1.0), 1.0)
    p_hold = float(st["持つ割合"] or 0.5)
    seed = int(ctx.get("seed", 0)) if hasattr(ctx, "get") else 0
    key = f"{seed}|{c_bp}|{pd.Timestamp(te['ts'].min()) if len(te) else ''}"
    rng = np.random.default_rng(zlib.crc32(key.encode("utf-8")))
    out = pd.Series(-1.0, index=te.index)
    for _sym, g in te.groupby("symbol", sort=True):
        g = g.sort_values("ts")
        n = len(g)
        s = np.zeros(n, dtype=int)
        cur = int(rng.random() < p_hold)
        u = rng.random(n)
        for t in range(n):
            if t > 0 and u[t] < (1.0 / lh if cur == 1 else 1.0 / lr):
                cur = 1 - cur
            s[t] = cur
        out.loc[g.index] = np.where(s == 1, 1.0, -1.0)
    return out.to_numpy()


def _register(c_bp: int) -> None:
    @register("detector", name_of(c_bp))
    def _det(tr, te, feats, ctx, _c=c_bp):
        return hindsight_gate(_c, tr, te, feats, ctx)

    @register("model", baseline_name_of(c_bp))
    def _base(tr, te, feats, ctx, _c=c_bp):
        """基準線（数えない）: 正なら持つ（`fold_buy_pct` が 100 ／ 0 にする）。"""
        return random_regime(_c, tr, te, ctx)


for _c in PENALTIES_BP:
    _register(_c)
