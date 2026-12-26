"""レジストリ `20261208-partial-pool-ridge`（2026-12-08 のステージ 2）: 共通の係数に縮めたグループごとのずれを足す PP1 2 本 ＋ 基準線 5 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H3 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   解が「積の列を足した 1 本の Ridge」と同じ ／ ずれが残らなければ共通だけ ＝ H3 と bit で同じ ／ ずれが残るデータでは H3 より当たる ／
   出力の契約（行数・0〜100）／ 評価のラベルと先の日を見ない ／ 基準線はクラスタの大きさを保つ ／ leak 対照の列はそのまま通る。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import Ridge

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261208_partial_pool_ridge as pp

H3 = "H3 先20日ゲート（全列・学習）"


def _panel(n_days=900, seed=0):
    """12 銘柄 ＝ 4 銘柄 × 3 組。組ごとに x0 への反応の符号が違い、期間をまたいで残る（共通の係数 1 本では拾いきれない）。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for g, slope in enumerate((1.0, -1.0, 0.3)):
        fac = rng.normal(0, 0.02, n_days)
        for j in range(4):
            x0, e = np.zeros(n_days), rng.normal(size=n_days)
            for i in range(1, n_days):
                x0[i] = 0.95 * x0[i - 1] + e[i]
            r = fac + rng.normal(0, 0.01, n_days)
            r[1:] += 0.004 * slope * x0[:-1]
            lc = np.cumsum(r)
            df = pd.DataFrame({"symbol": f"G{g}S{j}", "ts": ts, "own_ret_1": r, "own_x0": x0, "own_x1": rng.normal(size=n_days),
                               "own_trend20_dist": rng.normal(size=n_days)})
            s = pd.Series(lc)
            df["y"] = s.shift(-1) - s
            df["y_fwd_20"] = s.shift(-20) - s
            rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7, gap_days=45):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=gap_days)], p[p["ts"] >= cut].reset_index(drop=True)   # ⚠ 訓練の添字は付け直さない


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, "fwd_columns": "own"}


def _run(name, tr, te, feats):
    return registry.resolve("detector", name)(tr, te, feats, _ctx())


def _ic(te, buy):
    y = te["y_fwd_20"].to_numpy()
    ok = np.isfinite(y)
    return float(np.corrcoef(np.asarray(buy)[ok], y[ok])[0, 1])


