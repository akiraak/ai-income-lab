"""レジストリ `20261229-time-to-drop-hazard`（2026-12-29 のステージ 2）: 一定幅下がるまでの残り日数を学ぶ検知器 HZ1。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H3 の出力）／ ラベルが定義どおり（遅い実装と照合）／
   打ち切りの行は見届けた区間にだけ入る ／ 評価の行の `y` は買い% に効かない ／ leak 対照だけ本当の残り日数の列が入って跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261229_time_to_drop_hazard as hz
from cli import build

H3 = "H3 先20日ゲート（全列・学習）"


def _panel(n_days=600, n_sym=6, seed=0, strength=0.002):
    """own_x0（ゆっくり動く列）が高い間、下がりやすい。strength ＝ 0 なら雑音だけ。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        x0, e = np.zeros(n_days), rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        y = -strength * x0 + rng.normal(0, 0.01, n_days)
        rows.append(pd.DataFrame({"symbol": f"S{j}", "ts": ts, "own_x0": x0, "own_x1": rng.normal(size=n_days), "y": y,
                                  "y_fwd_20": pd.Series(y)[::-1].rolling(20).sum()[::-1].to_numpy()}))
    return pd.concat(rows, ignore_index=True).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=1)], p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx(model=hz.LEARNER):
    return {"seed": 0, "model": registry.resolve("model", model), "k": 8}


def _run(tr, te, feats):
    return registry.resolve("detector", hz.NAME)(tr, te, feats, _ctx())


def _brute(y):
    """ラベルの定義をそのまま書いた遅い実装（1 銘柄・穴なし）。"""
    n = len(y)
    T, C = np.zeros(n, dtype=int), np.zeros(n, dtype=int)
    for t in range(hz.SIGMA_WINDOW, n):
        line = -hz.A * np.std(y[t - hz.SIGMA_WINDOW:t], ddof=1) * np.sqrt(hz.HORIZON)
        C[t] = min(hz.HORIZON, n - t)
        cum = 0.0
        for k in range(C[t]):
            cum += y[t + k]
            if cum <= line:
                T[t] = k + 1
                break
    return T, C


