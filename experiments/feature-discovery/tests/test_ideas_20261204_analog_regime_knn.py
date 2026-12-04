"""レジストリ `20261204-analog-regime-knn`: 断面の要約（18 成分）が似た過去の日の先 20 日の上がる割合 AK1（近傍法・間引き・較正）。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・KN1 の出力）／ 訓練分割だけで決める（候補の日・割合・較正）／
   出力の契約（行数・0〜100）／ 状態はその日の行だけ ／ 間引き（互いに 20 営業日以内は近いほう 1 つ）／ 識別項目の表記 ／ leak が状態に入る。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.ideas import i20261127_cs_state_analog_knn as kn
from ail.ideas import i20261204_analog_regime_knn as ak


def _panel(n_days=420, n_sym=8, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    common = rng.normal(0, 0.01, n_days)
    rows = []
    for j in range(n_sym):
        r = pd.Series(common + rng.normal(0.0003, 0.008 * (1 + j % 3), n_days))
        v = pd.Series(np.exp(rng.normal(0, 0.3, n_days)))
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "y": np.r_[r.to_numpy()[1:], np.nan]})
        df["own_ret_1"] = r.to_numpy()
        for w in (5, 20, 60):
            df[f"own_ret_{w}"] = r.rolling(w).sum().to_numpy()
            df[f"own_vol_{w}"] = r.rolling(w).std().to_numpy()
            df[f"own_vratio_{w}"] = (v / v.rolling(w).mean()).to_numpy()
        rows.append(df)
    # 頭の 59 日（60 日の窓がそろわない）と最後の 1 日（y が無い）が落ちる ＝ n_days − 60 日
    return pd.concat(rows, ignore_index=True).dropna().sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, cut_frac=0.75):
    days = np.sort(p["ts"].unique())
    cut = days[int(len(days) * cut_frac)]
    return p[p["ts"] < cut].reset_index(drop=True), p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def test_registered_spelled_and_existing_untouched():
    assert ak.NAME in registry.available("detector")
    assert [n for n in registry.available("detector") if n.startswith("AK1 ")] == [ak.NAME]
    assert ak.NAME not in registry.available("model")
    for n in (kn.NAME, "H1 先10日ゲート（全列・学習）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")                          # 既存の登録名はそのまま
    for n in ("Ridge", "常に上（ドリフト）", "直前リターンの符号", kn.BASELINE):
        assert n in registry.available("model")
    key = dict(鍵=kn.NAME, モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own",
               層="adjusted", 期間="2018-01-31", 銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    assert names.trial_name(key).split(".")[1] == "analog-knn-fwd20"       # 既存の表記は変わらない
    key.update(鍵=ak.NAME)
    assert names.trial_name(key).split(".")[1:4] == ["a1-analog-knn", "ridge", "shared@50"]
    t = names.table()
    assert t["method"][ak.NAME] == "a1-analog-knn"
    assert list(t["method"].values()).count("a1-analog-knn") == 1
    assert t["method"][kn.NAME] == "analog-knn-fwd20" and t["method"][kn.BASELINE] == "rand-days-fwd20"


def test_existing_detector_output_unchanged():
    p = _panel()
    tr, te = _split(p)
    a, _da = registry.resolve("detector", kn.NAME)(tr, te, _feats(p), {"seed": 0})
    b, _db = kn.analog(tr, te, _feats(p), {"seed": 0})
    assert np.array_equal(np.asarray(a, dtype=float), np.asarray(b, dtype=float))   # KN1 は AK1 を足しても同じ


def test_output_contract_and_training_only():
    p = _panel()
    tr, te = _split(p)
    res = registry.resolve("detector", ak.NAME)(tr, te, _feats(p), {"seed": 0})
    assert len(res) == 2                                                     # (買い%, 記録)。出口% なし
    buy, doc = res
    buy = np.asarray(buy, dtype=float)
    assert len(buy) == len(te) and np.isfinite(buy).all() and ((buy >= 0) & (buy <= 100)).all()
    n_tr = tr["ts"].nunique()
    assert doc["訓練の日数"] == n_tr and doc["評価の日数"] == te["ts"].nunique()
    assert doc["K"] == int(np.floor(np.sqrt(n_tr))) and doc["使ったK"] == doc["K"]
    assert doc["候補の日数"] == n_tr - (ak.FWD - 1)                          # 先 20 日が訓練分割の中で確定している日
    assert 1 <= doc["取れた日数（評価の日の平均）"] <= doc["K"]
    assert doc["columns"] == list(ak.STATE_COLS) and doc["成分"] == list(ak.COMPONENTS)
    assert len(ak.COMPONENTS) == 18
    assert doc["較正の日数"] == int(doc["候補の日数"] * ak.TAIL_FRAC) and doc["較正の前の候補の日数"] > 0
    assert doc["較正"]["source"] in ("holdout", "constant")
    te2 = te.assign(y=-te["y"])                                              # 評価の y を変えても買い% は同じ
    buy2 = np.asarray(registry.resolve("detector", ak.NAME)(tr, te2, _feats(p), {"seed": 0})[0], dtype=float)
    assert np.array_equal(buy, buy2)
    te3 = te.assign(own_ret_20=te["own_ret_20"] * 2.0 + 0.01)                # 評価の日の状態を変えても較正と候補は同じ
    _b3, doc3 = ak.analog(tr, te3, _feats(p), {"seed": 0})
    assert doc3["較正"] == doc["較正"] and doc3["候補の日数"] == doc["候補の日数"]


def test_short_training_falls_back_to_50():
    p = _panel(n_days=80)                                                    # 20 日だけ残る ＝ 訓練 15 日 ＝ 先 20 日がそろう日が無い
    tr, te = _split(p)
    buy, doc = ak.analog(tr, te, _feats(p), {"seed": 0})
    assert doc["候補の日数"] == 0 and doc["使ったK"] == 0 and doc["較正"]["source"] == "なし"
    assert len(buy) == len(te) and (np.asarray(buy) == 50.0).all()


def test_thinned_nearest_skips_days_within_gap():
    Zc = np.array([[0.0], [0.1], [0.2], [5.0]])
    idx = ak.thinned_nearest(Zc, np.array([[0.04]]), np.array([0, 1, 30, 31]), 3)
    assert idx.tolist() == [[0, 2, -1]]                                      # 位置 1 は 0 の、位置 31 は 30 の 20 営業日以内
    idx = ak.thinned_nearest(np.array([[0.0], [1.0], [2.0]]), np.array([[0.0]]), np.array([0, 20, 21]), 3)
    assert idx.tolist() == [[0, 2, -1]]                                      # ちょうど 20 は飛ばす・21 は取る
    rng = np.random.default_rng(1)
    Zc, Zq, pos = rng.normal(size=(100, 3)), rng.normal(size=(5, 3)), np.arange(100)
    idx = ak.thinned_nearest(Zc, Zq, pos, 10)
    assert idx.shape == (5, 10)
    for q in range(len(Zq)):
        got = idx[q][idx[q] >= 0]
        assert 3 <= len(got) <= 5                                            # 100 日で 20 日より離して取れるのは 3〜5 日
        assert (np.diff(np.sort(pos[got])) > ak.GAP).all()
        assert got[0] == int(np.argmin(((Zc - Zq[q]) ** 2).sum(axis=1)))     # 最初は一番近い日


def test_fractions_fallbacks():
    Uv = np.array([[1.0, np.nan], [0.0, np.nan], [1.0, 1.0]])
    frac, day_all = ak.fractions(Uv, np.array([[0, 1, -1], [2, -1, -1], [-1, -1, -1]]))
    assert frac.tolist() == [[0.5, 0.5], [1.0, 1.0], [0.5, 0.5]]             # 値の無い銘柄は全銘柄の割合・何も無ければ 0.5
    assert day_all.tolist() == [0.5, 1.0, 0.5]


def test_state_uses_same_day_rows_only():
    p = _panel()
    keys = ak._keys(p)
    days = np.unique(keys)
    st = ak.day_state(p)
    assert list(st.columns) == list(ak.COMPONENTS)
    assert np.array_equal(st.index.to_numpy(), days) and st.notna().all().all()
    d0 = days[100]
    day = p[keys == d0]
    assert np.isclose(st.loc[d0, "own_ret_20の中央値"], np.median(day["own_ret_20"].to_numpy()))
    q25, q75 = np.quantile(day["own_vol_60"].to_numpy(), [0.25, 0.75])
    assert np.isclose(st.loc[d0, "own_vol_60の四分位の幅"], q75 - q25)
    assert (st[[c for c in st.columns if c.endswith("の四分位の幅")]] >= 0).all().all()
    st_cut = ak.day_state(p[keys <= days[200]])                              # 先の日を消しても過去の状態は同じ
    pd.testing.assert_frame_equal(st.loc[st_cut.index], st_cut)


def test_leak_enters_state():
    p = _panel()
    tr, te = _split(p)
    _b, doc = registry.resolve("detector", ak.NAME)(tr, te, _feats(p), {"seed": 0})
    lk = p.assign(LEAK_y_fwd_1=p["y"])
    tr_l, te_l = _split(lk)
    b_l, doc_l = registry.resolve("detector", ak.NAME)(tr_l, te_l, _feats(lk), {"seed": 0})
    assert "LEAK_y_fwd_1" in doc_l["成分"] and "LEAK_y_fwd_1" not in doc["成分"]
    assert "LEAK_y_fwd_1" in doc_l["columns"]
    b_l = np.asarray(b_l, dtype=float)
    assert len(b_l) == len(te_l) and np.isfinite(b_l).all() and ((b_l >= 0) & (b_l <= 100)).all()
