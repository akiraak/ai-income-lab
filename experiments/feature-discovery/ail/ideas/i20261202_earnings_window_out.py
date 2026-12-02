"""レジストリ `20261202-earnings-window-out`（参考あり・枠の外。記録 dev-loop.md）:
決算発表の前後だけ降りて、ほかの日は持ち続ける検知器 EW1（学習器を使わない規則）。

- 発表日 ＝ 8-K の項目 2.02（決算の発表）の提出日（取得元 `edgar_8k` の既存の系列 `K8I202_<銘柄>` を読むだけ・取り直さない）。
- 時点 ＝ 足の日 − `evt_lag_days`（既定 1。evt 層と同じ）までに **提出された** 2.02 だけを知っているものとする。
- 次の発表の推定日 E ＝ 知っている最後の 2.02 の提出日 L ＋ 直前の発表の間隔（最大 4 回）の中央値（暦日・切り捨て）。
- 窓（2 種類・回す前に固定）:
  (a) E の前営業日から降りる ＝ `np.busday_count(足の日, E) ≤ 1`
  (b) E の 5 営業日前から降りる ＝ `np.busday_count(足の日, E) ≤ 5`
  戻るのは、実際の 2.02 の提出が見えた足（提出の翌営業日）＝ L が進んで E が次の期へ動いたとき。
- 買い% ＝ 0（窓の中）／ 100（窓の外）。出口% は返さない（閾値売買の 100 − 買い%）。
- ⚠ 実装で決めた細部（レジストリに書いていない・結果を見る前に固定）:
  - 知っている 2.02 が 2 件未満（間隔が 1 つも無い）の足は推定日が無い ＝ 持つ（100）。系列の無い会社も持つ。
  - 間隔は 4 回に満たなければあるだけで中央値を取る（系列は 2018-01 から ＝ 最初の 1 年強は 4 回に満たない）。
  - 8-K/A の 2.02 も数える（取得元の系列のまま）。間隔 30 日未満の数は記録に残す（判定には使わない）。
  - 推定日を過ぎても提出が無ければ降りたまま（規則のまま）。推定日を 30 日以上過ぎた行の数を記録に残す。
  - 営業日は numpy の平日（祝日は見ない）。
- 規則は説明変数を読まない ＝ leak の表でも同じ値（leak 対照は「差 0」で配線を確かめる）。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import os

import numpy as np
import pandas as pd

from ail.data import store
from ail.data.sources import edgar_8k  # noqa: F401  （取得元 `edgar_8k` を登録する。evt 層と同じ）
from ail.features.exog import _daily
from ail.registry import register

SOURCE = "edgar_8k"
SERIES_KEY = "K8I202"
DEFAULT_LAG_DAYS = 1
N_INTERVALS = 4          # ⚠ 事前固定（レジストリ「直前 4 回の発表の間隔の中央値」）
SHORT_GAP_DAYS = 30      # 記録だけ（8-K/A などの短い間隔の数）
LATE_DAYS = 30           # 記録だけ（推定日を過ぎても提出が無い行）
LEADS = {"a": 1, "b": 5}  # ⚠ 事前固定（(a) 前営業日 ／ (b) 5 営業日前）
LEARNER = "規則（学習なし）"

# ⚠ 名前に | を書かない（検証結果一覧の表が壊れる）
NAMES = {
    "a": "EW1 決算の推定日の前営業日から提出の翌営業日まで降りる（8-K 2.02・規則）",
    "b": "EW1 決算の推定日の5営業日前から提出の翌営業日まで降りる（8-K 2.02・規則）",
}


@register("model", LEARNER)
def rule_learner(Xtr, ytr, Xte, ctx):
    """学習器の列を「規則」にするための登録だけ。⚠ 呼ばれたら止める（規則の検知器は学習器を使わない）。"""
    raise SystemExit(f"⚠ 「{LEARNER}」は学習器ではない（規則の検知器 EW1 の config だけで使う。選別 × モデルの経路に入れない）")


def load_filings(symbol: str) -> np.ndarray:
    """その会社の 2.02 の提出日（datetime64[D]・昇順・重複なし）。系列が無ければ空。"""
    d = store.series_dir(SOURCE)
    sid = f"{SERIES_KEY}_{symbol}"
    if not os.path.exists(store.path_of(d, sid)):
        return np.array([], dtype="datetime64[D]")
    s = _daily(sid, store.read_series(d, sid))
    s = s[s > 0]
    return np.unique(s.index.values.astype("datetime64[D]"))


def _dates(ts: pd.Series) -> np.ndarray:
    """足の時刻 → UTC の日付（datetime64[D]）。"""
    idx = pd.DatetimeIndex(pd.to_datetime(ts, utc=True)).tz_localize(None).normalize()
    return idx.values.astype("datetime64[D]")


def estimates(filings: np.ndarray) -> np.ndarray:
    """k 件を知っているときの推定日 E_k（k ＝ 0..N。k < 2 は NaT）。"""
    n = len(filings)
    out = np.full(n + 1, np.datetime64("NaT"), dtype="datetime64[D]")
    for k in range(2, n + 1):
        gaps = np.diff(filings[max(0, k - 1 - N_INTERVALS):k]).astype(int)
        out[k] = filings[k - 1] + np.timedelta64(int(np.floor(np.median(gaps))), "D")
    return out


def window_out(dates: np.ndarray, filings: np.ndarray, lead_bd: int, lag_days: int = DEFAULT_LAG_DAYS) -> tuple[np.ndarray, np.ndarray]:
    """(窓の中か〔bool〕, 推定日〔datetime64[D]・無ければ NaT〕)。dates ＝ 足の日（datetime64[D]）。"""
    dates = np.asarray(dates, dtype="datetime64[D]")
    if len(filings) < 2 or not len(dates):
        return np.zeros(len(dates), dtype=bool), np.full(len(dates), np.datetime64("NaT"), dtype="datetime64[D]")
    asof = dates - np.timedelta64(lag_days, "D")
    known = np.searchsorted(filings, asof, side="right")
    est = estimates(filings)[known]
    has = ~np.isnat(est)
    out = np.zeros(len(dates), dtype=bool)
    if has.any():
        out[has] = np.busday_count(dates[has], est[has]) <= lead_bd
    return out, est


def rule_buy(te: pd.DataFrame, lead_bd: int, lag_days: int, filings_of=None) -> tuple[np.ndarray, dict]:
    """評価の行の買い%（0 ／ 100）と記録。`filings_of` ＝ 銘柄 → 提出日（既定 `load_filings`。テストで差し替える）。"""
    filings_of = filings_of or load_filings
    dates = _dates(te["ts"])
    syms = te["symbol"].to_numpy()
    buy = np.full(len(te), 100.0)
    no_series: list[str] = []
    few: list[str] = []
    late = 0
    short_gaps = 0
    n_filings = 0
    hit = 0
    d_lo, d_hi = (dates.min(), dates.max()) if len(dates) else (None, None)
    for s in pd.unique(syms):
        m = syms == s
        f = filings_of(str(s))
        if not len(f):
            no_series.append(str(s))
            continue
        if len(f) < 2:
            few.append(str(s))
        short_gaps += int((np.diff(f).astype(int) < SHORT_GAP_DAYS).sum())
        out, est = window_out(dates[m], f, lead_bd, lag_days)
        buy[np.flatnonzero(m)[out]] = 0.0
        ok = ~np.isnat(est)
        late += int((out & ok & ((dates[m] - est).astype("timedelta64[D]").astype(int) >= LATE_DAYS)).sum())
        # 記録だけ: 評価期間の 2.02 の提出日の行（提出日の引け → 翌日の引けを持つか）が窓の中だったか
        dm = dates[m]
        for day in f[(f >= d_lo) & (f <= d_hi)]:
            j = np.flatnonzero(dm == day)
            if len(j):
                n_filings += 1
                hit += int(out[j[0]])
    doc = {"規則": f"8-K 2.02 の推定日の {lead_bd} 営業日前から降り、提出の翌営業日に戻る",
           "columns": [], "学習器": "なし（規則）",
           "時点の遅れ（日）": lag_days, "間隔の数（最大）": N_INTERVALS,
           "窓の中の行の割合（評価）": round(float((buy == 0).mean()), 4) if len(buy) else None,
           "系列の無い会社": no_series, "2.02 が 2 件未満の会社": few,
           f"間隔 {SHORT_GAP_DAYS} 日未満の数": short_gaps,
           f"推定日を {LATE_DAYS} 日以上過ぎて降りたままの行": late,
           "評価期間の提出日（足のある日）": n_filings,
           "うち提出日の行が窓の中だった割合（記録だけ）": round(hit / n_filings, 4) if n_filings else None}
    return buy, doc


def _make(tag: str):
    lead = LEADS[tag]

    def detector(tr, te, feats, ctx):
        lag = int(ctx.get("evt_lag_days", DEFAULT_LAG_DAYS))
        if lag < 1:
            raise ValueError(f"⚠ evt_lag_days は 1 以上でなければならない: {lag}")
        return rule_buy(te, lead, lag)

    detector.__name__ = f"ew1_{tag}"
    return detector


for _tag, _name in NAMES.items():
    register("detector", _name)(_make(_tag))
