"""レジストリ `20261229-reentry-only-below-sma`（参考あり・枠の外。rules.md 31 章・記録 dev-loop.md）:
降りる日は 200 日線割れの規則に固定し、**線の下にいる行だけ**で先 20 日の上がりやすさを学んで「いつ戻るか」を決める検知器 RE1。

- 終値が 200 日移動平均以上の行（`own_trend200_dist` ≥ 0）: 買い% 100。
- 下の行: 訓練分割のうち同じく線の下にいた行だけで 標準化 → 学習器（ctx の model ＝ Ridge）→ 較正（`scale._fit_calibration` ＝ 訓練の末尾 1 割・
  20 営業日パージ。⚠ 較正も線の下の行だけ）→ 買い% ＝ 100 × σ(logit(p) − logit(π_below))（`fwd.center_by_base`）。
  π_below ＝ 学習に使った行（線の下）の先 20 日の上がる割合 ＝ 較正と母集団が同じ。
- 出口% は返さない（100 − 買い% で回る）。
- 訓練の末尾 20 行（銘柄ごと）と、先 20 日のラベルが無い行は捨てる。分割の側のパージ（暦 300 日 ＝ 表の持ち主と同じ）はそのまま。
- 説明変数: 表の own の列と own_trend の列の全部（＋ leak 対照の `LEAK_` の列）。`y_fwd_` は入れない。
- 訓練の線の下の行が 1,000 行に届かない分割は、規則だけ（線の下 ＝ 買い% 0）に戻して記録に残す。
- 基準線（数えない・model として登録）: ① 線の下では常に休む規則だけ ② 線の下の日のうち検知器と同じ割合を乱数で持つ × シード 5 本。
- 併記（採否に使わない・買い% ができた後に計算する）: 線の下の行の割合 ・ その中で持つ割合 ・ 買い% の幅 ・ 線の下の行だけの IC（leak の跳ね方もここで見る）。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）:
  ② の乱数は、銘柄ごとに線の下の日だけを日付順に並べた「持つ ／ 休む」（買い% ＞ 50 ＝ θ 50 の線）を乱数の日数だけ循環してずらす
  ＝ 持つ日の数は検知器とちょうど同じ・連続日数もほぼ同じ（1 日ごとに独立に引くと、往復の費用だけで負ける相手になる）。
  ⚠ 基準線の買い% は 0 ／ 100 なので、比べる相手は検知器の θ 50 の行。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler

from ail.detectors import fwd
from ail.detectors.scale import _fit_calibration
from ail.features import labels, trend
from ail.registry import register

LINE = 200                               # ⚠ 事前固定（レジストリ）。線の長さ
W = 20                                   # ⚠ 事前固定（レジストリ）。先の期間
MIN_ROWS = 1000                          # ⚠ 事前固定（レジストリ）。訓練の線の下の行がこれ未満なら規則だけ
SEEDS = (0, 1, 2, 3, 4)
DIST = f"{trend.PREFIX}trend{LINE}_dist"
TARGET = f"{labels.SCALE_PREFIX}{W}"

NAME = f"RE1 {LINE}日線の下の行だけで戻る日を学ぶ（own＋trend・先{W}日・学習・土台差）"
RULE_NAME = f"{LINE}日線の下では常に休む（規則だけ）"
BASELINES = {s: f"{LINE}日線の下の日を検知器と同じ割合だけ乱数で持つ（先{W}日・シード{s}）" for s in SEEDS}


def below_line(df: pd.DataFrame) -> np.ndarray:
    """終値が 200 日移動平均を下回る行。⚠ 列は行 t までの終値だけで作られている（`ail/features/trend.py`）。"""
    if DIST not in df:
        raise SystemExit(f"⚠ RE1: {DIST} がテーブルに無い（200 日線の列を持つテーブルを `features_from` で借りる）")
    return df[DIST].to_numpy(dtype=float) < 0.0


def last_rows(df: pd.DataFrame, n: int = W) -> np.ndarray:
    """銘柄ごとの末尾 n 行のフラグ（並びは df のまま）。"""
    d = pd.DataFrame({"s": df["symbol"].astype(str).to_numpy(), "t": pd.to_datetime(df["ts"]).to_numpy()})
    back = d.sort_values("t", kind="stable").groupby("s", sort=False).cumcount(ascending=False)
    return (back.sort_index() < n).to_numpy()


def _predict(tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict) -> tuple[np.ndarray, np.ndarray, dict]:
    """(買い%, 線の下のフラグ, 記録)。⚠ 評価の行のラベルは読まない。"""
    if TARGET not in tr:
        raise SystemExit(f"⚠ RE1: {TARGET} がテーブルに無い（`label_scales` に {W} を入れたテーブルを使う）")
    cols = [c for c in feats if not str(c).startswith(labels.SCALE_PREFIX)]
    below = below_line(te)
    buy = np.where(below, 0.0, 100.0)
    use = below_line(tr) & tr[TARGET].notna().to_numpy() & ~last_rows(tr)
    doc = {"scale": W, "target": TARGET, "線": f"{DIST} < 0", "訓練の行": int(len(tr)), "訓練の線の下の行": int(use.sum())}
    if use.sum() < MIN_ROWS:
        return buy, below, {**doc, "規則だけ": True, "columns": [], "source": "none（線の下の行が足りない ＝ 規則だけ）"}
    tr_b = tr.loc[use]
    ytr = tr_b[TARGET].to_numpy(dtype=float)
    base = float((ytr > 0).mean())
    sc = StandardScaler().fit(tr_b[cols])                          # ⚠ 標準化も線の下の訓練の行だけで fit
    Xtr = pd.DataFrame(sc.transform(tr_b[cols]), columns=cols)
    cal = _fit_calibration(ctx["model"], Xtr, ytr, tr_b["ts"], W, ctx)
    if below.any():
        Xte = pd.DataFrame(sc.transform(te.loc[below, cols]), columns=cols)
        buy[below] = fwd.center_by_base(cal.buy_pct(ctx["model"](Xtr, ytr, Xte, ctx)), base)
    return buy, below, {**doc, "規則だけ": False, "columns": cols, "訓練の線の下の日数": int(tr_b["ts"].nunique()),
                        "上がる割合": round(base, 4), "中心化": True, "土台": round(base, 4), **cal.doc}


def diagnostics(te: pd.DataFrame, buy: np.ndarray, below: np.ndarray) -> dict:
    """併記（採否に使わない）。⚠ 評価期間のラベルはここでだけ読む（買い% ができた後）。"""
    out: dict = {"線の下の行の割合（評価）": round(float(below.mean()), 4) if len(below) else None}
    if not below.any():
        return out
    b = buy[below]
    out["線の下で持つ割合（買い%＞50）"] = round(float((b > 50.0).mean()), 4)
    out["線の下の買い%の分位"] = {f"{q}%": round(float(np.percentile(b, q)), 3) for q in (5, 50, 95)}
    for col in ("y", TARGET):
        if col in te:
            y = te[col].to_numpy(dtype=float)[below]
            ok = np.isfinite(y)
            if ok.sum() >= 3 and np.std(b[ok]) > 0 and np.std(y[ok]) > 0:
                out[f"線の下の行だけのIC（{col}）"] = round(float(np.corrcoef(b[ok], y[ok])[0, 1]), 4)
    return out


@register("detector", NAME)
def re1_reentry(tr, te, feats, ctx):
    """戻り値は (買い% 0〜100・te の行の順, 記録)。"""
    buy, below, doc = _predict(tr, te, feats, ctx)
    return buy, {**doc, **diagnostics(te, buy, below)}


@register("model", RULE_NAME)
def rule_only(tr, te, feats, ctx):
    """基準線 ①（数えない）: 線の下 −1（休む）／ 線の上 ＋1（持つ）。"""
    return np.where(below_line(te), -1.0, 1.0)


def random_hold(seed: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線 ②（数えない）: 線の下の日の「持つ ／ 休む」の並びを、銘柄ごとに乱数の日数だけ循環してずらす。"""
    buy, below, _ = _predict(tr, te, feats, ctx)
    held = buy > 50.0
    out = held.copy()
    sym, ts = te["symbol"].astype(str).to_numpy(), pd.to_datetime(te["ts"]).to_numpy()
    first = str(ts.min()) if len(ts) else ""
    for s in np.unique(sym[below]):
        idx = np.flatnonzero(below & (sym == s))
        idx = idx[np.argsort(ts[idx], kind="stable")]
        if len(idx) < 2:
            continue
        rng = np.random.default_rng(zlib.crc32(f"reentry|{int(ctx.get('seed', 0))}|{int(seed)}|{first}|{s}".encode("utf-8")))
        out[idx] = np.roll(held[idx], int(rng.integers(1, len(idx))))
    return np.where(out, 1.0, -1.0)


for _s, _name in BASELINES.items():
    register("model", _name)(lambda tr, te, feats, ctx, _s=_s: random_hold(_s, tr, te, feats, ctx))
