"""レジストリ `20270101-money-weighted-calib`（2027-01-01 のステージ 2）: 較正だけを金額で重み付けした先 10 ／ 40 日ゲート MW1 2 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H1 ／ H4 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   予測値と重みなしの買い% が既存のゲートと同じ ／ 重みを全部 1 にすると既存の買い% に戻る ／ 重みの向き ／ 出力の契約 ／
   評価のラベルを見ない ／ leak 対照が跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, contracts, names, registry
from ail.detectors import fwd
from ail.features import labels
from ail.ideas import i20270101_money_weighted_calib as mw
from ail.models import calibrate

OLD = {10: "H1 先10日ゲート（全列・学習）", 40: "H4 先40日ゲート（全列・学習）"}


def _panel(n_days=900, n_sym=4, seed=0, leak=False):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2015-01-02", periods=n_days, freq="D", tz="UTC")
    rows = []
    for i in range(n_sym):
        r = rng.normal(0.0003, 0.011, n_days)
        bars = pd.DataFrame({"ts": ts, "close": 100 * np.exp(np.cumsum(r))})
        x = pd.DataFrame({"own_ret_1": np.r_[0.0, r[:-1]],
                          "own_ret_5": pd.Series(r).rolling(5).sum().shift(1).to_numpy(),
                          "own_vol_20": pd.Series(r).rolling(20).std().shift(1).to_numpy(),
                          "own_trend20_dist": rng.normal(size=n_days)})
        d = pd.concat([bars, x, labels.build_scales(bars, [10, 40], leak=leak)], axis=1)
        d["symbol"] = f"S{i}"
        d["y"] = np.r_[r[1:], np.nan]
        rows.append(d)
    return pd.concat(rows, ignore_index=True).sort_values(["ts", "symbol"]).dropna().reset_index(drop=True)


def _split(p, q=0.7):
    cut = pd.to_datetime(p["ts"]).quantile(q)
    return p[p["ts"] < cut], p[p["ts"] >= cut]


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, "fwd_columns": "own"}


def _run(name, tr, te, feats):
    return registry.resolve("detector", name)(tr, te, feats, _ctx())


def test_new_names_registered_spelled_and_existing_untouched():
    assert mw.WINDOWS == (10, 40)                                                     # 事前固定
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own trend", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for w, name in mw.NAMES.items():
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own-trend.fwd{w}-gate-money.ridge.shared@50"   # レジストリの key_shape
    for w, n in OLD.items():                                                          # 既存の登録名と表記は前のまま
        assert n in registry.available("detector")
        tag = {10: "h1", 40: "h4"}[w]
        assert names.trial_name({**key, "鍵": n}) == f"own-trend.{tag}-gate{w}.ridge.shared@50"
    # 既存の H1 ／ H4 の出力は、MW1 を呼んだ後でも変わらない
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    for w, n in OLD.items():
        before, doc = _run(n, tr, te, feats)
        _run(mw.NAMES[w], tr, te, feats)
        after, doc2 = _run(n, tr, te, feats)
        assert np.array_equal(before, after) and doc == doc2 and "較正の重み" not in doc


def test_config_resolves_and_counts_six():
    exp = config.resolve_experiment("dev_money_weighted_calib")
    assert exp["detectors"] == list(mw.NAMES.values()) and exp["model"] == "Ridge"
    assert exp["features_from"] == "trade_own_fwdmulti_a" and exp["model_args"]["fwd_columns"] == "own"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 6             # レジストリの n_trials_planned
    assert [float(t) for t in exp["trading"]["thresholds"]] == list(mw.THETAS)


@pytest.mark.parametrize("w", mw.WINDOWS)
def test_predictions_are_the_existing_gate_and_unit_weights_restore_it(w):
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    old, old_doc = fwd.forward_gate(w, tr, te, feats, _ctx())
    ref, doc, p_cal, y_cal, p_te = mw.gate_with_predictions(w, tr, te, feats, _ctx())
    assert np.array_equal(ref, old) and doc == old_doc and doc["source"] != "train"
    # 取り出した予測値と実現値の対から、既存の較正がそのまま作れる ＝ 較正の行の取り違えが無い
    cal = calibrate.fit_from_predictions(p_cal, y_cal, "holdout")
    assert cal.a == old_doc["a"] and cal.b == old_doc["b"] and np.array_equal(cal.buy_pct(p_te), old)
    ones = mw.fit_weighted(p_cal, y_cal, np.ones(len(y_cal)), "holdout")              # 重みを全部 1 → 既存の買い%
    assert np.allclose(ones.buy_pct(p_te), old, atol=1e-4)


def test_weights_read_money_not_counts():
    rng = np.random.default_rng(0)
    pred = rng.normal(size=4000)
    y = np.where(np.arange(4000) % 5 < 2, 0.03, -0.01)                                # 上がる回数 40%・上がる金額 2/3
    w = mw.money_weights(y)
    assert w.mean() == pytest.approx(1.0) and w.max() / w.min() == pytest.approx(3.0)
    assert np.median(calibrate.fit_from_predictions(pred, y, "holdout").buy_pct(pred)) == pytest.approx(40.0, abs=1.0)
    assert np.median(mw.fit_weighted(pred, y, w, "holdout").buy_pct(pred)) == pytest.approx(200.0 / 3.0, abs=1.0)
    # 傾きが学べないとき: 重み 1 なら既存の定数と同じ
    flat = np.zeros(4000)
    a, b = mw.fit_weighted(flat, y, np.ones(4000), "holdout"), calibrate.fit_from_predictions(flat, y, "holdout")
    assert a.source == b.source == "constant" and a.b == pytest.approx(b.b)
    assert np.array_equal(mw.money_weights(np.zeros(3)), np.ones(3))


@pytest.mark.parametrize("w", mw.WINDOWS)
def test_contract_and_no_evaluation_labels(w):
    p = _panel()
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    res = _run(mw.NAMES[w], tr, te, feats)
    assert len(res) == 2                                                              # 出口% は返さない
    buy, doc = res
    assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
    assert doc["columns"] == ["own_ret_1", "own_ret_5", "own_vol_20"]                 # own_trend* は見ない
    assert doc["target"] == f"y_fwd_{w}" and 0.01 <= doc["重みの上位1%の占有率"] < 1
    assert set(doc["片方だけが持つ"]) == {"50", "55", "60"}
    json.dumps(doc, ensure_ascii=False)                                               # 記録に書ける
    # 評価の行のラベルを消しても買い% は同じ（y を読むのは併記だけ）
    blind, bdoc = _run(mw.NAMES[w], tr, te.drop(columns=["y", "y_fwd_10", "y_fwd_40"]), feats)
    assert np.array_equal(buy, blind)
    assert bdoc["片方だけが持つ"]["50"]["重みありだけが持つ"]["翌日リターンの平均bp"] is None


def test_one_sided_rows():
    ts = pd.date_range("2020-01-01", periods=3, freq="D", tz="UTC")
    te = pd.DataFrame({"symbol": ["A", "B"] * 3, "ts": np.repeat(ts, 2), "y": [0.01, 0.02, 0.03, 0.04, 0.05, 0.06]})
    buy = np.array([60.0, 40.0, 60.0, 40.0, 40.0, 40.0])                              # A を 2 日持つ
    ref = np.array([40.0, 40.0, 60.0, 60.0, 40.0, 40.0])                              # A と B を 2 日目だけ持つ
    d = mw.one_sided(te, buy, ref)["50"]
    assert d["重みありだけが持つ"] == {"行": 1, "日付": 1, "翌日リターンの平均bp": 100.0}
    assert d["重みなしだけが持つ"] == {"行": 1, "日付": 1, "翌日リターンの平均bp": 400.0}


@pytest.mark.parametrize("w", mw.WINDOWS)
def test_leak_jumps(w):
    p = _panel(leak=True)
    tr, te = _split(p)
    feats = contracts.feature_columns(p)
    assert any(c.startswith("LEAK_") for c in feats)
    buy, _ = _run(mw.NAMES[w], tr, te, feats)
    y = te[f"y_fwd_{w}"].to_numpy()
    assert buy[y > 0].mean() > buy[y < 0].mean() + 20.0
