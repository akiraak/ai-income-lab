"""レジストリ `20261128-hindsight-path-label`: 後から見て最適な持つ／休むの経路を当てる検知器 OP1 と、その基準線（`ail/ideas/`）。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・`layer_order`・渡したテーブル）／ 動的計画法が総当たりと同じ最適値 ／
   出力の契約（2 つ返す・行数・0〜100・列に own_trend と y_fwd_ が無い）／ 基準線の値域と再現性 ／ 表記。
"""

from __future__ import annotations

import itertools

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import contracts, names, registry
from ail.detectors import fwd
from ail.ideas import i20261128_hindsight_path_label as idea
from cli import build


def _panel(n_days=600, n_sym=4, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2015-01-02", periods=n_days, freq="D", tz="UTC")
    rows = []
    for i in range(n_sym):
        r = rng.normal(0.0004, 0.011, n_days)
        close = 100 * np.exp(np.cumsum(r))
        x = pd.DataFrame({"ts": ts, "close": close,
                          "own_ret_1": np.r_[0.0, r[:-1]],
                          "own_ret_5": pd.Series(r).rolling(5).sum().shift(1).to_numpy(),
                          "own_vol_20": pd.Series(r).rolling(20).std().shift(1).to_numpy(),
                          "own_trend20_dd": pd.Series(close).rolling(20).max().to_numpy() / close - 1.0})
        x["symbol"] = f"S{i}"
        x["y"] = np.r_[r[1:], np.nan]
        rows.append(x)
    return pd.concat(rows, ignore_index=True).sort_values(["ts", "symbol"]).dropna().reset_index(drop=True)


def _split(p, q=0.7):
    cut = pd.to_datetime(p["ts"]).quantile(q)
    return p[p["ts"] < cut], p[p["ts"] >= cut]


def _ctx(**kw):
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, **kw}


def test_optimal_path_matches_brute_force():
    rng = np.random.default_rng(1)
    for _ in range(30):
        r = rng.normal(0, 0.01, 9)
        for c in (0.0, 0.0005, 0.01):
            s = idea.optimal_path(r, c)
            best = max(idea.path_objective(r, np.array(b), c) for b in itertools.product((0, 1), repeat=len(r)))
            assert abs(idea.path_objective(r, s, c) - best) < 1e-12
    r = rng.normal(0, 0.01, 200)
    assert np.array_equal(idea.optimal_path(r, 0.0), (r > 0).astype(int)) or \
        abs(idea.path_objective(r, idea.optimal_path(r, 0.0), 0.0) - r[r > 0].sum()) < 1e-12
    # 罰が重いほど切り替えは減る
    sw = [int(np.abs(np.diff(idea.optimal_path(r, c))).sum()) for c in (0.0005, 0.01, 0.1)]
    assert sw[0] >= sw[1] >= sw[2]
    assert len(idea.optimal_path([], 0.01)) == 0


def test_detector_contract():
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    for name in idea.NAMES:
        out = registry.resolve("detector", name)(tr, te, feats, _ctx())
        assert len(out) == 2                                   # 買い% ／ 記録（出口% は閾値売買の 100 − θ）
        buy, doc = out
        buy = np.asarray(buy, dtype=float)
        assert len(buy) == len(te)
        assert np.isfinite(buy).all() and np.all((buy >= 0) & (buy <= 100))
        assert doc["columns"] and not any(c.startswith("own_trend") or c.startswith("y_fwd_") for c in doc["columns"])
        assert doc["末尾で捨てた日"] == idea.TAIL_DAYS
        assert 0.0 <= doc["併記"]["評価期間の経路との一致率"] <= 1.0
    # 罰 100bp の経路は 5bp より長く滞在する
    lab5 = idea._path_stats(tr, idea.path_labels(tr, 0.0005))
    lab100 = idea._path_stats(tr, idea.path_labels(tr, 0.01))
    assert lab100["切り替え"] <= lab5["切り替え"]


def test_baseline_contract():
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    for name in idea.BASELINES:
        fn = registry.resolve("model", name)
        a = np.asarray(fn(tr, te, feats, _ctx()))
        b = np.asarray(fn(tr, te, feats, _ctx()))
        assert len(a) == len(te) and set(np.unique(a)) <= {-1.0, 1.0}
        assert np.array_equal(a, b)                             # 同じシード・同じ fold なら同じ


def test_existing_paths_are_unchanged():
    """⚠ 無い config は 1 ビットも変わらない: 登録するだけ・既存の登録名を上書きしない・渡したテーブルを書き換えない。"""
    dets = set(registry.available("detector"))
    models = set(registry.available("model"))
    old = {fwd.PICK_NAME, *fwd.EXTRA_NAMES, *fwd.CENTERED_NAMES, f"H1 先{fwd.WINDOW}日ゲート（全列・学習）"}
    assert old <= dets
    assert set(idea.NAMES) <= dets and not (set(idea.NAMES) & old)
    assert set(idea.BASELINES) <= models and {"常に上（ドリフト）", "直前リターンの符号", "Ridge"} <= models
    assert build.layer_order(["own"]) == ["own"]
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    snap_tr, snap_te = tr.copy(), te.copy()
    registry.resolve("detector", idea.NAMES[0])(tr, te, feats, _ctx())
    registry.resolve("model", idea.BASELINES[0])(tr, te, feats, _ctx())
    pd.testing.assert_frame_equal(tr, snap_tr)
    pd.testing.assert_frame_equal(te, snap_te)


def test_spelling_registered():
    assert names.method_slug(idea.NAMES[0]) == "opt-path-c5"
    assert names.method_slug(idea.NAMES[1]) == "opt-path-c100"
    t = names.table()
    assert t["method"][idea.BASELINES[0]] == "rand-opt-path-c5"
    assert t["learner"][idea.BASELINES[1]] == "rand-opt-path-c100"
    assert t["method"][fwd.centered_name_of("H4", 40)] == "h4-gate40-centered"   # 既存の行は触っていない
