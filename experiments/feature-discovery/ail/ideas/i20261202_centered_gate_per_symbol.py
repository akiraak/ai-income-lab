"""レジストリ `20261202-centered-gate-per-symbol`（参考あり。rules.md 31 章・記録 dev-loop.md）:
ベースレート差のゲート（rules.md 25-7）の π を **銘柄ごとの訓練の上がる割合 π_s** にした検知器 2 本。

- 学び方・較正・列は `fwd.forward_gate(w, …)` と同じ（中心化しない買い% ＝ 較正した p をそのまま受け取る）。
- π_s ＝ 訓練分割のうちラベル `y_fwd_W` が取れる行で数えた、その銘柄の「先 W 日で上がった割合」。
- 買い% ＝ 100 × σ(logit(p) − logit(π_s))（`fwd.center_by_base` を銘柄ごとに当てる・p と π の [0.005, 0.995] の収め方も同じ）。
- ⚠ 訓練に行が `MIN_ROWS`（252）未満の銘柄・訓練に居ない銘柄は全銘柄共通の π に戻す（決まりは回す前に固定 ＝ レジストリ）。
  ＝ 全銘柄が戻れば `H1 ／ H3 先W日ゲート（全列・学習・土台差）` と 1 ビットも同じ（テスト）。
- 期間は H1 先 10 日 ／ H3 先 20 日の 2 種類だけ（25-7 で登録済みの組から。振らない）。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない（`fwd.py` は触らない）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ail.detectors import fwd
from ail.features import labels
from ail.registry import register

MIN_ROWS = 252          # ⚠ 事前固定（レジストリ）
SYMBOL = "symbol"
WINDOWS = {"H1": 10, "H3": 20}


def name_of(tag: str, w: int) -> str:
    return f"{tag} 先{w}日ゲート（全列・学習・銘柄別土台差）"


NAMES = tuple(name_of(t, w) for t, w in WINDOWS.items())


def symbol_bases(tr: pd.DataFrame, w: int, min_rows: int = MIN_ROWS):
    """(全銘柄共通の π, {銘柄: π_s}, {銘柄: 行数})。π は `forward_gate` と同じ行（ラベルが取れる訓練の行）で数える。"""
    target = f"{labels.SCALE_PREFIX}{w}"
    ok = tr[target].notna().to_numpy()
    up = (tr.loc[ok, target].to_numpy(dtype=float) > 0)
    base = float(up.mean())
    g = pd.DataFrame({"s": tr.loc[ok, SYMBOL].to_numpy(), "up": up}).groupby("s")["up"]
    rate, cnt = g.mean(), g.size()
    per = {s: float(rate[s]) for s in rate.index if int(cnt[s]) >= min_rows}
    return base, per, {s: int(cnt[s]) for s in cnt.index}


def center_per_symbol(buy_pct, te_symbols, base: float, per: dict) -> np.ndarray:
    """銘柄ごとに `fwd.center_by_base` を当てる。per に無い銘柄は共通の base。"""
    b = np.asarray(buy_pct, dtype=float)
    syms = np.asarray(te_symbols)
    out = np.empty_like(b)
    for s in pd.unique(syms):
        m = syms == s
        out[m] = fwd.center_by_base(b[m], per.get(s, base))
    return out


def gate_per_symbol(w: int, tr, te, feats, ctx):
    raw, doc = fwd.forward_gate(w, tr, te, feats, ctx)          # ⚠ 中心化しない（較正した p）
    base, per, cnt = symbol_bases(tr, w)
    buy = center_per_symbol(raw, te[SYMBOL].to_numpy(), base, per)
    vals = np.array(list(per.values())) if per else np.array([])
    doc = {**doc, "中心化": "銘柄別", "土台": round(base, 4), "min_rows": MIN_ROWS,
           "銘柄別の土台": {str(s): round(v, 4) for s, v in sorted(per.items())},
           "共通に戻した銘柄": sorted(str(s) for s in set(cnt) - set(per)),
           "銘柄別の土台の幅": round(float(vals.max() - vals.min()), 4) if len(vals) else None}
    return buy, doc


def _register(tag: str, w: int) -> None:
    @register("detector", name_of(tag, w))
    def _h(tr, te, feats, ctx, _w=w):
        return gate_per_symbol(_w, tr, te, feats, ctx)


for _tag, _w in WINDOWS.items():
    _register(_tag, _w)
