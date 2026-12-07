"""レジストリ `20261207-corr-regime-cluster`（2026-12-07 のステージ 2）: 相関の形の局面ごとに持つクラスタを決める CG1 ＋ 局面なしの対の相手 ＋ 基準線 5 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の CR1 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   出力の契約（行数・0〜100・局面ごとに上位半分が 50 を超える）／ 評価のラベルと先の日を見ない・局面は訓練のラベルも見ない ／
   局面ごとに良いクラスタが替わるデータでは局面ありが局面なしを上回る ／ 基準線は局面ごとの日数を保つ ／ leak 対照は局面の要約にだけ入る。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.ideas import i20261129_corr_regime_cluster as cr
from ail.ideas import i20261207_corr_regime_cluster as cg


def _panel(n_days=900, spell=150, seed=0):
    """12 銘柄 ＝ 4 銘柄 × 3 組。150 日ごとに相関の高い ／ 低い局面が替わり、良い組も一緒に替わる。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    high = (np.arange(n_days) // spell) % 2 == 0
    mkt = rng.normal(size=n_days) * np.where(high, 0.02, 0.002)
    drift = {0: np.where(high, 0.004, -0.004), 1: np.where(high, -0.004, 0.004), 2: np.zeros(n_days)}
    rows = []
    for g in range(3):
        fac = rng.normal(0, 0.006, n_days)
        for j in range(4):
            r = mkt + fac + drift[g] + rng.normal(0, 0.006, n_days)
            rows.append(pd.DataFrame({"symbol": f"G{g}S{j}", "ts": ts, "y": np.r_[r[1:], np.nan], "own_ret_1": r,
                                      "own_x0": rng.normal(size=n_days)}))
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut], p[p["ts"] >= cut].reset_index(drop=True)       # ⚠ 訓練の添字は付け直さない（本物の分割と同じ）


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _no_model(*a, **k):
    raise AssertionError("CG1 は学習器を呼ばない")


def _ctx():
    return {"model": _no_model, "seed": 0}


def _run(name, tr, te, feats):
    return registry.resolve("detector", name)(tr, te, feats, _ctx())


def _excess(te, buy):
    """持つ行の y の平均 − その日の全銘柄の平均（日ごとに出して平均。市場の動きを除く）。"""
    d = pd.DataFrame({"t": te["ts"].to_numpy(), "y": te["y"].to_numpy(), "b": np.asarray(buy) > 50})
    return float((d[d["b"]].groupby("t")["y"].mean() - d.groupby("t")["y"].mean()).mean())


