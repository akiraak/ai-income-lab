"""レジストリ `20261129-horizon-slope-centered`（参考あり・組み合わせる。rules.md 31 章・記録 dev-loop.md）:
先 40 日と先 5 日の **土台差の開き**（期間の傾き）を買い% にする検知器 H6。

- 同じ fold で `fwd.forward_gate(40, …, center=True)` と `fwd.forward_gate(5, …, center=True)` を呼ぶ
  （＝ `H4 先40日ゲート（全列・学習・土台差）` ／ `H2 先5日ゲート（全列・学習・土台差）` と同じ学び方・同じ較正・同じ列）。
- それぞれの z ＝ logit(p_W) − logit(π_W)（土台差の買い% b_W から z ＝ log(b_W ／ (100 − b_W)) で戻す ＝ `center_by_base` の逆）。
- 差 d ＝ z_40 − z_5・買い% ＝ 100 × σ(d)。⚠ スケールの係数は持たない（結果を見て振る数値はない）。
- 出口% は返さない（閾値売買の 100 − θ で売る）。2 つ返す（買い%・記録）＝ H1〜H4 と同じ契約。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない（H1〜H5・土台差の 5 本は触らない）。
"""

from __future__ import annotations

import numpy as np

from ail.detectors import fwd
from ail.registry import register

NAME = "H6 先40日と先5日の土台差の開き（全列・学習）"
LONG, SHORT = 40, 5     # ⚠ 事前固定（レジストリ）


def centered_logit(buy_pct) -> np.ndarray:
    """土台差の買い%（100 × σ(z)）から z を戻す。"""
    b = np.asarray(buy_pct, dtype=float)
    return np.log(b) - np.log(100.0 - b)


def slope_pct(buy_long, buy_short) -> np.ndarray:
    d = centered_logit(buy_long) - centered_logit(buy_short)
    return 100.0 / (1.0 + np.exp(-d))


@register("detector", NAME)
def h6_slope(tr, te, feats, ctx):
    bl, dl = fwd.forward_gate(LONG, tr, te, feats, ctx, center=True)
    bs, ds = fwd.forward_gate(SHORT, tr, te, feats, ctx, center=True)
    buy = slope_pct(bl, bs)
    d = centered_logit(bl) - centered_logit(bs)
    doc = {"windows": [LONG, SHORT], "columns": dl["columns"], "fwd_columns": dl["fwd_columns"],
           "中心化": True, "土台": {str(LONG): dl["土台"], str(SHORT): ds["土台"]},
           "開きの分布": {"min": round(float(np.min(d)), 4) if len(d) else None,
                         "中央値": round(float(np.median(d)), 4) if len(d) else None,
                         "max": round(float(np.max(d)), 4) if len(d) else None},
           "開きが正の割合": round(float((d > 0).mean()), 4) if len(d) else None,
           "per_window": {str(LONG): dl, str(SHORT): ds}}
    return buy, doc
