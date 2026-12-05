"""レジストリ `20261205-refit63-in-detector`（2026-12-05 のステージ 2）: 先 10 ／ 20 日ゲートを評価期間の中で 63 営業日ごとに学び直す検知器 2 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H1 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   配線の検査（ブロック長を評価期間より長くすると既存の H1 ／ H3 と bit で同じ）／ 出力の契約（行数・0〜100・ブロックの数）／
   訓練に足す行はラベルがブロックの初日より前に確定している ／ 先のラベルを壊しても前のブロックの買い% は変わらない ／ leak 対照の列はそのまま通る。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.detectors import fwd
from ail.ideas import i20261205_refit63_in_detector as rf

SPELL = {"H1": "h1-gate10-refit63", "H3": "h3-gate20-refit63"}


def _panel(n_days=700, n_sym=4, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        x0 = np.zeros(n_days)
        e = rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        r = rng.normal(0.0003, 0.01, n_days)
        r[1:] += 0.002 * x0[:-1]                       # 続く信号（先 10 ／ 20 日の符号に効く）
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50 * np.exp(np.cumsum(r))})
        lc = np.log(df["close"])
        df["y"] = lc.shift(-1) - lc
        for w in (10, 20):
            df[f"y_fwd_{w}"] = lc.shift(-w) - lc
        df["own_ret_1"] = np.r_[0.0, np.diff(lc.to_numpy())]
        df["own_x0"] = x0
        df["own_x1"] = rng.normal(size=n_days)
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7, gap_days=45):
    """訓練の末尾は評価の初日から暦 45 日ぶんパージ（先 20 営業日のラベルが評価の初日より前に確定する）。"""
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    tr = p[p["ts"] < cut - pd.Timedelta(days=gap_days)].reset_index(drop=True)
    te = p[p["ts"] >= cut].reset_index(drop=True)
    return tr, te


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx(**kw):
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, **kw}


def test_new_names_registered_spelled_and_existing_untouched():
    assert rf.BLOCK == 63 and rf.WINDOWS == {"H1": 10, "H3": 20}
    assert rf.NAMES["H1"] == "H1 先10日ゲート（全列・学習・63日ごと学び直し）"       # レジストリの structure の登録名
    assert rf.NAMES["H3"] == "H3 先20日ゲート（全列・学習・63日ごと学び直し）"
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for tag, name in rf.NAMES.items():
        assert name in registry.available("detector")
        key.update(鍵=name)
        assert names.trial_name(key) == f"own.{SPELL[tag]}.ridge.shared@50"      # レジストリの key_shape
    # 既存の登録名と表記は前のまま
    for n in ("H1 先10日ゲート（全列・学習）", "H3 先20日ゲート（全列・学習）", "H1 先10日ゲート（全列・学習・土台差）", "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    key.update(鍵="H1 先10日ゲート（全列・学習）")
    assert names.trial_name(key) == "own.h1-gate10.ridge.shared@50"
    key.update(鍵="H3 先20日ゲート（全列・学習）")
    assert names.trial_name(key) == "own.h3-gate20.ridge.shared@50"
    key.update(鍵="全部使う（基準）")
    assert names.trial_name(key) == "own.all.ridge.shared@50"
    # 既存の検知器 H1 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel()
    tr, te = _split(p)
    a, _ = registry.resolve("detector", "H1 先10日ゲート（全列・学習）")(tr, te, _feats(p), _ctx())
    b, _ = fwd.forward_gate(10, tr, te, _feats(p), _ctx())
    assert np.array_equal(a, b)


def test_block_longer_than_evaluation_is_bit_identical_to_existing_gate():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    for tag, w in rf.WINDOWS.items():
        for kw in ({}, {"fwd_columns": "own"}):
            a, doc = rf.gate_refit(w, tr, te, feats, _ctx(**kw), block=10 ** 6)
            b, doc_b = registry.resolve("detector", fwd.name_of(tag, w) if tag != "H1" else "H1 先10日ゲート（全列・学習）")(
                tr, te, feats, _ctx(**kw))
            assert np.array_equal(a, np.asarray(b, dtype=float))                 # 配線の検査（レジストリ）
            assert doc["学び直し"]["ブロックの数"] == 1 and doc["学び直し"]["blocks"][0]["足した評価の行"] == 0
            assert doc["columns"] == doc_b["columns"] and doc["訓練の行"] == doc_b["訓練の行"]


def test_contract_blocks_and_refit_changes_later_blocks_only():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    days, pos, blk = rf.block_rows(te)
    assert len(days) == 210 and int(blk.max()) == 3                              # 63 ＋ 63 ＋ 63 ＋ 21 日
    for tag, w in rf.WINDOWS.items():
        buy, doc = registry.resolve("detector", rf.NAMES[tag])(tr, te, feats, _ctx())
        assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
        info = doc["学び直し"]
        assert info["ブロック長"] == 63 and info["ブロックの数"] == 4 and len(info["blocks"]) == 4
        assert [b["評価の行"] for b in info["blocks"]] == [int((blk == k).sum()) for k in range(4)]
        rows = [b["訓練の行"] for b in info["blocks"]]
        assert rows == sorted(rows) and len(set(rows)) == 4                      # 学び直すたびに訓練の行が増える
        conf = rf.confirm_dates(te, w)
        for k in range(1, 4):
            assert info["blocks"][k]["足した評価の行"] == int((conf < days[k * 63]).sum())
        assert set(info["境目"]) == {"50", "55", "60"} and info["境目"]["50"]["境目の日の数"] == 3
        base, _ = fwd.forward_gate(w, tr, te, feats, _ctx())
        base = np.asarray(base, dtype=float)
        assert np.allclose(buy[blk == 0], base[blk == 0], atol=1e-9)             # 最初のブロックは既存のゲートと同じ学び方
        assert not np.allclose(buy[blk >= 1], base[blk >= 1], atol=1e-9)         # 2 つ目からは学び直した買い%


def test_training_rows_have_labels_confirmed_before_block_start():
    p = _panel()
    _, te = _split(p)
    days, pos, _ = rf.block_rows(te)
    ts = pd.to_datetime(te["ts"]).reset_index(drop=True)
    for w in rf.WINDOWS.values():
        conf = rf.confirm_dates(te, w)
        assert len(conf) == len(te) and list(conf.index) == list(range(len(te)))
        ok = conf.notna().to_numpy()
        assert (pos[~ok] >= len(days) - w).all() and (pos[ok] < len(days) - w).all()   # 末尾の w 本だけ確定する日が無い
        assert (days[pos[ok] + w] == pd.Index(conf[ok])).all()                    # 確定する日 ＝ その銘柄の w 本あとの行の日
        for k in range(1, 4):
            b = days[k * 63]
            add = (conf < b).to_numpy()
            assert add.any() and (ts[add] < b).all()
            assert int(pos[add].max()) == k * 63 - w - 1                          # ラベルが b より前に確定する最後の日まで・それより後は入れない


def test_future_labels_do_not_reach_earlier_blocks():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    days, _, blk = rf.block_rows(te)
    for tag, w in rf.WINDOWS.items():
        det = registry.resolve("detector", rf.NAMES[tag])
        target = f"y_fwd_{w}"
        a, _ = det(tr, te, feats, _ctx())
        elig1 = (rf.confirm_dates(te, w) < days[63]).to_numpy()                   # 2 つ目のブロックの訓練に入る評価の行
        # 2 つ目のブロックの初日より前に確定しないラベルを壊しても、最初の 2 ブロックの買い% は 1 ビットも変わらない
        te2 = te.copy()
        te2.loc[~elig1, target] = -te2.loc[~elig1, target] + 0.5
        b, _ = det(tr, te2, feats, _ctx())
        assert np.array_equal(a[blk <= 1], b[blk <= 1])
        assert not np.array_equal(a[blk >= 2], b[blk >= 2])
        # 確定しているラベルを壊すと 2 つ目のブロックは変わる・最初のブロック（tr だけで学ぶ）は変わらない
        te3 = te.copy()
        te3.loc[elig1, target] = -te3.loc[elig1, target] + 0.5
        c, _ = det(tr, te3, feats, _ctx())
        assert np.array_equal(a[blk == 0], c[blk == 0])
        assert not np.array_equal(a[blk == 1], c[blk == 1])
        # 評価の 1 日ラベル y は読まない
        d, _ = det(tr, te.assign(y=0.0), feats, _ctx())
        assert np.array_equal(a, d)


def test_refuses_short_block_and_training_not_before_evaluation():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    with pytest.raises(SystemExit):
        rf.gate_refit(20, tr, te, feats, _ctx(), block=10)                        # ブロック長 < 先の期間
    with pytest.raises(SystemExit):
        rf.gate_refit(10, pd.concat([tr, te.iloc[:8]], ignore_index=True), te, feats, _ctx())   # 訓練が評価の初日にかかる
    with pytest.raises(SystemExit):
        rf.gate_refit(10, tr, te.drop(columns=["y_fwd_10"]), feats, _ctx())       # 評価の行にラベルの列が無い


def test_boundary_switches_counts_flips_on_block_edges():
    sym = np.array(["A"] * 6 + ["B"] * 6)
    pos = np.array(list(range(6)) * 2)
    buy = np.array([60, 60, 60, 40, 40, 60,      # A: 境目（3 日目）で変わる・5 日目でも変わる
                    60, 60, 60, 60, 60, 60.0])   # B: 変わらない
    out = rf.boundary_switches(sym, pos, buy, block=3, thetas=(50, 70))
    assert out["50"]["境目の日の切り替え"] == 1 and out["50"]["境目の日の数"] == 1
    assert out["50"]["ほかの日の切り替えの1日あたり"] == round(1 / 4, 3)
    assert out["50"]["買い%がθを超える行の割合"] == round(10 / 12, 4)
    assert out["70"]["境目の日の切り替え"] == 0 and out["70"]["買い%がθを超える行の割合"] == 0.0


def test_leak_column_passes_through_and_jumps():
    p = _panel()
    p["LEAK_fwd_10"] = p["y_fwd_10"].fillna(0.0)
    tr, te = _split(p)
    feats = _feats(p)
    buy, doc = registry.resolve("detector", rf.NAMES["H1"])(tr, te, feats, _ctx())
    assert "LEAK_fwd_10" in doc["columns"]
    y = te["y_fwd_10"].to_numpy()
    ok = np.isfinite(y)
    assert buy[ok & (y > 0)].mean() > buy[ok & (y < 0)].mean() + 30.0             # leak 対照は既存のゲートと同じく跳ねる
