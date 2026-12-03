"""レジストリ `20261202-path-cluster-regime`: 60 日の形の k-means のクラスタごとの先 20 日平均の順位 PF1（k ＝ 4 ／ 8 ／ 16）。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の検知器の出力）／ 訓練分割だけで決める（k-means・先 20 日の和・順位）／
   出力の契約（行数・0〜100）／ 識別項目の表記 ／ leak が k-means の入力に入る。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.features import seq
from ail.ideas import i20261107_path_cluster as pc
from ail.ideas import i20261124_seq_cluster_analog as a1
from ail.ideas import i20261202_path_cluster_regime as pf


def _panel(n_days=420, n_sym=8, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    common = rng.normal(0, 0.01, n_days)
    rows = []
    for j in range(n_sym):
        r = common + rng.normal(0.0003, 0.008 * (1 + j % 3), n_days)
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50 * np.exp(np.cumsum(r)), "y": np.r_[r[1:], np.nan]})
        df["own_ret_1"] = r
        df["own_x0"] = rng.normal(size=n_days)
        for k in range(seq.WINDOW):
            df[seq.column(k)] = pd.Series(r).shift(k).fillna(0.0).to_numpy()
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, cut_frac=0.75):
    days = np.sort(p["ts"].unique())
    cut = days[int(len(days) * cut_frac)]
    return p[p["ts"] < cut].reset_index(drop=True), p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def test_registered_spelled_and_existing_untouched():
    for k in pf.KS:
        assert pf.name_of(k) in registry.available("detector")
    assert pf.KS == (4, 8, 16)                                               # ⚠ 事前固定（レジストリ）
    for n in (pc.NAME, a1.NAME, "H1 先10日ゲート（全列・学習）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")                          # 既存の登録名はそのまま
    for n in (pc.BASELINE, "Ridge", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    key = dict(鍵=pc.NAME, モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own seq",
               層="adjusted", 期間="2018-01-31", 銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    assert names.trial_name(key).split(".")[1] == "path-kmeans8"           # 既存の表記は変わらない
    key.update(鍵=a1.NAME)
    assert names.trial_name(key).split(".")[1] == "kmeans8-analog"
    for k in pf.KS:
        key.update(鍵=pf.name_of(k))
        assert names.trial_name(key).split(".")[1:4] == [f"path-kmeans{k}-fwd20", "ridge", "shared@50"]


def test_existing_detectors_output_unchanged():
    """無い config は 1 ビットも変わらない: 既存の検知器は登録名から引いても、モジュールの関数を直に呼んでも同じ出力。"""
    p = _panel()
    tr, te = _split(p)
    f = _feats(p)
    b_reg, _d = registry.resolve("detector", pc.NAME)(tr, te, f, {"seed": 0})
    b_dir, _d = pc.p1(tr, te, f, {"seed": 0})
    assert np.array_equal(np.asarray(b_reg, dtype=float), np.asarray(b_dir, dtype=float))
    a_reg, _d = registry.resolve("detector", a1.NAME)(tr, te, f, {"seed": 0})
    a_dir, _d = a1.a1(tr, te, f, {"seed": 0})
    assert np.array_equal(np.asarray(a_reg, dtype=float), np.asarray(a_dir, dtype=float))
    cols = seq.window_columns(f)
    assert np.array_equal(pf.paths(tr, cols), pc.paths(tr, cols))           # 形は P1 と同じ式


def test_output_contract_and_training_only():
    p = _panel()
    tr, te = _split(p)
    for k in pf.KS:
        buy, doc = registry.resolve("detector", pf.name_of(k))(tr, te, _feats(p), {"seed": 0})
        buy = np.asarray(buy, dtype=float)
        assert len(buy) == len(te) and np.isfinite(buy).all() and ((buy >= 0) & (buy <= 100)).all()
        pct = np.array([doc["クラスタごとの買い%"][str(c)] for c in range(k)])
        assert len(pct) == k and doc["K"] == k
        assert (np.abs(buy[:, None] - pct[None, :]).min(1) < 1e-3).all()   # 買い% ＝ クラスタの順位そのもの
        assert sum(doc["訓練の行のクラスタ"].values()) == len(tr)
        assert sum(doc["評価の行のクラスタ"].values()) == len(te)
        n_sym = tr["symbol"].nunique()
        assert sum(doc["クラスタごとの数えた行（訓練）"].values()) == len(tr) - (pf.FWD - 1) * n_sym
        te2 = te.assign(y=-te["y"])                                          # 評価の y を変えても買い% は同じ
        buy2 = np.asarray(registry.resolve("detector", pf.name_of(k))(tr, te2, _feats(p), {"seed": 0})[0], dtype=float)
        assert np.array_equal(buy, buy2)
        # 差の向きと順位: 差が大きいクラスタほど買い% が高い
        diff = np.array([doc["クラスタごとの先20日平均との差"][str(c)] for c in range(k)])
        order = np.argsort(diff, kind="mergesort")
        assert np.all(np.diff(pct[order]) >= -1e-3)


def test_forward_sum_stays_inside_training():
    ts = pd.date_range("2020-01-01", periods=6, freq="B", tz="UTC")
    a = pd.DataFrame({"symbol": "A", "ts": ts, "y": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]})
    b = pd.DataFrame({"symbol": "B", "ts": ts, "y": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0]})
    tr = pd.concat([a, b], ignore_index=True).sort_values(["ts", "symbol"]).reset_index(drop=True)
    f = pf.forward_sum(tr, h=3)
    fa = f[(tr["symbol"] == "A").to_numpy()]
    fb = f[(tr["symbol"] == "B").to_numpy()]
    assert np.allclose(fa[:4], [6.0, 9.0, 12.0, 15.0]) and np.isnan(fa[4:]).all()   # 終わりの h − 1 本はそろわない
    assert np.allclose(fb[:4], [60.0, 90.0, 120.0, 150.0]) and np.isnan(fb[4:]).all()
    p = _panel()
    tr2, _te = _split(p)
    f20 = pf.forward_sum(tr2)
    assert len(f20) == len(tr2)
    assert int(np.isnan(f20).sum()) == (pf.FWD - 1) * tr2["symbol"].nunique()


def test_diff_and_rank_helpers():
    ctr = np.array([0, 0, 1, 1, 1, 2])
    fwd = np.array([0.01, 0.03, -0.01, -0.02, np.nan, np.nan])
    base, diff, cnt = pf.cluster_diffs(ctr, fwd, 3)
    assert abs(base - 0.0025) < 1e-12 and cnt.tolist() == [2, 2, 0]
    assert abs(diff[0] - 0.0175) < 1e-12 and abs(diff[1] + 0.0175) < 1e-12 and diff[2] == 0.0   # 数える行が 0 のクラスタは 0
    pct = pf.rank_pct(diff, ctr, 3)
    assert pct[0] > pct[2] > pct[1] and (pct >= 0).all() and (pct <= 100).all()
    assert abs(pct[1] - 25.0) < 1e-9 and abs(pct[0] - 100.0 * 10 / 12) < 1e-9


def test_leak_enters_clusters():
    p = _panel()
    tr, te = _split(p)
    k = 4
    _b, doc = registry.resolve("detector", pf.name_of(k))(tr, te, _feats(p), {"seed": 0})
    lk = p.assign(LEAK_y_fwd_1=p["y"])
    tr_l, te_l = _split(lk)
    _b2, doc_l = registry.resolve("detector", pf.name_of(k))(tr_l, te_l, _feats(lk), {"seed": 0})
    assert "LEAK_y_fwd_1" in doc_l["columns"] and "LEAK_y_fwd_1" not in doc["columns"]

    def spread(d):
        v = np.array([x for x in d["クラスタごとの翌日平均y（訓練・記録だけ）"].values() if x is not None], dtype=float)
        return float(v.max() - v.min())

    assert spread(doc_l) > spread(doc)                                      # 先の値を混ぜるとクラスタが翌日の上下を分ける
