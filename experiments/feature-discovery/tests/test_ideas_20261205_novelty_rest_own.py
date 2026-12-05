"""レジストリ `20261205-novelty-rest-own`（2026-12-05 のステージ 2）: 訓練の分布から遠い日だけ休む NV1 2 本 ＋ 乱数で休む基準線 10 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・TR1 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   距離の式（縮小した共分散）／ 出力の契約（行数・0 か 100・休む割合がおよそ q・2 割は 1 割を含む）／ ラベルと学習器を読まない ／
   先の日を見ない ／ 基準線は休む日の数と連続日数の分布が同じ ／ leak 対照では休む日が「翌日のリターンが負の日」に替わる。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.ideas import i20261113_score_trailing_rank as trk
from ail.ideas import i20261205_novelty_rest_own as nv

SPELL = {0.1: "novel-rest10", 0.2: "novel-rest20"}


def _panel(n_days=700, n_sym=6, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        r = rng.normal(0.0003, 0.01, n_days)
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50 * np.exp(np.cumsum(r)), "y": np.r_[r[1:], np.nan]})
        df["own_ret_1"] = r
        df["own_x0"] = rng.normal(size=n_days)
        df["own_x1"] = 0.5 * df["own_x0"] + rng.normal(size=n_days)
        df["ex_other"] = rng.normal(size=n_days)
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, cut_frac=0.8):
    days = np.sort(p["ts"].unique())
    cut = days[int(len(days) * cut_frac)]
    return p[p["ts"] < cut].reset_index(drop=True), p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "ex_", "LEAK_"))]


def _no_model(*a, **k):
    raise AssertionError("NV1 は学習器を呼ばない")


def _ctx():
    return {"model": _no_model, "seed": 0}


def _det(q):
    return registry.resolve("detector", nv.NAMES[q])


def _runs(rest):
    """(休む連なりの長さの並び, 持つ連なりの長さの並び)。どちらも昇順。"""
    rest = np.asarray(rest, dtype=bool)
    out = {True: [], False: []}
    start = 0
    for i in range(1, len(rest) + 1):
        if i == len(rest) or rest[i] != rest[start]:
            out[bool(rest[start])].append(i - start)
            start = i
    return sorted(out[True]), sorted(out[False])


def test_new_names_registered_spelled_and_existing_untouched():
    assert set(nv.NAMES) == set(SPELL) and nv.N == 252 and nv.QS == (0.1, 0.2) and nv.SHRINKAGE == 0.1 and nv.SEEDS == (0, 1, 2, 3, 4)
    assert nv.NAMES[0.1] == "NV1 訓練の分布から遠い行で休む（own・マハラノビス距離・上の1割）"       # レジストリの structure の登録名
    assert nv.NAMES[0.2] == "NV1 訓練の分布から遠い行で休む（own・マハラノビス距離・上の2割）"
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for q, name in nv.NAMES.items():
        assert name in registry.available("detector")
        key.update(鍵=name)
        assert names.trial_name(key) == f"own.{SPELL[q]}.ridge.shared@50"      # レジストリの key_shape
    assert len(nv.BASELINES) == 10 and len(set(nv.BASELINES.values())) == 10
    for name in nv.BASELINES.values():
        assert name in registry.available("model")
        assert "|" not in name and "〔" not in name and "〕" not in name
    # 既存の登録名と表記は前のまま
    for n in (trk.NAME, "H1 先10日ゲート（全列・学習）", "H3 先20日ゲート（全列・学習）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    key.update(鍵=trk.NAME)
    assert names.trial_name(key) == "own.ts-rank252.ridge.shared@50"
    key.update(鍵="H3 先20日ゲート（全列・学習）")
    assert names.trial_name(key) == "own.h3-gate20.ridge.shared@50"
    key.update(鍵="全部使う（基準）")
    assert names.trial_name(key) == "own.all.ridge.shared@50"
    # 既存の検知器 TR1 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel()
    tr, te = _split(p)
    ctx = {"model": registry.resolve("model", "Ridge"), "seed": 0}
    a, _ = registry.resolve("detector", trk.NAME)(tr, te, _feats(p), ctx)
    b, _ = trk.tr1(tr, te, _feats(p), ctx)
    assert np.array_equal(a, b)


def test_distance_is_shrunk_mahalanobis_fit_on_training_only():
    rng = np.random.default_rng(3)
    Z = rng.normal(size=(500, 4))
    Z[:, 1] = Z[:, 0] * 0.9 + 0.1 * Z[:, 1]
    loc, prec = nv.shrunk_precision(Z)
    S = np.cov(Z, rowvar=False, bias=True)
    sig = 0.9 * S + 0.1 * (np.trace(S) / 4) * np.eye(4)
    assert np.allclose(loc, Z.mean(axis=0)) and np.allclose(prec, np.linalg.inv(sig))
    d = nv.mahalanobis_sq(Z, loc, prec)
    assert d.shape == (500,) and (d >= 0).all()
    assert np.isclose(nv.mahalanobis_sq(loc[None, :], loc, prec)[0], 0.0)
    far = loc + 10.0 * Z.std(axis=0)
    assert nv.mahalanobis_sq(far[None, :], loc, prec)[0] > d.max()
    # 1 列・定数の列でも落ちない
    l1, p1 = nv.shrunk_precision(np.ones((10, 1)))
    assert np.isfinite(nv.mahalanobis_sq(np.ones((3, 1)), l1, p1)).all()
    # fit は訓練分割だけ: 評価の行を変えても訓練の距離は 1 ビットも変わらない・ex_ の列は見ない
    p = _panel()
    tr, te = _split(p)
    cols = nv.own_columns(_feats(p))
    assert cols == ["own_ret_1", "own_x0", "own_x1"]
    a_tr, a_te, _ = nv.distances(tr, te, cols)
    te2 = te.copy()
    te2["own_x0"] = te2["own_x0"] + 5.0
    b_tr, b_te, _ = nv.distances(tr, te2, cols)
    assert np.array_equal(a_tr, b_tr) and (b_te != a_te).any()


def test_contract_zero_or_hundred_rest_share_and_label_free():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    out = {}
    for q in nv.QS:
        buy, doc = _det(q)(tr, te, feats, _ctx())                     # ⚠ 学習器を呼べば落ちる ctx
        assert len(buy) == len(te) and set(np.unique(buy)) <= {0.0, 100.0}
        assert doc["columns"] == ["own_ret_1", "own_x0", "own_x1"] and doc["N"] == 252 and doc["尻の行"] == 252 * 6
        assert doc["q"] == q and doc["縮小"] == 0.1 and "配線の確かめ" not in doc
        assert doc["休む行の割合"] == round(float((buy == 0).mean()), 4) and doc["切り替えの回数"] >= 0
        assert abs(float((buy == 0).mean()) - q) < 0.06               # 休む日の割合はおよそ q（先に固定）
        out[q] = buy
    assert (out[0.2] <= out[0.1]).all()                               # 2 割で休む日は 1 割で休む日を含む
    # ラベルを 1 度も読まない: 訓練の y を壊しても・評価の y を列ごと消しても同じ
    tr2 = tr.copy()
    tr2["y"] = -tr2["y"] + 1.0
    for q in nv.QS:
        b1, _ = _det(q)(tr2, te, feats, _ctx())
        b2, _ = _det(q)(tr, te.drop(columns=["y"]), feats, _ctx())
        assert np.array_equal(b1, out[q]) and np.array_equal(b2, out[q])
    # 訓練の分布から外れた行（列を大きくずらした 1 日）は遠い日になる
    days = np.sort(te["ts"].unique())
    odd = (te["ts"] == days[10]).to_numpy()
    te3 = te.copy()
    te3.loc[odd, "own_x0"] = 25.0
    b3, _ = _det(0.1)(tr, te3, feats, _ctx())
    assert (b3[odd] == 0).all()


def test_no_lookahead_within_evaluation():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    days = np.sort(te["ts"].unique())
    late = (te["ts"] >= days[len(days) // 2]).to_numpy()
    te2 = te.copy()
    te2.loc[late, "own_x0"] = 99.0
    for q in nv.QS:
        a, _ = _det(q)(tr, te, feats, _ctx())
        b, _ = _det(q)(tr, te2, feats, _ctx())
        assert np.array_equal(a[~late], b[~late])        # 後ろ半分の列を壊しても、前半分の買い% は 1 ビットも変わらない
        assert not np.array_equal(a[late], b[late])


def test_shuffle_runs_keeps_run_lengths():
    rest = np.array([0, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0, 1, 1, 0], dtype=bool)
    seen = set()
    for s in range(20):
        got = nv.shuffle_runs(rest, np.random.default_rng(s))
        assert len(got) == len(rest) and got.sum() == rest.sum() and _runs(got) == _runs(rest)
        seen.add(tuple(got.tolist()))
    assert len(seen) > 1                                              # 並びは変わる
    assert nv.shuffle_runs(np.zeros(0, dtype=bool), np.random.default_rng(0)).shape == (0,)
    for const in (np.zeros(5, dtype=bool), np.ones(5, dtype=bool)):
        assert np.array_equal(nv.shuffle_runs(const, np.random.default_rng(0)), const)
    # 連なりの本数が同じ（休む・持つが 2 本ずつ）ときも長さは保つ
    even = np.array([1, 0, 0, 1, 1, 0], dtype=bool)
    for s in range(10):
        assert _runs(nv.shuffle_runs(even, np.random.default_rng(s))) == _runs(even)


def test_baseline_has_same_rest_count_and_run_lengths_per_symbol():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    sym = te["symbol"].to_numpy()
    order = np.argsort(pd.to_datetime(te["ts"]).to_numpy(), kind="stable")
    for q in nv.QS:
        buy, _ = _det(q)(tr, te, feats, _ctx())
        rest = buy == 0
        outs = []
        for s in nv.SEEDS:
            fn = registry.resolve("model", nv.BASELINES[(q, s)])
            pr = np.asarray(fn(tr, te, feats, _ctx()), dtype=float)
            assert len(pr) == len(te) and set(np.unique(pr)) <= {-1.0, 1.0}
            assert np.array_equal(pr, np.asarray(fn(tr, te, feats, _ctx()), dtype=float))      # 同じ入力なら同じ並び
            r = pr <= 0
            for name in np.unique(sym):
                idx = order[sym[order] == name]
                assert _runs(r[idx]) == _runs(rest[idx])              # 休む日の数も連続日数の分布も NV1 と同じ（銘柄ごと）
            outs.append(r)
        assert any(not np.array_equal(r, rest) for r in outs)         # NV1 と同じ日ではない
        assert any(not np.array_equal(outs[0], r) for r in outs[1:])  # シードで並びが変わる


def test_leak_run_swaps_rest_days_to_negative_next_day_return():
    p = _panel()
    p["LEAK_future_ret"] = p["y"]
    tr, te = _split(p)
    feats = _feats(p)
    y = te["y"].to_numpy()
    for q in nv.QS:
        buy, doc = _det(q)(tr, te, feats, _ctx())
        assert "LEAK_future_ret" in doc["配線の確かめ"] and "LEAK_future_ret" not in doc["columns"]
        assert np.array_equal(buy == 0, y < 0)                        # 休む日 ＝ 翌日のリターンが負の日（上乗せが跳ねる形）
        assert y[buy == 0].mean() < y[buy == 100].mean() - 0.002
        assert 0.0 <= doc["遠い行の割合"] <= 1.0                       # 距離の側の割合は記録に残る
