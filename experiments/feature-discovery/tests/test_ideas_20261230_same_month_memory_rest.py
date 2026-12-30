"""レジストリ `20261230-same-month-memory-rest`（2026-12-30 のステージ 2）: 過去の同じ暦月の記憶で月ごとに休む銘柄を決める SM1 ＋ 基準線 10 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存のゲートの出力）／ 月のリターンはその月の行の y の合計と同じ ／
   切れた月は使わない ／ 記憶は手計算と同じ ／ 未来の終値を読まない ／ 休む数は基準線と同じ ／ leak の列で跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261230_same_month_memory_rest as sm

H1C = "H1 先10日ゲート（全列・学習・土台差）"
LATE = 1930                      # S8 の最初の日（2012 年の半ば ＝ 同じ月が 5 回に届かない）


def _panel(planted=True, n_sym=9, seed=0):
    """2005〜2016 年の営業日。planted なら Sj は j + 1 月の行の損益が弱い。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2005-01-03", "2016-12-30", freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        y = rng.normal(0, 0.005, len(ts)) - (0.006 * (ts.month == j + 1) if planted else 0.0)
        s = pd.Series(np.concatenate([[0.0], np.cumsum(y)[:-1]]))
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50.0 * np.exp(s), "own_x0": rng.normal(size=len(ts)),
                           "own_x1": rng.normal(size=len(ts)), "y": s.shift(-1) - s, "y_fwd_10": s.shift(-10) - s,
                           "y_fwd_20": s.shift(-20) - s})
        rows.append(df.iloc[LATE if j == 8 else 0:])
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).reset_index(drop=True)


def _split(p, frac=0.7, gap_days=90):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=gap_days)], p[p["ts"] >= cut].reset_index(drop=True)


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, "fwd_columns": "own"}


FEATS = ["own_x0", "own_x1"]


def _run(key, tr, te, feats=FEATS):
    return registry.resolve("detector", sm.NAMES[key])(tr, te, feats, _ctx())


