"""レジストリ `20261229-reentry-only-below-sma`（2026-12-29 のステージ 2）: 200 日線の下の行だけで戻る日を学ぶ RE1 ＋ 基準線 6 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H3 の出力）／ 識別項目の表記 ／ 線の上は常に 100 ／
   線の上の訓練の行と訓練の末尾 20 行は読まない ／ 行が足りなければ規則だけ ／ 評価のラベルと先の日を見ない ／
   乱数の基準線は持つ日の数が検知器と同じ ／ leak 対照の列はそのまま通る。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261229_reentry_only_below_sma as re1

H3 = "H3 先20日ゲート（全列・学習）"


def _panel(n_days=900, n_sym=10, seed=0):
    """線の下にいる間だけ、own_x0（ゆっくり動く列）が翌日からのリターンを決める。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        dist = 0.1 * np.sin(2 * np.pi * (np.arange(n_days) / 120.0 + j / n_sym))
        x0, e = np.zeros(n_days), rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        r = rng.normal(0, 0.01, n_days)
        r[1:] += 0.004 * x0[:-1] * (dist[:-1] < 0)
        s = pd.Series(np.cumsum(r))
        rows.append(pd.DataFrame({"symbol": f"S{j}", "ts": ts, "own_ret_1": r, "own_x0": x0, "own_x1": rng.normal(size=n_days),
                                  "own_trend200_dist": dist, "y": s.shift(-1) - s, "y_fwd_20": s.shift(-20) - s}))
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7, gap_days=45):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=gap_days)], p[p["ts"] >= cut].reset_index(drop=True)   # ⚠ 訓練の添字は付け直さない


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8}


def _run(tr, te, feats, name=re1.NAME):
    return registry.resolve("detector", name)(tr, te, feats, _ctx())


