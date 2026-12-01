"""レジストリ `20261201-freeze-on-high-vol-days`: 値動きの大きい日の予測で売買を凍結する検知器 FZ1。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記）／ 凍結しない日は素の own × Ridge（`cli/run.py` の形式 (A)）と
   1 ビットも違わない ／ 凍結の日は 50 ちょうど ＝ シミュレーターが建ても降りもしない ／ 出力の契約 ／ 訓練分割だけで決める ／ leak が入る。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.ideas import i20261201_freeze_on_high_vol_days as fz
from ail.validation.simulate import simulate


def _panel(n_days=420, n_sym=8, seed=0):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    sig = 0.01 * (1 + (np.arange(n_days) // 40) % 2)                         # 荒い時期と静かな時期（続く）
    common = rng.normal(0, 1, n_days) * sig
    rows = []
    for j in range(n_sym):
        r = common + rng.normal(0.0003, 0.008, n_days)
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "y": np.r_[r[1:], np.nan]})
        s = pd.Series(r)
        df["own_ret_1"] = r
        df["own_vol_5"] = s.rolling(5).std().to_numpy()
        df["own_vol_20"] = s.rolling(20).std().to_numpy()
        df["own_park_20"] = s.abs().rolling(20).mean().to_numpy()
        df["own_dow"] = ts.dayofweek
        df["own_x0"] = rng.normal(size=n_days)
        rows.append(df)
    p = pd.concat(rows, ignore_index=True).dropna().sort_values(["ts", "symbol"]).reset_index(drop=True)
    return p


def _split(p, cut_frac=0.75):
    days = np.sort(p["ts"].unique())
    cut = days[int(len(days) * cut_frac)]
    return p[p["ts"] < cut].reset_index(drop=True), p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge")}


def _run():
    return registry.resolve("detector", fz.NAME)


def test_registered_spelled_and_existing_untouched():
    assert fz.NAME in registry.available("detector")
    for n in ("H1 先10日ゲート（全列・学習）", "T3 QUANT（60日窓）",
              "RG2 市場の状態4本の局面のクラスタごとの翌日の上がる割合（k-means・3個）"):
        assert n in registry.available("detector")                          # 既存の登録名はそのまま
    key = dict(鍵="全部使う（基準）", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own",
               層="adjusted", 期間="2018-01-31", 銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    plain = names.trial_name(key)
    key.update(鍵="RG2 市場の状態4本の局面のクラスタごとの翌日の上がる割合（k-means・3個）")
    assert names.trial_name(key).split(".")[1] == "regime-kmeans3-rate1d"   # 既存の表記は変わらない
    for th in ("50", "55", "60"):
        key.update(鍵=fz.NAME, 閾値=th)
        assert names.trial_name(key).split(".")[:4] == ["own", "ridge-freeze-volday", "ridge", f"shared@{th}"]
    assert "freeze" not in plain


def test_unfrozen_rows_equal_plain_own_ridge():
    """凍結しない行は `cli/run.py` の素の own × Ridge（形式 (A)・全部使う）と 1 ビットも違わない。"""
    from cli.run import fold_buy_pct

    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    ctx = _ctx()
    buy_plain, _e, _n, _d = fold_buy_pct(tr, te, feats, {}, dict(ctx), model=ctx["model"],
                                         selectors={"全部使う（基準）": registry.resolve("selector", "全部使う（基準）")},
                                         detectors={}, baselines={}, form="shared", k=16, groups={}, f=1, picked=[])
    plain = np.asarray(buy_plain["全部使う（基準）"], dtype=float)
    base, _ = fz.base_buy(tr, te, feats, dict(ctx))
    assert np.array_equal(base, plain)
    buy, doc = _run()(tr, te, feats, dict(ctx))
    buy = np.asarray(buy, dtype=float)
    frozen = buy == fz.FREEZE_PCT
    assert np.array_equal(buy[~frozen], plain[~frozen])
    assert 0 < doc["凍結した行"] < len(te)


def test_name_has_no_pipe():
    assert "|" not in fz.NAME                                                # 検証結果一覧の表が壊れる


def test_output_contract_and_training_only():
    p = _panel()
    tr, te = _split(p)
    buy, doc = _run()(tr, te, _feats(p), _ctx())
    buy = np.asarray(buy, dtype=float)
    assert len(buy) == len(te) and np.isfinite(buy).all()
    assert (buy >= 0).all() and (buy <= 100).all()
    mask = buy == 50.0
    per_day = pd.Series(mask).groupby(te["ts"].to_numpy()).nunique()
    assert (per_day == 1).all()                                              # 凍結は日ごと（全銘柄で同じ）
    assert doc["訓練の日"] == tr["ts"].nunique()
    assert 0.3 <= doc["凍結日の割合（訓練）"] <= 0.7                           # 中央値で切る
    assert doc["カレンダーの列"].startswith("own_dow")
    te2 = te.assign(y=-te["y"])                                              # 評価の y を変えても同じ
    buy2 = np.asarray(_run()(tr, te2, _feats(p), _ctx())[0], dtype=float)
    assert np.array_equal(buy, buy2)


def test_freeze_value_keeps_position():
    """50 ちょうどの日は θ 50 ／ 55 ／ 60 のどれでも建ても降りもしない（シミュレーターは変えていない）。"""
    y = np.array([0.01, -0.02, 0.03, -0.01, 0.02])
    for th in (50, 55, 60):
        r = simulate(np.array([90.0, 50.0, 50.0, 10.0, 50.0]), y, th)
        assert list(r["pos"]) == [1, 1, 1, 0, 0]


def test_leak_enters_freeze_inputs():
    p = _panel()
    lk = p.assign(LEAK_y_fwd_1=p["y"])
    tr, te = _split(lk)
    _b, doc = _run()(tr, te, _feats(lk), _ctx())
    assert "LEAK_y_fwd_1" in doc["凍結の判定器の列"] and "LEAK_y_fwd_1|abs" in doc["凍結の判定器の列"]
    assert "LEAK_y_fwd_1" in doc["columns"]