def test_new_names_registered_spelled_and_existing_untouched():
    assert cg.WINDOW == 60 and cg.KS == (2, 3, 4) and cg.N_CLUSTERS == 8 and cg.SHRINK_DAYS == 252        # 回す前に固定した値
    key = dict(鍵="", モデル=cg.LEARNER, 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for name, spell in ((cg.REGIME, "corr-regime"), (cg.STATIC, "corr-static")):
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own.{spell}.cluster-mean.shared@50"      # レジストリの key_shape
    for s, name in cg.BASELINES.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == f"rand-corr-regime-s{s}"
    with pytest.raises(SystemExit):
        registry.resolve("model", cg.LEARNER)(None, None, None, {})                                # 学習器としては使えない
    # 既存の登録名と表記は前のまま
    for n in (cr.name_of(3), "H3 先20日ゲート（全列・学習）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    key.update(モデル="Ridge")
    assert names.trial_name({**key, "鍵": cr.name_of(3)}) == "own.corr-cluster-k3.ridge.shared@50"
    assert names.trial_name({**key, "鍵": "全部使う（基準）"}) == "own.all.ridge.shared@50"
    # 既存の検知器 CR1 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(400)
    tr, te = _split(p)
    a, _ = _run(cr.name_of(3), tr, te, _feats(p))
    b, _ = cr.cr1(3, tr, te, _feats(p), _ctx())
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_six():
    exp = config.resolve_experiment("dev_corr_regime_pick")
    assert exp["detectors"] == [cg.REGIME, cg.STATIC] and exp["model"] == cg.LEARNER and exp["features_from"] == "own_2018"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 6                          # レジストリの n_trials_planned
    assert set(cg.BASELINES.values()) <= set(exp["baselines"])


def test_contract_upper_half_is_always_held():
    p = _panel()
    tr, te = _split(p)
    for name in (cg.REGIME, cg.STATIC):
        res = _run(name, tr, te, _feats(p))
        assert len(res) == 2                                                  # 出口% は返さない
        buy, doc = res
        assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
        T = np.array(doc["局面ごとの買い%（最後の行は局面なし）"])
        assert T.shape[1] == 8 and ((T > 50).sum(axis=1) <= 4).all() and (T.max(axis=1) > 50).all()
        assert (pd.Series(buy > 50).groupby(te["ts"].to_numpy()).sum() > 0).all()    # 全部を休む日は無い
        assert doc["columns"] == ["own_ret_1"]
        json.dumps(doc, ensure_ascii=False)                                   # 記録に書ける
        assert np.array_equal(buy, _run(name, tr, te, _feats(p))[0])          # 同じ入力なら同じ
    doc = _run(cg.REGIME, tr, te, _feats(p))[1]
    assert doc["局面の数"] in cg.KS and doc["BIC"][str(doc["局面の数"])] == min(doc["BIC"].values())
    assert sum(doc["訓練の日の局面"].values()) == tr["ts"].nunique() - (cg.WINDOW - 1)      # 最初の 59 本は局面なし


def test_pick_pct_formula():
    rng = np.random.default_rng(1)
    C = pd.DataFrame(rng.normal(0, 0.01, (100, 5)) + np.array([0.01, 0.005, 0.0, -0.005, -0.01]))
    got = cg.pick_pct(C, 0.0)
    v = 100 / 352 * C.mean().to_numpy()
    se = C.sub(C.mean(axis=1), axis=0).std().to_numpy() / 10.0
    s = np.sort(v)[::-1]
    assert np.allclose(got, 100 * cg.norm.cdf((v - (s[2] + s[3]) / 2) / se))
    assert (got > 50).sum() == 3                                              # 5 個なら上位 3 個（切り上げ）
    assert np.array_equal(cg.pick_pct(C[[0]], 0.0), [100.0])


def test_regime_switches_clusters_when_the_good_group_changes():
    p = _panel()
    tr, te = _split(p)
    reg, _ = _run(cg.REGIME, tr, te, _feats(p))
    sta, _ = _run(cg.STATIC, tr, te, _feats(p))
    assert (pd.DataFrame({"s": te["symbol"], "b": sta}).groupby("s")["b"].nunique() == 1).all()    # 局面なしは銘柄ごとに定数
    assert (pd.DataFrame({"s": te["symbol"], "b": reg}).groupby("s")["b"].nunique() > 1).any()
    assert _excess(te, reg) > _excess(te, sta)
    cl = cg.clusters(tr)
    assert len(set(cl.values())) == 8
    for c in set(cl.values()):
        assert len({s[:2] for s in cl if cl[s] == c}) == 1                    # 1 つのクラスタに違う組は混ざらない


def test_no_evaluation_labels_no_lookahead_and_label_free_regimes():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    days = np.sort(te["ts"].unique())
    late = (te["ts"] >= days[len(days) // 2]).to_numpy()
    te2 = te.copy()
    te2.loc[late, "own_ret_1"] = np.random.default_rng(9).normal(0, 0.05, int(late.sum()))
    for name in (cg.REGIME, cg.STATIC):
        a, _ = _run(name, tr, te, feats)
        assert np.array_equal(a, _run(name, tr, te.drop(columns=["y"]), feats)[0])      # 評価の y を読まない
        assert np.array_equal(a[~late], _run(name, tr, te2, feats)[0][~late])           # 後ろ半分を壊しても前半分は同じ
    l1, e1, _ = cg.regimes(tr, te, feats, 0)
    l2, e2, _ = cg.regimes(tr.assign(y=-tr["y"]), te, feats, 0)
    assert l1.equals(l2) and e1.equals(e2)                                    # 局面は訓練の y も読まない


def test_unknown_symbol_and_short_training_fall_back():
    p = _panel(400)
    tr, te = _split(p)
    known = tr[tr["symbol"] != "G0S0"]
    buy, _ = _run(cg.REGIME, known, te, _feats(p))
    assert (buy[(te["symbol"] == "G0S0").to_numpy()] == 50.0).all()           # 訓練に居なかった銘柄は買わない
    short = tr[tr["ts"] >= np.sort(tr["ts"].unique())[-80]]                   # 要約の作れる日が 21 日しか無い
    a, doc = _run(cg.REGIME, short, te, _feats(p))
    b, _ = _run(cg.STATIC, short, te, _feats(p))
    assert doc["局面の数"] == 0 and np.array_equal(a, b)                      # 局面なしの値に落ちる


def test_shuffled_baseline_keeps_regime_day_counts():
    lab = np.repeat(np.arange(4), 160)[:630]
    outs = [cg.shuffle_blocks(lab, np.random.default_rng(s)) for s in range(5)]
    for o in outs:
        assert len(o) == len(lab) and np.array_equal(np.bincount(o), np.bincount(lab))
    assert any(not np.array_equal(outs[0], o) for o in outs[1:])
    p = _panel()
    tr, te = _split(p)
    for s in (0, 1):
        fn = registry.resolve("model", cg.BASELINES[s])
        a = np.asarray(fn(tr, te, _feats(p), _ctx()), dtype=float)
        assert len(a) == len(te) and np.isfinite(a).all() and np.array_equal(a, fn(tr, te, _feats(p), _ctx()))
        assert (pd.Series(a > 0).groupby(te["ts"].to_numpy()).sum() > 0).all()


def test_leak_column_enters_only_the_regime_summary():
    p = _panel()
    q = p.assign(LEAK_future_ret=p["y"])
    tr, te = _split(q)
    ind = cg.day_indicators(q, ["LEAK_future_ret"])
    assert list(ind.columns) == [*cg.INDICATORS, "LEAK_future_ret"]
    assert np.allclose(ind["LEAK_future_ret"].to_numpy(), q.groupby("ts")["y"].mean().to_numpy())
    a, doc = _run(cg.REGIME, tr, te, _feats(q))
    b, _ = _run(cg.REGIME, tr, te, _feats(p))
    assert "LEAK_future_ret" in doc["columns"] and "LEAK_future_ret" in doc["要約"] and not np.array_equal(a, b)
    c, sdoc = _run(cg.STATIC, tr, te, _feats(q))
    d, _ = _run(cg.STATIC, tr, te, _feats(p))
    assert np.array_equal(c, d) and sdoc["columns"] == ["own_ret_1"]          # 局面なしは leak でも同じ値（差 0）