def test_new_names_registered_spelled_and_existing_untouched():
    assert (re1.LINE, re1.W, re1.MIN_ROWS, re1.SEEDS) == (200, 20, 1000, (0, 1, 2, 3, 4))      # 事前固定
    key = dict(鍵=re1.NAME, モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own trend", 層="adjusted", 期間="1995-08-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    assert re1.NAME in registry.available("detector")
    assert names.trial_name(key) == "own-trend.reentry20-sma200.ridge.shared~p1995-08-31@50"
    for name, slug in {re1.RULE_NAME: "rest-below-sma200", **{n: f"rand-reentry20-sma200-s{s}" for s, n in re1.BASELINES.items()}}.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == slug
    # 既存の登録名と表記は前のまま
    for n in (H3, "C3 長期 SMA200 フィルタ", "X7 出口だけ 終値がSMA200を割ったら降りる"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    assert names.trial_name({**key, "鍵": "C3 長期 SMA200 フィルタ"}) == "own-trend.c3-sma200.ridge.shared~p1995-08-31@50"
    # 既存の検知器 H3 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(500)
    tr, te = _split(p)
    a, _ = _run(tr, te, _feats(p), H3)
    b, _ = fwd.forward_gate(20, tr, te, _feats(p), _ctx())
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_three():
    exp = config.resolve_experiment("dev_reentry_below_sma")
    assert exp["detectors"] == [re1.NAME] and exp["model"] == "Ridge" and exp["features_from"] == "trend_scales_1995"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 3             # レジストリの n_trials_planned
    assert {re1.RULE_NAME, *re1.BASELINES.values()} <= set(exp["baselines"])


def test_contract_and_learns_reentry_below_the_line():
    p = _panel()
    tr, te = _split(p)
    res = _run(tr, te, _feats(p))
    assert len(res) == 2                                                              # 出口% は返さない
    buy, doc = res
    assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
    below = (te["own_trend200_dist"] < 0).to_numpy()
    assert (buy[~below] == 100.0).all()                                               # 線の上は常に持つ
    assert doc["規則だけ"] is False and doc["columns"] == ["own_ret_1", "own_x0", "own_x1", "own_trend200_dist"]
    y = te["y_fwd_20"].to_numpy()
    ok = below & np.isfinite(y)
    assert np.corrcoef(buy[ok], y[ok])[0, 1] > 0.3
    # 土台は、学習に使った線の下の行だけの上がる割合
    use = (tr["own_trend200_dist"] < 0).to_numpy() & ~re1.last_rows(tr) & tr["y_fwd_20"].notna().to_numpy()
    assert doc["訓練の線の下の行"] == int(use.sum())
    assert doc["土台"] == round(float((tr["y_fwd_20"].to_numpy()[use] > 0).mean()), 4)
    json.dumps(doc, ensure_ascii=False)                                               # 記録に書ける
    assert np.array_equal(buy, _run(tr, te, _feats(p))[0])                            # 同じ入力なら同じ


def test_above_rows_and_training_tail_are_not_used():
    p = _panel(600)
    tr, te = _split(p)
    base, _ = _run(tr, te, _feats(p))
    tail = re1.last_rows(tr)
    assert tail.sum() == 20 * tr["symbol"].nunique()
    assert tr.loc[tail, "ts"].min() > tr.loc[~tail, "ts"].max()                       # 全銘柄が同じ日付を持つパネル
    skip = (tr["own_trend200_dist"] >= 0).to_numpy() | tail
    tr2 = tr.copy()
    tr2.loc[skip, ["own_x0", "own_x1", "y_fwd_20"]] = 9.0
    assert np.array_equal(base, _run(tr2, te, _feats(p))[0])


def test_too_few_rows_falls_back_to_rule(monkeypatch):
    p = _panel(500)
    tr, te = _split(p)
    monkeypatch.setattr(re1, "MIN_ROWS", 10 ** 9)
    buy, doc = _run(tr, te, _feats(p))
    rule = registry.resolve("model", re1.RULE_NAME)(tr, te, _feats(p), _ctx())
    assert doc["規則だけ"] is True and doc["columns"] == []
    assert np.array_equal(buy, np.where(rule > 0, 100.0, 0.0))
    assert np.array_equal(rule < 0, (te["own_trend200_dist"] < 0).to_numpy())


def test_no_evaluation_labels_and_no_lookahead():
    p = _panel(600)
    tr, te = _split(p)
    feats = _feats(p)
    a, _ = _run(tr, te, feats)
    assert np.array_equal(a, _run(tr, te.drop(columns=["y", "y_fwd_20"]), feats)[0])  # 評価のラベルは併記だけ
    days = np.sort(te["ts"].unique())
    late = (te["ts"] >= days[len(days) // 2]).to_numpy()
    te2 = te.copy()
    te2.loc[late, ["own_x0", "own_x1"]] = 9.0
    assert np.allclose(a[~late], _run(tr, te2, feats)[0][~late], atol=1e-9)           # 後ろ半分を壊しても前半分は同じ


def test_missing_columns_stop():
    p = _panel(500)
    tr, te = _split(p)
    with pytest.raises(SystemExit):
        _run(tr.drop(columns=["y_fwd_20"]), te, _feats(p))
    feats = [c for c in _feats(p) if c != "own_trend200_dist"]
    with pytest.raises(SystemExit):
        _run(tr.drop(columns=["own_trend200_dist"]), te.drop(columns=["own_trend200_dist"]), feats)


def test_random_baseline_keeps_the_number_of_held_days():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    held = _run(tr, te, feats)[0] > 50.0
    below = (te["own_trend200_dist"] < 0).to_numpy()
    assert 0 < held[below].sum() < below.sum()
    outs = []
    for s in re1.SEEDS:
        fn = registry.resolve("model", re1.BASELINES[s])
        v = np.asarray(fn(tr, te, feats, _ctx()), dtype=float)
        assert len(v) == len(te) and set(np.unique(v)) <= {-1.0, 1.0} and (v[~below] == 1.0).all()
        for sym in te["symbol"].unique():
            m = below & (te["symbol"] == sym).to_numpy()
            assert (v[m] > 0).sum() == held[m].sum()
        assert np.array_equal(v, fn(tr, te, feats, _ctx()))
        outs.append(v > 0)
    assert any(not np.array_equal(o, held) for o in outs) and any(not np.array_equal(o, outs[0]) for o in outs[1:])


def test_leak_column_passes_through_and_jumps_below_the_line():
    p = _panel(600)
    p["LEAK_fwd_20"] = p["y_fwd_20"].fillna(0.0)
    tr, te = _split(p)
    buy, doc = _run(tr, te, _feats(p))
    assert "LEAK_fwd_20" in doc["columns"]
    y = te["y_fwd_20"].to_numpy()
    ok = (te["own_trend200_dist"] < 0).to_numpy() & np.isfinite(y)
    assert buy[ok & (y > 0)].mean() > buy[ok & (y < 0)].mean() + 30.0
    assert doc["線の下の行だけのIC（y_fwd_20）"] > 0.5