def test_new_name_registered_spelled_and_existing_untouched():
    assert (hz.HORIZON, hz.A, hz.SIGMA_WINDOW, hz.STAGES) == (20, 1.0, 20, ((1, 2), (3, 5), (6, 10), (11, 20)))   # 事前固定
    key = dict(鍵=hz.NAME, モデル=hz.LEARNER, 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    assert hz.NAME in registry.available("detector")
    assert names.trial_name(key) == "own.hazard-drop.logit.shared@50"
    # 既存の登録名・表記・層の並びは前のまま
    assert H3 in registry.available("detector") and hz.LEARNER in registry.available("model")
    assert names.method_slug(H3) == "h3-gate20" and names.learner_slug("Ridge") == "ridge"
    assert build.layer_order(["own"]) == ["own"]
    # 既存の検知器 H3 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(400)
    tr, te = _split(p)
    a, _ = registry.resolve("detector", H3)(tr, te, _feats(p), _ctx("Ridge"))
    b, _ = fwd.forward_gate(20, tr, te, _feats(p), _ctx("Ridge"))
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_three():
    exp = config.resolve_experiment("dev_time_to_drop")
    assert exp["detectors"] == [hz.NAME] and exp["model"] == hz.LEARNER and exp["features_from"] == "own_2018"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 3             # レジストリの n_trials_planned


def test_label_matches_definition_and_censors_at_the_end():
    p = _panel(150, 3)
    q = p.sample(frac=1.0, random_state=1)                                            # 並びを崩しても行で返す
    T, C, sigma = hz.time_to_drop(q)
    got = pd.DataFrame({"s": q["symbol"].to_numpy(), "ts": q["ts"].to_numpy(), "T": T, "C": C, "sg": sigma}).sort_values(["s", "ts"])
    for s in p["symbol"].unique():
        wT, wC = _brute(p.loc[p["symbol"] == s, "y"].to_numpy())
        g = got[got["s"] == s]
        assert np.array_equal(g["T"].to_numpy(), wT) and np.array_equal(g["C"].to_numpy(), wC)
        assert g["sg"].isna().sum() == hz.SIGMA_WINDOW
    assert (T > 0).any() and ((T == 0) & (C == hz.HORIZON)).any() and ((C > 0) & (C < hz.HORIZON)).any()


def test_gap_in_dates_stops_the_observation():
    p = _panel(200, 1, strength=0.0)
    holed = p.drop(index=range(100, 130)).reset_index(drop=True)
    _T, C, _s = hz.time_to_drop(holed)
    assert C[99] == 1 and C[95] == 5 and C[80] == 20 and C[100] == 20                 # 行 99 の y（翌日ぶん）までは見る


def test_stage_rows_use_only_fully_observed_intervals():
    T = np.array([0, 0, 1, 4, 4, 15])
    C = np.array([20, 4, 20, 20, 4, 20])
    rows, event = hz.stage_rows(T, C, (1, 2))
    assert rows.tolist() == [True] * 6 and event.tolist() == [False, False, True, False, False, False]
    rows, event = hz.stage_rows(T, C, (3, 5))
    assert rows.tolist() == [True, False, False, True, False, True]                   # C ＝ 4 の行は届いていても入れない
    assert event[rows].tolist() == [False, True, False]
    rows, event = hz.stage_rows(T, C, (11, 20))
    assert rows.tolist() == [True, False, False, False, False, True] and event[rows].tolist() == [False, True]


def test_contract_and_learns_the_slow_state():
    p = _panel()
    tr, te = _split(p)
    before = tr.copy()
    res = _run(tr, te, _feats(p))
    assert len(res) == 2                                                              # 出口% は返さない
    buy, doc = res
    assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
    assert doc["columns"] == ["own_x0", "own_x1"] and 0.0 < doc["土台"] < 1.0 and len(doc["区間ごと"]) == 4
    assert np.corrcoef(buy, te["own_x0"])[0, 1] < -0.5                                # 下がりやすい状態で買い% が下がる
    assert doc["買い%と本当の残り日数の順位相関"] > 0.1
    json.dumps(doc, ensure_ascii=False)                                               # 記録に書ける
    pd.testing.assert_frame_equal(tr, before)                                         # 渡されたテーブルを書き換えない
    assert np.array_equal(buy, _run(tr, te, _feats(p))[0])                            # 同じ入力なら同じ


def test_no_evaluation_labels_and_no_lookahead():
    p = _panel(400)
    tr, te = _split(p)
    feats = _feats(p)
    a, _ = _run(tr, te, feats)
    te2 = te.copy()
    te2["y"] = te2["y"].to_numpy()[::-1] * 5.0
    assert np.array_equal(a, _run(tr, te2, feats)[0])
    assert np.array_equal(a, _run(tr, te.drop(columns=["y", "y_fwd_20"]), feats)[0])  # 評価のラベルは併記だけ
    days = np.sort(te["ts"].unique())
    late = (te["ts"] >= days[len(days) // 2]).to_numpy()
    te3 = te.copy()
    te3.loc[late, ["own_x0", "own_x1"]] = 9.0
    assert np.allclose(a[~late], _run(tr, te3, feats)[0][~late], atol=1e-9)           # 後ろ半分を壊しても前半分は同じ


def test_leak_adds_the_true_remaining_days_and_jumps():
    p = _panel(400, strength=0.0)                                                     # own の列に情報なし
    p["LEAK_future_ret"] = p["y"]
    tr, te = _split(p)
    buy, doc = _run(tr, te, _feats(p))
    assert hz.LEAK_TRUE in doc["columns"] and hz.LEAK_TRUE not in tr and hz.LEAK_TRUE not in te
    assert doc["買い%と本当の残り日数の順位相関"] > 0.5
    _b, plain = _run(tr, te, ["own_x0", "own_x1"])
    assert hz.LEAK_TRUE not in plain["columns"]                                       # LEAK_ の列が無ければ足さない
    assert plain["買い%と本当の残り日数の順位相関"] < doc["買い%と本当の残り日数の順位相関"]


def test_other_learner_stops():
    p = _panel(200, 2)
    tr, te = _split(p)
    with pytest.raises(SystemExit):
        registry.resolve("detector", hz.NAME)(tr, te, _feats(p), _ctx("Ridge"))
