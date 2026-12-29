"""レジストリ `20261208-expert-trust-online`（2026-12-29 のステージ 2・2 回目）: 「常に持つ」とゲート 4 本の重みを毎日動かす HG1 2 本 ＋ 基準線 11 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の土台差のゲートの出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   損益と持ち高がシミュレーターと同じ ／ 確定した日が今日より前の損益だけを使う ／ 重みの更新が式どおり ／ 出力の契約（行数・0〜100）／
   基準線（動かさない形は 1 度買ったら降りない・入れ替えは損益の集まりを変えない）／ leak 対照の列はそのまま通る。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261208_expert_trust_online as hg
from ail.validation.simulate import simulate

H1C = "H1 先10日ゲート（全列・学習・土台差）"


def _panel(n_days=600, n_sym=8, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        x0, e = np.zeros(n_days), rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        r = rng.normal(0, 0.01, n_days)
        r[1:] += 0.002 * x0[:-1]
        s = pd.Series(np.cumsum(r))
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "own_ret_1": r, "own_x0": x0, "own_x1": rng.normal(size=n_days),
                           "own_trend20_dist": rng.normal(size=n_days), "y": s.shift(-1) - s})
        for w in hg.WINDOWS:
            df[f"y_fwd_{w}"] = s.shift(-w) - s
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.6, gap_days=60):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=gap_days)], p[p["ts"] >= cut].reset_index(drop=True)   # ⚠ 訓練の添字は付け直さない


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, "fwd_columns": "own"}


def _run(name, tr, te, feats):
    return registry.resolve("detector", name)(tr, te, feats, _ctx())


def _frame(n_days, symbols=("A", "B")):
    ts = pd.date_range("2024-01-01", periods=n_days, freq="B")
    return pd.DataFrame([{"ts": t, "symbol": s} for t in ts for s in symbols])


def _random_h(n, seed=0):
    H = (np.random.default_rng(seed).random((n, 5)) > 0.4).astype(float)
    H[:, 0] = 1.0
    return H


def test_new_names_registered_spelled_and_existing_untouched():
    assert hg.WINDOWS == (5, 10, 20, 40) and list(hg.W0) == [0.5, 0.125, 0.125, 0.125, 0.125] and hg.W0.sum() == 1.0   # 事前固定
    assert hg.BLOCK == 63 and hg.SEEDS == (0, 1, 2, 3, 4) and hg.SHARE == pytest.approx(1 / 63)
    assert hg.ETA == pytest.approx(np.sqrt(2 * np.log(5) / 63))
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for unit, name in hg.NAMES.items():
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own.hedge-gates-{unit}.ridge.shared@50"     # レジストリの key_shape
    slugs = {hg.FIXED_NAME: "hedge-gates-fixed", **{n: f"rand-hedge-gates-{u}-s{s}" for (u, s), n in hg.SHUFFLED.items()}}
    assert len(slugs) == 11
    for name, slug in slugs.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == slug
    # 既存の登録名と表記は前のまま
    for n in (H1C, "H3 先20日ゲート（全列・学習・土台差）", "H1 先10日ゲート（全列・学習）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    assert names.trial_name({**key, "鍵": H1C}) == "own.h1-gate10-centered.ridge.shared@50"
    # 既存の検知器の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(400)
    tr, te = _split(p)
    a, _ = _run(H1C, tr, te, _feats(p))
    b, _ = fwd.forward_gate(10, tr, te, _feats(p), _ctx(), center=True)
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_six():
    exp = config.resolve_experiment("dev_expert_trust_online")
    assert exp["detectors"] == list(hg.NAMES.values()) and exp["model"] == "Ridge" and exp["features_from"] == "trade_own_fwdmulti_a"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 6             # レジストリの n_trials_planned
    assert {hg.FIXED_NAME, *hg.SHUFFLED.values()} <= set(exp["baselines"])
    assert exp["cost_bp"] == hg.COST_BP and set(hg.WINDOWS) <= set(exp["label_scales"])


def test_gains_and_positions_match_the_simulator():
    te = _frame(80)
    lay = hg.Layout(te)
    rng = np.random.default_rng(1)
    y = rng.normal(0, 0.01, len(te))
    H = _random_h(len(te), 1)
    g = hg.row_gains(H, y, lay)
    buy = rng.choice([0.0, 30.0, 42.0, 50.0, 53.0, 57.0, 80.0], len(te))
    for s in ("A", "B"):
        idx = np.flatnonzero((te["symbol"] == s).to_numpy())
        for i in range(5):
            res = simulate(100.0 * H[idx, i], y[idx], 50.0, hg.COST_BP)
            net = res["net_bp"].copy()
            net[-1] += hg.COST_BP / 2.0 * res["forced_close"]                         # 末尾の清算だけは入れない
            assert np.allclose(g[idx, i] * 1e4, net, atol=1e-9)
        for th in hg.THETAS:
            assert np.array_equal(hg.held(buy, lay, th)[idx], simulate(buy[idx], y[idx], float(th))["pos"] == 1)


def test_arrival_is_the_day_after_confirmation():
    te = _frame(4)
    te = te[~((te["symbol"] == "A") & (te["ts"] == te["ts"].unique()[2]))].reset_index(drop=True)      # A は 3 日目の行が無い
    arr = pd.Series(hg.Layout(te).arrival())
    assert arr[(te["symbol"] == "A").to_numpy()].tolist() == [2, 4, -1]               # 1 行目は次の行（1）の翌日 ・ 2 行目は 3 の翌日
    assert arr[(te["symbol"] == "B").to_numpy()].tolist() == [2, 3, 4, -1]


def test_weights_follow_the_formula():
    G = np.random.default_rng(3).normal(0, 0.01, (30, 2, 5))
    G[:2] = np.nan
    G[10, 1] = np.nan                                                                 # 届かない日は初期値へ戻すだけ
    sigma = np.array([0.01, 0.02])
    W = hg.hedge(G, sigma)
    for u in range(2):
        w = hg.W0.copy()
        for t in range(30):
            if np.isfinite(G[t, u, 0]):
                v = w * np.exp(hg.ETA * G[t, u] / sigma[u])
                w = v / v.sum()
            w = (1 - hg.SHARE) * w + hg.SHARE * hg.W0
            assert np.allclose(W[t, u], w, atol=1e-12)
    assert np.array_equal(W[0, 0], hg.W0) and np.array_equal(W[1, 1], hg.W0)          # 損益が届く前は初期値のまま
    assert np.allclose(W.sum(axis=2), 1.0)
    # 下げ続ける間に休んでいた 1 本へ重みが移り、買い% が 50 を割る
    H = np.array([1.0, 0.0, 1.0, 1.0, 1.0])
    down = hg.hedge(np.tile(-0.01 * H, (60, 1, 1)), np.array([0.01]))
    assert down[-1, 0, 1] > 0.5 and 100.0 * (down[-1, 0] * H).sum() < 50.0


def test_tie_stays_exactly_fifty():
    """全部が同じ持ち高だった後にゲートが全部休んだ日は、ちょうど 50（丸めの誤差で売り買いを決めない）。"""
    te = _frame(100)
    lay = hg.Layout(te)
    H = np.ones((len(te), 5))
    H[lay.pos >= 60, 1:] = 0.0
    tr = _frame(50)
    y = np.random.default_rng(4).normal(0, 0.01, len(te) + len(tr))
    te, tr = te.assign(y=y[:len(te)]), tr.assign(y=y[len(te):])
    for unit in hg.UNITS:
        W, _ = hg._weights(unit, H, tr, te, lay)
        buy = hg.combine(H, W, lay, unit)
        assert (buy[lay.pos < 60] == 100.0).all() and (buy[lay.pos == 60] == 50.0).all()


def test_only_confirmed_gains_move_the_weights():
    te, tr = _frame(120), _frame(60)
    rng = np.random.default_rng(5)
    te, tr = te.assign(y=rng.normal(0, 0.01, len(te))), tr.assign(y=rng.normal(0, 0.01, len(tr)))
    lay, H, cut = hg.Layout(te), _random_h(len(te), 5), 70
    te2 = te.copy()
    te2.loc[lay.pos >= cut, "y"] = -te2.loc[lay.pos >= cut, "y"] - 0.05
    for unit in hg.UNITS:
        a, b = hg._weights(unit, H, tr, te, lay)[0], hg._weights(unit, H, tr, te2, lay)[0]
        assert np.array_equal(a[:cut + 2], b[:cut + 2])                               # 日 cut の y は cut＋1 に確定 ＝ cut＋2 から使う
        assert not np.allclose(a[cut + 2:cut + 12], b[cut + 2:cut + 12])


def test_contract_and_no_lookahead_through_the_detector():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    pos = hg.Layout(te).pos
    late = pos >= 100
    te_y = te.copy()
    te_y.loc[late, "y"] = -te_y.loc[late, "y"] - 0.05
    te_x = te.copy()
    te_x.loc[late, ["own_x0", "own_x1"]] = 9.0
    for name in hg.NAMES.values():
        res = _run(name, tr, te, feats)
        assert len(res) == 2                                                          # 出口% は返さない
        buy, doc = res
        assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
        assert doc["columns"] == ["own_ret_1", "own_x0", "own_x1"]                    # own_trend* は見ない
        assert set(doc["ゲート"]) == {"5", "10", "20", "40"} and set(doc["保有日率"]) == {"50", "55", "60"}
        assert 0 < doc["常に持つの重みの最小値"] <= 0.5 + 1e-9
        json.dumps(doc, ensure_ascii=False)                                           # 記録に書ける
        assert np.array_equal(buy, _run(name, tr, te, feats)[0])                      # 同じ入力なら同じ
        fwd_cols = [f"y_fwd_{w}" for w in hg.WINDOWS]
        assert np.array_equal(buy, _run(name, tr, te.drop(columns=fwd_cols), feats)[0])       # 評価の先 W 日のラベルは読まない
        assert np.array_equal(buy[pos < 102], _run(name, tr, te_y, feats)[0][pos < 102])      # 後ろの y を壊しても前は同じ
        assert np.allclose(buy[~late], _run(name, tr, te_x, feats)[0][~late], atol=1e-9)      # 後ろの列を壊しても前は同じ
        with pytest.raises(SystemExit):
            _run(name, tr, te.drop(columns=["y"]), feats)


def test_shuffled_gains_keep_the_same_days_in_another_order():
    G = np.random.default_rng(6).normal(size=(200, 3, 5))
    G[:2] = np.nan
    out = hg.shuffle_days(G, 0)
    assert np.isnan(out[:2]).all() and np.isfinite(out[2:]).all()
    assert not np.array_equal(out[2:], G[2:])
    assert np.array_equal(np.sort(out[2:, 0, 0]), np.sort(G[2:, 0, 0]))
    assert np.array_equal(out, hg.shuffle_days(G, 0), equal_nan=True)
    assert hg.shuffle_days(G[:40], 0) is not None and np.array_equal(hg.shuffle_days(G[:40], 0), G[:40], equal_nan=True)   # 塊が 1 つなら入れ替えない


def test_baselines_contract_and_fixed_weights_never_sell():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    fixed = registry.resolve("model", hg.FIXED_NAME)(tr, te, feats, _ctx())
    assert len(fixed) == len(te) and set(np.unique(fixed)) <= {-1.0, 1.0}
    for s in te["symbol"].unique():
        v = fixed[(te["symbol"] == s).to_numpy()]
        assert (np.diff(v) >= 0).all()                                                # 「常に持つ」が 0.5 ＝ 1 度買ったら降りない
    for unit in hg.UNITS:
        fn = registry.resolve("model", hg.SHUFFLED[(unit, 0)])
        v = fn(tr, te, feats, _ctx())
        assert len(v) == len(te) and set(np.unique(v)) <= {-1.0, 1.0}
        assert np.array_equal(v, fn(tr, te, feats, _ctx()))


def test_leak_column_passes_through_and_jumps():
    p = _panel()
    p["LEAK_fwd_20"] = p["y_fwd_20"].fillna(0.0)
    tr, te = _split(p)
    H, docs = hg.experts(tr, te, _feats(p), _ctx())
    assert "LEAK_fwd_20" in docs["20"]["columns"]
    y = te["y_fwd_20"].to_numpy()
    ok = np.isfinite(y)
    i = 1 + hg.WINDOWS.index(20)
    assert H[ok & (y > 0), i].mean() > H[ok & (y < 0), i].mean() + 0.5
