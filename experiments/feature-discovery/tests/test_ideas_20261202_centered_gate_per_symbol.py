"""レジストリ `20261202-centered-gate-per-symbol`: ベースレート差のゲートの π を銘柄ごとの訓練の上がる割合にした検知器（`ail/ideas/`）。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の H1 ／ H3 土台差の出力・`layer_order`・既存の登録名）／
   出力の契約（2 つ返す・行数・0〜100・列は H1 土台差と同じ）／ 定義どおり（銘柄ごとに 100 × σ(logit p − logit π_s)）／
   行が足りない銘柄は共通の π に戻る（全部戻れば既存の土台差と 1 ビットも同じ）／ 表記。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import contracts, names, registry
from ail.detectors import fwd
from ail.features import labels
from ail.ideas import i20261202_centered_gate_per_symbol as idea
from cli import build


def _panel(n_days=700, n_sym=4, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2015-01-02", periods=n_days, freq="D", tz="UTC")
    rows = []
    for i in range(n_sym):
        r = rng.normal(0.0002 + 0.0006 * i, 0.011, n_days)     # 銘柄ごとにドリフトを変える（π_s が割れるように）
        close = 100 * np.exp(np.cumsum(r))
        bars = pd.DataFrame({"ts": ts, "close": close})
        x = pd.DataFrame({"own_ret_1": np.r_[0.0, r[:-1]], "own_ret_5": pd.Series(r).rolling(5).sum().shift(1).to_numpy(),
                          "own_vol_20": pd.Series(r).rolling(20).std().shift(1).to_numpy(),
                          "own_trend20_dd": pd.Series(close).rolling(20).max().to_numpy() / close - 1.0})
        y = labels.build_scales(bars, list(idea.WINDOWS.values()))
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


def test_detector_contract_and_definition():
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    for tag, w in idea.WINDOWS.items():
        out = registry.resolve("detector", idea.name_of(tag, w))(tr, te, feats, _ctx(fwd_columns="own"))
        assert len(out) == 2                                   # 買い% ／ 記録（出口% は閾値売買の 100 − θ）
        buy, doc = out
        assert len(buy) == len(te)
        assert np.isfinite(buy).all() and np.all((buy >= 0) & (buy <= 100))
        raw, _d = fwd.forward_gate(w, tr, te, feats, _ctx(fwd_columns="own"))
        _c, dc = fwd.forward_gate(w, tr, te, feats, _ctx(fwd_columns="own"), center=True)
        assert doc["columns"] == dc["columns"]                 # 対の相手（土台差・own の絞り）と同じ列
        target = f"{labels.SCALE_PREFIX}{w}"
        trl = tr[tr[target].notna()]
        syms = te["symbol"].to_numpy()
        for s in np.unique(syms):
            pi = float((trl.loc[trl["symbol"] == s, target] > 0).mean())
            m = syms == s
            assert np.allclose(np.asarray(buy)[m], fwd.center_by_base(np.asarray(raw)[m], pi))
        assert len(doc["銘柄別の土台"]) == 4 and doc["共通に戻した銘柄"] == []
        assert doc["中心化"] == "銘柄別" and doc["min_rows"] == 252


def test_fallback_to_common_base_equals_existing_centered():
    """訓練の行が足りない銘柄は共通の π ＝ 全部戻れば既存の土台差と 1 ビットも同じ。"""
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    raw, _d = fwd.forward_gate(10, tr, te, feats, _ctx())
    base, per, cnt = idea.symbol_bases(tr, 10, min_rows=10**9)
    assert per == {} and sorted(cnt) == ["S0", "S1", "S2", "S3"]
    got = idea.center_per_symbol(raw, te["symbol"].to_numpy(), base, per)
    want, _w = fwd.forward_gate(10, tr, te, feats, _ctx(), center=True)
    assert np.array_equal(got, np.asarray(want))
    # 訓練に居ない銘柄も共通の π
    b = idea.center_per_symbol([60.0, 60.0], np.array(["S0", "ZZ"]), 0.5, {"S0": 0.6})
    assert abs(b[0] - 50.0) < 1e-9 and abs(b[1] - 60.0) < 1e-9


def test_existing_paths_are_unchanged():
    """⚠ 無い config は 1 ビットも変わらない: 登録するだけ・既存の登録名を上書きしない・既存の検知器の出力は前と同じ。"""
    old = {fwd.PICK_NAME, *fwd.EXTRA_NAMES, *fwd.CENTERED_NAMES, f"H1 先{fwd.WINDOW}日ゲート（全列・学習）"}
    avail = set(registry.available("detector"))
    assert set(idea.NAMES) <= avail and not (set(idea.NAMES) & old) and old <= avail
    assert build.layer_order(["own"]) == ["own"]
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    for tag, w in (("H1", 10), ("H3", 20)):
        for kw in ({}, {"fwd_columns": "own"}):
            got, _d = registry.resolve("detector", fwd.centered_name_of(tag, w))(tr, te, feats, _ctx(**kw))
            want, _w = fwd.forward_gate(w, tr, te, feats, _ctx(**kw), center=True)
            assert np.array_equal(np.asarray(got), np.asarray(want))
    snap = tr.copy()
    registry.resolve("detector", idea.NAMES[0])(tr, te, feats, _ctx())
    pd.testing.assert_frame_equal(tr, snap)                    # 検知器は渡されたテーブルを書き換えない


def test_spelling_registered():
    assert names.method_slug(idea.name_of("H1", 10)) == "h1-gate10-centered-sym"
    assert names.method_slug(idea.name_of("H3", 20)) == "h3-gate20-centered-sym"
    assert names.table()["method"][fwd.centered_name_of("H1", 10)] == "h1-gate10-centered"   # 既存の行は触っていない
