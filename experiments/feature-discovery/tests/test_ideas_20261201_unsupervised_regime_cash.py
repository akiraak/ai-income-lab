"""レジストリ `20261201-unsupervised-regime-cash`: 市場の状態 4 本の局面のクラスタごとの翌日の上がる割合 RG2。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記）／ 訓練分割だけで決める（k-means・割合）／
   出力の契約（行数・0〜100・同じ日は全銘柄で同じ値）／ 指標は過去の足だけ ／ 識別項目の表記 ／ leak が指標に入る。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.ideas import i20261125_unsup_regime_cluster as rg
from ail.ideas import i20261129_corr_regime_cluster as cr
from ail.ideas import i20261201_unsupervised_regime_cash as rg2


def _panel(n_days=420, n_sym=8, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    common = rng.normal(0, 0.01, n_days) * (1 + (np.arange(n_days) // 60) % 2)   # 荒い時期と静かな時期
    rows = []
    for j in range(n_sym):
        r = common + rng.normal(0.0003, 0.008 * (1 + j % 3), n_days)
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50 * np.exp(np.cumsum(r)), "y": np.r_[r[1:], np.nan]})
        df["own_ret_1"] = r
        df["own_x0"] = rng.normal(size=n_days)
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, cut_frac=0.75):
    days = np.sort(p["ts"].unique())
    cut = days[int(len(days) * cut_frac)]
    return p[p["ts"] < cut].reset_index(drop=True), p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def test_registered_spelled_and_existing_untouched():
    for k in rg2.KS:
        assert rg2.name_of(k) in registry.available("detector")
    for n in (rg.name_of(3), rg.name_of(6), cr.name_of(3), "H1 先10日ゲート（全列・学習）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")                          # 既存の登録名はそのまま
    key = dict(鍵=rg.name_of(3), モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own",
               層="adjusted", 期間="2018-01-31", 銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    assert names.trial_name(key).split(".")[1] == "kmeans3-fwd20"           # 既存の表記は変わらない
    key.update(鍵=cr.name_of(3))
    assert names.trial_name(key).split(".")[1] == "corr-cluster-k3"
    for k in rg2.KS:
        for th in ("50", "55", "60"):
            key.update(鍵=rg2.name_of(k), 閾値=th)
            assert names.trial_name(key).split(".")[1:4] == [f"regime-kmeans{k}-rate1d", "ridge", f"shared@{th}"]


def test_output_contract_and_training_only():
    p = _panel()
    tr, te = _split(p)
    for k in rg2.KS:
        buy, doc = registry.resolve("detector", rg2.name_of(k))(tr, te, _feats(p), {"seed": 0})
        buy = np.asarray(buy, dtype=float)
        assert len(buy) == len(te) and np.isfinite(buy).all()
        assert (buy >= 0).all() and (buy <= 100).all()
        assert set(np.round(np.unique(buy), 4)) <= set(doc["クラスタごとの買い%"].values())
        per_day = pd.Series(buy).groupby(te["ts"].to_numpy()).nunique()
        assert (per_day == 1).all()                                          # 同じ日は全銘柄で同じ値
        assert sum(doc["訓練の日のクラスタ"].values()) == tr["ts"].nunique()
        assert sum(doc["評価の日のクラスタ"].values()) == te["ts"].nunique()
        assert doc["評価の日のクラスタの滞在日数"]["回数"] >= 1
        te2 = te.assign(y=-te["y"])                                          # 評価の y を変えても買い% は同じ
        buy2 = np.asarray(registry.resolve("detector", rg2.name_of(k))(tr, te2, _feats(p), {"seed": 0})[0])
        assert np.array_equal(buy, buy2)


def test_rates_and_run_lengths():
    pct, cnt = rg2.rates(np.array([0, 0, 0, 0, 1, 1]), np.array([0.01, -0.01, 0.02, 0.0, -0.01, np.nan]), 3)
    assert list(pct) == [50.0, 0.0, 50.0] and list(cnt) == [4, 1, 0]       # 0 は上がっていない・行が無いクラスタは 50
    assert rg2.run_lengths(np.array([1, 1, 0, 0, 0, 2])) == [2, 3, 1]
    assert rg2.run_lengths(np.array([], dtype=int)) == []


def test_indicators_use_past_only():
    p = _panel()
    ind = rg2.day_indicators(p)
    assert list(ind.columns) == list(rg2.INDICATORS)
    cut = np.sort(p["ts"].unique())[300]
    ind_cut = rg2.day_indicators(p[p["ts"] <= cut])                         # 先の足を消しても過去の指標は同じ
    pd.testing.assert_frame_equal(ind.loc[ind_cut.index], ind_cut, check_freq=False)


def test_leak_enters_indicators():
    p = _panel()
    tr, te = _split(p)
    _b, doc = registry.resolve("detector", rg2.name_of(3))(tr, te, _feats(p), {"seed": 0})
    lk = p.assign(LEAK_y_fwd_1=p["y"])
    tr_l, te_l = _split(lk)
    _b2, doc_l = registry.resolve("detector", rg2.name_of(3))(tr_l, te_l, _feats(lk), {"seed": 0})
    assert "LEAK_y_fwd_1" in doc_l["指標"] and "LEAK_y_fwd_1" not in doc["指標"]
    assert "LEAK_y_fwd_1" in doc_l["columns"]
