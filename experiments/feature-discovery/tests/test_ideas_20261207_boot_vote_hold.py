"""レジストリ `20261207-boot-vote-hold`（2026-12-07 のステージ 2）: 訓練の日付をブロックで引き直した 100 本の票を買い% にする検知器 2 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H3 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   出力の契約（行数・0〜100・票は整数）／ 同じ日の全銘柄が一緒に動く ／ 全ブロックを 1 度ずつ引いた組は 1 本のモデルと同じ符号 ／
   評価のラベルは買い% に入らない ／ leak 対照の列はそのまま通って跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from sklearn.preprocessing import StandardScaler

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.detectors import fwd
from ail.ideas import i20261207_boot_vote_hold as bv

SPELL = {1: "boot-vote1", 20: "boot-vote20"}


def _panel(n_days=600, n_sym=4, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        x0 = np.zeros(n_days)
        e = rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        r = rng.normal(0.0003, 0.01, n_days)
        r[1:] += 0.002 * x0[:-1]                       # 続く信号（翌日にも先 20 日にも効く）
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50 * np.exp(np.cumsum(r))})
        lc = np.log(df["close"])
        df["y"] = lc.shift(-1) - lc
        df["y_fwd_20"] = lc.shift(-20) - lc
        df["own_x0"] = x0
        df["own_x1"] = rng.normal(size=n_days)
        df["own_trend_dd_20"] = rng.normal(size=n_days)     # 損切りのための列（見ない）
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7, gap_days=45):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=gap_days)], p[p["ts"] >= cut]      # ⚠ 添字は付け直さない（本物の分割と同じ）


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx(**kw):
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, "fwd_columns": "own", **kw}


def test_new_names_registered_spelled_and_existing_untouched():
    assert bv.BLOCK == 63 and bv.N_BOOT == 100 and bv.TARGETS == {1: "y", 20: "y_fwd_20"}     # 事前固定（レジストリ）
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for w, name in bv.NAMES.items():
        assert name in registry.available("detector")
        key.update(鍵=name)
        assert names.trial_name(key) == f"own.{SPELL[w]}.ridge.shared@50"         # レジストリの key_shape
    # 既存の登録名と表記は前のまま
    for n in ("H1 先10日ゲート（全列・学習）", "H3 先20日ゲート（全列・学習）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    key.update(鍵="H3 先20日ゲート（全列・学習）")
    assert names.trial_name(key) == "own.h3-gate20.ridge.shared@50"
    key.update(鍵="全部使う（基準）")
    assert names.trial_name(key) == "own.all.ridge.shared@50"
    # 既存の検知器 H3 の出力は、このモジュールを読んでも 1 ビットも変わらない
    p = _panel()
    tr, te = _split(p)
    a, _ = registry.resolve("detector", "H3 先20日ゲート（全列・学習）")(tr, te, _feats(p), _ctx())
    b, _ = fwd.forward_gate(20, tr, te, _feats(p), _ctx())
    assert np.array_equal(a, b)


def test_contract_votes_and_doc():
    p = _panel()
    tr, te = _split(p)
    for w, name in bv.NAMES.items():
        res = registry.resolve("detector", name)(tr, te, _feats(p), _ctx())
        assert len(res) == 2                                                     # 出口% は返さない
        buy, doc = res
        assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
        assert np.allclose(buy, np.round(buy))                                   # 100 本の票
        assert buy.max() > 90 and buy.min() < 10                                 # 強い信号なら票は両側にそろう
        assert doc["columns"] == ["own_x0", "own_x1"]                            # own_trend* は見ない
        assert doc["target"] == bv.TARGETS[w] and doc["組の数"] == 100
        assert 0.8 < doc["1本の符号との一致率"] <= 1.0
        json.dumps(doc, ensure_ascii=False)                                      # 記録に書ける
        again, _ = registry.resolve("detector", name)(tr, te, _feats(p), _ctx())
        assert np.array_equal(buy, again)                                        # シードが同じなら同じ


def test_blocks_keep_all_symbols_of_a_day_together():
    p = _panel()
    tr, _ = _split(p)
    rows = bv.block_rows(tr["ts"])
    ts = tr["ts"].to_numpy()
    assert sorted(np.concatenate(rows).tolist()) == list(range(len(tr)))          # 全部の行がちょうど 1 つのブロックに入る
    for i, idx in enumerate(rows):
        days = pd.unique(ts[idx])
        assert len(days) == 63 or i == len(rows) - 1
        assert len(idx) == len(days) * 4                                         # その日の 4 銘柄が全部入っている
    d = bv.draw_blocks(len(rows), 0)
    assert d.shape == (100, len(rows)) and d.min() >= 0 and d.max() < len(rows)
    assert any(len(set(x)) < len(x) for x in d.tolist())                         # 重複ありで引いている


def test_identity_draw_equals_single_model_sign():
    p = _panel()
    tr, te = _split(p)
    cols = bv.input_columns(_feats(p))
    sc = StandardScaler().fit(tr[cols])
    Xtr = pd.DataFrame(sc.transform(tr[cols]), columns=cols)
    Xte = pd.DataFrame(sc.transform(te[cols]), columns=cols)
    ytr = tr["y"].to_numpy()
    model = registry.resolve("model", "Ridge")
    rows = bv.block_rows(tr["ts"])
    v = bv.vote_pct(model, Xtr, ytr, Xte, rows, np.arange(len(rows))[None, :], {})
    assert np.array_equal(v, np.where(model(Xtr, ytr, Xte, {}) > 0, 100.0, 0.0))


def test_evaluation_labels_do_not_reach_buy_pct():
    p = _panel()
    tr, te = _split(p)
    for name in bv.NAMES.values():
        det = registry.resolve("detector", name)
        a, _ = det(tr, te, _feats(p), _ctx())
        b, _ = det(tr, te.assign(y=-0.5, y_fwd_20=0.5), _feats(p), _ctx())
        c, doc = det(tr, te.drop(columns=["y", "y_fwd_20"]), _feats(p), _ctx())   # 今日の行（ラベルなし）でも動く
        assert np.array_equal(a, b) and np.array_equal(a, c)
        assert "翌日リターンの平均bp" not in doc


def test_missing_training_labels_are_dropped_and_missing_column_stops():
    p = _panel()
    tr, te = _split(p)
    det = registry.resolve("detector", bv.NAMES[20])
    last = tr["ts"].max()
    holed = tr.copy()
    holed.loc[holed["ts"] == last, "y_fwd_20"] = np.nan
    a, doc = det(holed, te, _feats(p), _ctx())
    b, _ = det(tr[tr["ts"] < last], te, _feats(p), _ctx())
    assert np.array_equal(a, b) and doc["訓練の行"] == len(tr) - 4
    with pytest.raises(SystemExit):
        det(tr.drop(columns=["y_fwd_20"]), te, _feats(p), _ctx())
    with pytest.raises(SystemExit):
        bv.input_columns(["own_trend_dd_20", "LEAK_y"])


def test_leak_column_passes_through_and_jumps():
    p = _panel()
    for w, target in bv.TARGETS.items():
        q = p.assign(LEAK_x=p[target].fillna(0.0))
        tr, te = _split(q)
        buy, doc = registry.resolve("detector", bv.NAMES[w])(tr, te, _feats(q), _ctx())
        assert "LEAK_x" in doc["columns"]
        y = te[target].to_numpy()
        ok = np.isfinite(y)
        assert buy[ok & (y > 0)].mean() > buy[ok & (y < 0)].mean() + 50.0