def test_new_names_registered_spelled_and_existing_untouched():
    assert pp.W == 20 and pp.N_CLUSTERS == 8 and pp.SEEDS == (0, 1, 2, 3, 4)          # 事前固定
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for kind, name in pp.NAMES.items():
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own.ppool-{kind}20.ridge.shared@50"     # レジストリの key_shape
    for s, name in pp.BASELINES.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == f"rand-ppool-clu20-s{s}"
    # 既存の登録名と表記は前のまま
    for n in (H3, "H3 先20日ゲート（全列・学習・土台差）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    assert names.trial_name({**key, "鍵": H3}) == "own.h3-gate20.ridge.shared@50"
    assert names.trial_name({**key, "鍵": "全部使う（基準）"}) == "own.all.ridge.shared@50"
    # 既存の検知器 H3 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(500)
    tr, te = _split(p)
    a, _ = _run(H3, tr, te, _feats(p))
    b, _ = fwd.forward_gate(20, tr, te, _feats(p), _ctx())
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_six():
    exp = config.resolve_experiment("dev_partial_pool_ridge")
    assert exp["detectors"] == list(pp.NAMES.values()) and exp["model"] == "Ridge" and exp["features_from"] == "trade_own_fwdmulti_a"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 6             # レジストリの n_trials_planned
    assert set(pp.BASELINES.values()) <= set(exp["baselines"])


def test_solution_equals_one_ridge_with_interaction_columns():
    rng = np.random.default_rng(1)
    n, k, lam, alpha = 600, 4, 37.0, 1.0
    X, g = rng.normal(size=(n, 3)), rng.integers(0, k, n)
    y = 0.2 + X @ np.array([0.5, -0.3, 0.1]) + 0.4 * g * X[:, 0] + rng.normal(size=n)
    Z = pp.design(X)
    beta, b = pp.solve_pooled(*pp.grams(Z, y, g, k)[:2], lam, alpha)
    scale = np.sqrt(alpha / lam)                                                      # 罰 λ ＝ 列を縮めて罰 α
    inter = np.column_stack([scale * Z * (g == j)[:, None] for j in range(k)])
    m = Ridge(alpha=alpha).fit(np.column_stack([X, inter]), y)
    assert np.allclose(beta, np.r_[m.intercept_, m.coef_[:3]], atol=1e-8)
    assert np.allclose(b.ravel(), m.coef_[3:] * scale, atol=1e-8)
    # 罰が大きければ共通だけの Ridge に近づく
    far, b_far = pp.solve_pooled(*pp.grams(Z, y, g, k)[:2], 1e9, alpha)
    base = Ridge(alpha=alpha).fit(X, y)
    assert np.allclose(far, np.r_[base.intercept_, base.coef_], atol=1e-4) and np.abs(b_far).max() < 1e-4


def test_penalty_formula_purge_and_fallback():
    rng = np.random.default_rng(2)
    n_days, k = 400, 4
    day = np.repeat(np.arange(n_days), k)
    days = pd.date_range("2020-01-01", periods=n_days, freq="B")[day]
    g = np.tile(np.arange(k), n_days)
    Z = pp.design(rng.normal(size=(n_days * k, 2)))
    slope = np.array([1.0, -1.0, 0.5, -0.5])[g]
    noise = rng.normal(size=len(g))
    y = slope * Z[:, 1] + noise
    lam, doc = pp.penalty(Z, y, g, k, days, 1.0)
    assert lam is not None and doc["共通だけ"] is False and 0 < doc["共分散÷分散"] <= 1
    n_bar, r = (180 + 200) / 2, doc["共分散÷分散"]
    assert lam == pytest.approx(max(n_bar * (1 - r) / r, 1.0), rel=0.02)
    # 前半の末尾 20 営業日は読まない
    y2 = y.copy()
    y2[(day >= 180) & (day < 200)] += 100.0
    assert pp.penalty(Z, y2, g, k, days, 1.0) == (lam, doc)
    # 前半と後半でずれが逆さまなら共分散は負 ＝ 共通だけ
    lam3, doc3 = pp.penalty(Z, np.where(day < 200, slope, -slope) * Z[:, 1] + noise, g, k, days, 1.0)
    assert lam3 is None and doc3["共通だけ"] is True and doc3["共分散÷分散"] < 0
    # 行が足りなければ共通だけ
    few = day < 30
    assert pp.penalty(Z[few], y[few], g[few], k, days[few], 1.0)[0] is None


def test_common_only_is_bit_identical_to_h3(monkeypatch):
    p = _panel(500)
    tr, te = _split(p)
    monkeypatch.setattr(pp, "penalty", lambda *a, **k: (None, {"λ": None, "共通だけ": True}))
    base, bdoc = _run(H3, tr, te, _feats(p))
    for name in pp.NAMES.values():
        buy, doc = _run(name, tr, te, _feats(p))
        assert np.array_equal(buy, base)
        assert doc["columns"] == bdoc["columns"] and doc["a"] == bdoc["a"] and doc["訓練の行"] == bdoc["訓練の行"]


def test_contract_and_persistent_deviations_beat_common():
    p = _panel()
    tr, te = _split(p)
    base, _ = _run(H3, tr, te, _feats(p))
    for kind, name in pp.NAMES.items():
        res = _run(name, tr, te, _feats(p))
        assert len(res) == 2                                                          # 出口% は返さない
        buy, doc = res
        assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
        assert doc["columns"] == ["own_ret_1", "own_x0", "own_x1"]                    # own_trend* は見ない
        assert doc["ずれの罰"]["共通だけ"] is False and doc["ずれの罰"]["グループの数"] == {"sym": 12, "clu": 8}[kind]
        assert doc["訓練と評価期間のずれの相関"]["係数"] > 0.5                        # 残るずれは評価期間でも見える
        assert set(doc["予測値の中の標準偏差bp"]) == {"共通", "切片のずれ", "係数のずれ"}
        assert _ic(te, buy) > _ic(te, base) + 0.1
        json.dumps(doc, ensure_ascii=False)                                           # 記録に書ける
        assert np.array_equal(buy, _run(name, tr, te, _feats(p))[0])                  # 同じ入力なら同じ


def test_no_evaluation_labels_and_no_lookahead():
    p = _panel(600)
    tr, te = _split(p)
    feats = _feats(p)
    days = np.sort(te["ts"].unique())
    late = (te["ts"] >= days[len(days) // 2]).to_numpy()
    te2 = te.copy()
    te2.loc[late, ["own_ret_1", "own_x0"]] = 9.0
    for name in pp.NAMES.values():
        a, _ = _run(name, tr, te, feats)
        assert np.array_equal(a, _run(name, tr, te.drop(columns=["y", "y_fwd_20"]), feats)[0])    # 評価のラベルは併記だけ
        assert np.allclose(a[~late], _run(name, tr, te2, feats)[0][~late], atol=1e-9)             # 後ろ半分を壊しても前半分は同じ


def test_unknown_symbol_uses_common_part_and_missing_label_stops():
    p = _panel(600)
    tr, te = _split(p)
    assert list(pp.codes(["A", "Z"], {"A": 0})) == [0, -1]
    for name in pp.NAMES.values():
        buy, _ = _run(name, tr[tr["symbol"] != "G0S0"], te, _feats(p))
        assert np.isfinite(buy).all()
        with pytest.raises(SystemExit):
            _run(name, tr.drop(columns=["y_fwd_20"]), te, _feats(p))


def test_shuffled_baseline_keeps_cluster_sizes():
    p = _panel(600)
    tr, te = _split(p)
    real = pp.groups_of("clu", tr)
    outs = [pp.groups_of("clu", tr, shuffle=s) for s in pp.SEEDS]
    for m in outs:
        assert set(m) == set(real) and sorted(m.values()) == sorted(real.values())
    assert any(m != real for m in outs) and any(m != outs[0] for m in outs[1:])
    fn = registry.resolve("model", pp.BASELINES[0])
    a = np.asarray(fn(tr, te, _feats(p), _ctx()), dtype=float)
    assert len(a) == len(te) and np.isfinite(a).all() and (np.abs(a) <= 50).all()
    assert np.array_equal(a, fn(tr, te, _feats(p), _ctx()))


def test_leak_column_passes_through_and_jumps():
    p = _panel(600)
    p["LEAK_fwd_20"] = p["y_fwd_20"].fillna(0.0)
    tr, te = _split(p)
    y = te["y_fwd_20"].to_numpy()
    ok = np.isfinite(y)
    for name in pp.NAMES.values():
        buy, doc = _run(name, tr, te, _feats(p))
        assert "LEAK_fwd_20" in doc["columns"]
        assert buy[ok & (y > 0)].mean() > buy[ok & (y < 0)].mean() + 30.0
