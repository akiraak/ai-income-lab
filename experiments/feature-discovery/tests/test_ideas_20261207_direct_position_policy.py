"""レジストリ `20261207-direct-position-policy`（2026-12-07 のステージ 2）: 費用を引いた損益が最大になる持つ割合を直接学ぶ検知器 DP1 2 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H1 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   出力の契約（行数・0〜100・2 つ返す）／ 勾配が数値微分と合う ／ 費用の取り方がシミュレーターと同じ ／ 持ち高が銘柄の境目を越えない ／
   評価の y と先の行は買い% に入らない ／ leak 対照の列はそのまま通って跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.detectors import fwd
from ail.ideas import i20261207_direct_position_policy as dp
from ail.validation.simulate import simulate

SPELL = {True: "direct-pos-mem", False: "direct-pos-nomem"}


def _panel(n_days=500, n_sym=4, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        x0 = np.zeros(n_days)
        e = rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        r = rng.normal(0.0003, 0.01, n_days)
        r[1:] += 0.002 * x0[:-1]                       # 続く信号
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50 * np.exp(np.cumsum(r))})
        lc = np.log(df["close"])
        df["y"] = lc.shift(-1) - lc
        df["y_fwd_10"] = lc.shift(-10) - lc
        df["own_x0"] = x0
        df["own_x1"] = rng.normal(size=n_days)
        df["own_trend_dd_20"] = rng.normal(size=n_days)     # 損切りのための列（見ない）
        rows.append(df.iloc[j * 7:])                        # 銘柄ごとに始まりが違う
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7, gap_days=20):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=gap_days)], p[p["ts"] >= cut]      # ⚠ 添字は付け直さない（本物の分割と同じ）


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx(**kw):
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, **kw}


def test_new_names_registered_spelled_and_existing_untouched():
    assert (dp.COST_BP, dp.HALF_BP, dp.L2, dp.MAX_ITER, dp.B0, dp.EPS) == (5.0, 2.5, 0.1, 200, 3.0, 0.01)     # 事前固定
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for m, name in dp.NAMES.items():
        assert name in registry.available("detector")
        key.update(鍵=name)
        assert names.trial_name(key) == f"own.{SPELL[m]}.ridge.shared@50"         # レジストリの key_shape
    # 既存の登録名と表記は前のまま
    for n in ("H1 先10日ゲート（全列・学習）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    key.update(鍵="全部使う（基準）")
    assert names.trial_name(key) == "own.all.ridge.shared@50"
    # 既存の検知器 H1 の出力は、このモジュールを読んでも 1 ビットも変わらない
    p = _panel()
    tr, te = _split(p)
    a, _ = registry.resolve("detector", "H1 先10日ゲート（全列・学習）")(tr, te, _feats(p), _ctx())
    b, _ = fwd.forward_gate(10, tr, te, _feats(p), _ctx())
    assert np.array_equal(a, b)


@pytest.mark.parametrize("memory", [True, False])
def test_contract_and_learns_to_rest(memory):
    p = _panel()
    tr, te = _split(p)
    det = registry.resolve("detector", dp.NAMES[memory])
    res = det(tr, te, _feats(p), _ctx())
    assert len(res) == 2                                                         # 出口% は返さない
    buy, doc = res
    assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
    assert doc["columns"] == ["own_x0", "own_x1"]                                # own_trend* は見ない
    assert doc["訓練の差bp"] > 5.0                                                # 強い信号なら「全部持つ」を訓練で超える
    assert doc["係数"]["own_x0"] > 0 and (memory or doc["u"] == 0.0)
    x = te["own_x0"].to_numpy()
    assert buy[x > 2].mean() > buy[x < -2].mean() + 30.0
    json.dumps(doc, ensure_ascii=False)                                          # 記録に書ける
    again, _ = det(tr, te, _feats(p), _ctx(seed=1))
    assert np.array_equal(buy, again)                                            # 乱数を使わない


@pytest.mark.parametrize("memory", [True, False])
def test_gradient_matches_numeric(memory):
    p = _panel(n_days=60, n_sym=3)
    lay = dp.Layout(p["symbol"], p["ts"])
    X, Y = p[["own_x0", "own_x1"]].to_numpy(), lay.grid(p["y"].to_numpy())
    theta = np.array([0.3, -0.2, 0.5] + ([1.2] if memory else []))
    _, g = dp.loss_grad(theta, X, Y, lay, memory)
    h = 1e-5
    for i in range(len(theta)):
        e = np.zeros(len(theta))
        e[i] = h
        num = (dp.loss_grad(theta + e, X, Y, lay, memory)[0] - dp.loss_grad(theta - e, X, Y, lay, memory)[0]) / (2 * h)
        assert g[i] == pytest.approx(num, rel=1e-4, abs=1e-5)


def test_cost_is_taken_like_the_simulator():
    """持ち高が 0 ／ 1 なら、損益の合計はシミュレーターの純利と同じ（末尾の強制清算の片道ぶんだけ違う）。"""
    rng = np.random.default_rng(3)
    y = rng.normal(0, 0.01, 40)
    hold = (rng.random(40) > 0.5).astype(float)
    hold[-1] = 1.0
    lay = dp.Layout(np.array(["A"] * 40), pd.date_range("2020-01-01", periods=40, freq="B"))
    got = dp.net_bp(lay.grid(hold), lay.grid(y), lay) * 40
    sim = simulate(100.0 * hold, y, 50.0, cost_bp=dp.COST_BP)
    assert np.array_equal(sim["pos"], hold.astype(int))
    assert got == pytest.approx(sim["net_bp"].sum() + dp.HALF_BP)


def test_positions_follow_time_and_do_not_cross_symbols():
    p = _panel(n_days=50, n_sym=3)
    z, u = p["own_x0"].to_numpy(), 1.5
    lay = dp.Layout(p["symbol"], p["ts"])
    got = lay.flat(dp.positions(z, u, lay))
    for s in p["symbol"].unique():                                               # 銘柄ごとに素朴なループで計算した値と同じ
        idx = np.flatnonzero((p["symbol"] == s).to_numpy())                      # p は時刻の順
        prev = 0.0
        for i in idx:
            prev = 1.0 / (1.0 + np.exp(-(z[i] + u * prev)))
            assert got[i] == pytest.approx(prev)
    perm = np.random.default_rng(0).permutation(len(p))                          # 行の並びに依らない
    q = p.iloc[perm]
    l2 = dp.Layout(q["symbol"], q["ts"])
    assert np.allclose(l2.flat(dp.positions(z[perm], u, l2)), got[perm])


@pytest.mark.parametrize("memory", [True, False])
def test_evaluation_labels_and_later_rows_do_not_reach_buy_pct(memory):
    p = _panel()
    tr, te = _split(p)
    det = registry.resolve("detector", dp.NAMES[memory])
    a, _ = det(tr, te, _feats(p), _ctx())
    b, _ = det(tr, te.assign(y=-0.5), _feats(p), _ctx())
    c, doc = det(tr, te.drop(columns=["y"]), _feats(p), _ctx())                  # ラベルの無い行でも動く
    assert np.array_equal(a, b) and np.array_equal(a, c)
    assert "差bp" not in doc["評価のp"]
    early = (te["ts"] < te["ts"].min() + pd.Timedelta(days=60)).to_numpy()       # 先の行を落としても前の行は同じ
    d, _ = det(tr, te[early], _feats(p), _ctx())
    assert np.allclose(a[early], d)


def test_missing_own_columns_stop():
    with pytest.raises(SystemExit):
        dp.input_columns(["own_trend_dd_20", "LEAK_y"])


@pytest.mark.parametrize("memory", [True, False])
def test_leak_column_passes_through_and_jumps(memory):
    p = _panel()
    q = p.assign(LEAK_future_ret=p["y"])
    tr, te = _split(q)
    buy, doc = registry.resolve("detector", dp.NAMES[memory])(tr, te, _feats(q), _ctx())
    assert "LEAK_future_ret" in doc["columns"]
    y = te["y"].to_numpy()
    assert buy[y > 0].mean() > buy[y < 0].mean() + 50.0