def test_new_names_registered_spelled_and_existing_untouched():
    key = dict(鍵="", モデル="規則（学習なし）", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own trend", 層="adjusted", 期間="1995-08-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for k, name in sm.NAMES.items():
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own-trend.same-month-{k}.rule.shared~p1995-08-31@50"
    assert len(sm.SHIFTED) == 10
    for (k, s), name in sm.SHIFTED.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == f"rand-same-month-{k}-s{s}"
    # 既存の登録名・表記・出力は、このモジュールを読んでも 1 ビットも変わらない
    assert names.method_slug(H1C) == "h1-gate10-centered" and names.learner_slug("規則（学習なし）") == "rule"
    tr, te = _split(_panel(n_sym=6))
    a, _ = registry.resolve("detector", H1C)(tr, te, FEATS, _ctx())
    b, _ = fwd.forward_gate(10, tr, te, FEATS, _ctx(), center=True)
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_two():
    exp = config.resolve_experiment("dev_same_month_memory")
    assert exp["detectors"] == list(sm.NAMES.values()) and exp["features_from"] == "trend_scales_1995"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 2             # レジストリの n_trials_planned
    assert set(exp["baselines"]) >= set(sm.SHIFTED.values())
    registry.resolve("model", exp["model"])


def test_month_return_is_the_sum_of_that_months_rows():
    p = _panel(n_sym=2)
    R = sm.month_returns(p)
    m = 2010 * 12 + 4                                                                 # 2010 年 5 月
    want = p[(p["symbol"] == "S1") & (p["ts"].dt.year == 2010) & (p["ts"].dt.month == 5)]["y"].sum()
    assert R.loc[m, "S1"] == pytest.approx(want, abs=1e-12)
    assert R.iloc[0].isna().all() and R.iloc[-1].isna().all()                         # 最初と最後の月は切れているかもしれない
    cut = p[(p["ts"] < "2010-03-15") | (p["ts"] >= "2010-08-16")]
    R2 = sm.month_returns(cut)
    base = 2010 * 12
    assert R2.loc[base + 1].notna().all() and R2.loc[base + 2: base + 7].isna().all().all() and R2.loc[base + 8].notna().all()


def test_memory_matches_hand_calculation_and_rests_the_weak_month():
    p = _panel()
    tr, te = _split(p)
    R = sm.month_returns(pd.concat([tr, te], ignore_index=True))
    rel = R.sub(R.mean(axis=1), axis=0)
    m = 2015 * 12 + 2
    value, n = sm.memory(rel, m)
    past = rel.loc[: m - 1, "S2"].dropna()
    same = past[past.index % 12 == 2]
    assert n[2] == len(same) >= sm.MIN_YEARS and value[2] == pytest.approx(same.mean() - past.mean(), abs=1e-12)
    buy, doc = _run("rest33", tr, te)
    month = te["ts"].dt.month.to_numpy()
    for j in range(8):
        weak = (te["symbol"] == f"S{j}").to_numpy() & (month == j + 1)
        assert weak.any() and (buy[weak] == 0.0).all()
    assert (buy[(te["symbol"] == "S8").to_numpy()] == 100.0).all()                    # 過去の同じ月が 5 回未満 ＝ 並べずに持つ
    assert doc["持った組 − 休んだ組"]["差bp/月"] > 100


def test_contract_and_rest_counts():
    tr, te = _split(_panel())
    before = te.copy()
    for key, k in (("rest33", 3), ("rest20", 2)):                                     # 並べるのは 8 本 ＝ 2.67 → 3 ・ 1.6 → 2
        res = _run(key, tr, te)
        assert len(res) == 2
        buy, doc = res
        assert len(buy) == len(te) and set(np.unique(buy)) == {0.0, 100.0} and doc["columns"] == []
        json.dumps(doc, ensure_ascii=False)
        assert np.array_equal(buy, _run(key, tr, te)[0])
        months = sm._month(te["ts"])
        rested = pd.DataFrame({"m": months, "s": te["symbol"], "b": buy})
        assert (rested.groupby(["m", "s"])["b"].nunique() == 1).all()                 # 月の中では変わらない
        count = rested[rested["b"] == 0].groupby("m")["s"].nunique().reindex(np.unique(months), fill_value=0)
        assert (count == k).all()
        for s in (0, 1):
            v = registry.resolve("model", sm.SHIFTED[(key, s)])(tr, te, FEATS, _ctx())
            assert len(v) == len(te) and set(np.unique(v)) == {-1.0, 1.0}
            off = pd.DataFrame({"m": months, "s": te["symbol"], "v": v})
            assert (off[off["v"] < 0].groupby("m")["s"].nunique() == k).all()         # 休む数は SM1 と同じ
            assert not np.array_equal(v > 0, buy > 0)
    pd.testing.assert_frame_equal(te, before)


def test_random_shift_never_uses_the_same_month():
    syms = [f"S{j}" for j in range(200)]
    a = sm.random_shift(syms, 0, {"seed": 0})
    assert a.min() >= 1 and a.max() <= 11 and len(np.unique(a)) == 11
    assert np.array_equal(a, sm.random_shift(syms, 0, {"seed": 0})) and not np.array_equal(a, sm.random_shift(syms, 1, {"seed": 0}))


def test_no_lookahead():
    tr, te = _split(_panel())
    months = sm._month(te["ts"])
    m = 2015 * 12 + 5
    first = te.loc[months == m, "ts"].min()
    broken = te.copy()
    late = (te["ts"] > first).to_numpy()
    broken.loc[late, "close"] *= np.random.default_rng(1).uniform(0.5, 2.0, late.sum())
    broken["y"] = 9.0                                                                 # 評価のラベルは読まない
    for key in sm.NAMES:
        a, b = _run(key, tr, te)[0], _run(key, tr, broken)[0]
        assert np.array_equal(a[months <= m], b[months <= m])                         # 月 m の決定は m の最初の行の終値まで
        for s in (0, 1):
            fn = registry.resolve("model", sm.SHIFTED[(key, s)])
            assert np.array_equal(fn(tr, te, FEATS, _ctx())[months <= m], fn(tr, broken, FEATS, _ctx())[months <= m])


def test_leak_column_jumps():
    p = _panel(planted=False)
    p["LEAK_future_ret"], p["LEAK_fwd_20"] = p["y"], p["y_fwd_20"]
    tr, te = _split(p)
    _, plain = _run("rest33", tr, te)
    _, leak = _run("rest33", tr, te, [*FEATS, "LEAK_future_ret", "LEAK_fwd_20"])
    assert leak["columns"] == ["LEAK_fwd_20"]
    assert leak["持った組 − 休んだ組"]["差bp/月"] > plain["持った組 − 休んだ組"]["差bp/月"] + 100
    assert leak["持った組 − 休んだ組"]["t"] > 5
