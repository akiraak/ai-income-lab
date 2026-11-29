"""レジストリ `20261129-horizon-slope-centered`: 先 40 日と先 5 日の土台差の開きを買い% にする検知器 H6（`ail/ideas/`）。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の H2 ／ H4 土台差の出力・`layer_order`・既存の登録名）／
   出力の契約（2 つ返す・行数・0〜100・列は H4 土台差と同じ）／ 定義どおり（100 × σ(z40 − z5)）／ 表記。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import contracts, names, registry
from ail.detectors import fwd
from ail.features import labels
from ail.ideas import i20261129_horizon_slope_centered as idea
from cli import build


def _panel(n_days=700, n_sym=4, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2015-01-02", periods=n_days, freq="D", tz="UTC")
    rows = []
    for i in range(n_sym):
        r = rng.normal(0.0006, 0.011, n_days)
        close = 100 * np.exp(np.cumsum(r))
        bars = pd.DataFrame({"ts": ts, "close": close})
        x = pd.DataFrame({"own_ret_1": np.r_[0.0, r[:-1]], "own_ret_5": pd.Series(r).rolling(5).sum().shift(1).to_numpy(),
                          "own_vol_20": pd.Series(r).rolling(20).std().shift(1).to_numpy(),
                          "own_trend20_dd": pd.Series(close).rolling(20).max().to_numpy() / close - 1.0})
        y = labels.build_scales(bars, [idea.SHORT, idea.LONG])
        d = pd.concat([bars, x, y], axis=1)
        d["symbol"] = f"S{i}"
        d["y"] = np.r_[r[1:], np.nan]
        rows.append(d)
    return pd.concat(rows, ignore_index=True).sort_values(["ts", "symbol"]).dropna().reset_index(drop=True)


def _split(p, q=0.7):
    cut = pd.to_datetime(p["ts"]).quantile(q)
    return p[p["ts"] < cut], p[p["ts"] >= cut]


def _ctx(**kw):
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, **kw}


def test_centered_logit_inverts_center_by_base():
    p = np.array([1.0, 20.0, 50.0, 73.0, 99.0])
    for base in (0.3, 0.55, 0.8):
        b = fwd.center_by_base(p, base)
        z = np.log(np.clip(p / 100, 0.005, 0.995) / (1 - np.clip(p / 100, 0.005, 0.995))) - np.log(base / (1 - base))
        assert np.allclose(idea.centered_logit(b), z, atol=1e-9)
    assert np.allclose(idea.slope_pct([50.0, 80.0], [50.0, 80.0]), 50.0)   # 同じなら 50
    assert abs(idea.slope_pct([80.0], [50.0])[0] - 80.0) < 1e-9      # 短い側が土台どおり（z 0）なら長い側そのまま


def test_detector_contract_and_definition():
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    out = registry.resolve("detector", idea.NAME)(tr, te, feats, _ctx(fwd_columns="own"))
    assert len(out) == 2                                       # 買い% ／ 記録（出口% は閾値売買の 100 − θ）
    buy, doc = out
    assert len(buy) == len(te)
    assert np.isfinite(buy).all() and np.all((buy >= 0) & (buy <= 100))
    b40, d40 = fwd.forward_gate(40, tr, te, feats, _ctx(fwd_columns="own"), center=True)
    b5, _d5 = fwd.forward_gate(5, tr, te, feats, _ctx(fwd_columns="own"), center=True)
    z = idea.centered_logit(b40) - idea.centered_logit(b5)
    assert np.allclose(buy, 100.0 / (1.0 + np.exp(-z)))
    assert doc["columns"] == d40["columns"]                    # 対の相手（H4 土台差・own の絞り）と同じ列
    assert not any(c.startswith("own_trend") or c.startswith(labels.SCALE_PREFIX) for c in doc["columns"])
    assert doc["windows"] == [40, 5] and doc["中心化"] is True


def test_existing_paths_are_unchanged():
    """⚠ 無い config は 1 ビットも変わらない: 登録するだけ・既存の登録名を上書きしない・既存の検知器の出力は前と同じ。"""
    assert idea.NAME in registry.available("detector")
    old = {fwd.PICK_NAME, *fwd.EXTRA_NAMES, *fwd.CENTERED_NAMES, f"H1 先{fwd.WINDOW}日ゲート（全列・学習）"}
    assert idea.NAME not in old and old <= set(registry.available("detector"))
    assert build.layer_order(["own"]) == ["own"]
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    for tag, w in (("H4", 40), ("H2", 5)):
        for kw in ({}, {"fwd_columns": "own"}):
            got, _d = registry.resolve("detector", fwd.centered_name_of(tag, w))(tr, te, feats, _ctx(**kw))
            want, _w = fwd.forward_gate(w, tr, te, feats, _ctx(**kw), center=True)
            assert np.array_equal(np.asarray(got), np.asarray(want))
    snap = tr.copy()
    registry.resolve("detector", idea.NAME)(tr, te, feats, _ctx())
    pd.testing.assert_frame_equal(tr, snap)                    # 検知器は渡されたテーブルを書き換えない


def test_spelling_registered():
    assert names.method_slug(idea.NAME) == "h6-slope40-5-centered"
    assert names.table()["method"][fwd.centered_name_of("H4", 40)] == "h4-gate40-centered"   # 既存の行は触っていない
