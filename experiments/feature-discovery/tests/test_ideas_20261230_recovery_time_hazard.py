"""レジストリ `20261230-recovery-time-hazard`（2026-12-31 のステージ 2）: 直近の高値を取り戻すまでの日数を学ぶ検知器 RT1 ＋ 基準線 1 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H3 の出力）／ 状態とラベルが定義どおり（遅い実装と照合）／
   訓練の終わりより後の終値がラベルに入らない ／ 出力の契約（行数・0〜100）／ `y` を読まない・先を見ない ／ leak 対照だけ本当の残り日数が入って跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261230_recovery_time_hazard as rt
from cli import build

H3 = "H3 先20日ゲート（全列・学習）"
AUC = "AUC（評価・20日以内に取り戻すか）"


def _panel(n_days=600, n_sym=6, seed=0, strength=0.003):
    """own_x0（ゆっくり動く列）が高いと翌日以降に上がりやすい。strength ＝ 0 なら雑音だけ。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        x0, e = np.zeros(n_days), rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        y = strength * x0 + rng.normal(0, 0.01, n_days)                  # 翌日のリターン
        rows.append(pd.DataFrame({"symbol": f"S{j}", "ts": ts, "own_ret_1": np.r_[0.0, y[:-1]], "own_x0": x0,
                                  "own_x1": rng.normal(size=n_days), "y": y,
                                  "y_fwd_20": pd.Series(y)[::-1].rolling(20).sum()[::-1].to_numpy()}))
    return pd.concat(rows, ignore_index=True).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.7):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=1)], p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx(model=rt.LEARNER):
    return {"seed": 0, "model": registry.resolve("model", model), "k": 8}


def _run(tr, te, feats):
    return registry.resolve("detector", rt.NAME)(tr, te, feats, _ctx())


def test_new_names_registered_spelled_and_existing_untouched():
    assert (rt.WINDOW, rt.HORIZON, rt.STAGES) == (60, 20, ((1, 1), (2, 3), (4, 7), (8, 12), (13, 20)))   # 事前固定
    key = dict(鍵=rt.NAME, モデル=rt.LEARNER, 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    assert rt.NAME in registry.available("detector")
    assert names.trial_name(key) == "own.recover20-hazard.logit-hazard.shared@50"
    assert rt.DEPTH_ONLY in registry.available("model") and names.method_slug(rt.DEPTH_ONLY) == names.learner_slug(rt.DEPTH_ONLY)
    # 既存の登録名・表記・層の並びは前のまま（学習器「ロジスティック回帰」の名札も書き換えない）
    assert H3 in registry.available("detector")
    assert registry.resolve("model", "ロジスティック回帰").__ail_name__ == "ロジスティック回帰"
    assert names.learner_slug("ロジスティック回帰") == "logit" and names.learner_slug("Ridge") == "ridge"
    assert names.method_slug(H3) == "h3-gate20" and build.layer_order(["own"]) == ["own"]
    # 既存の検知器 H3 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(400)
    tr, te = _split(p)
    a, _ = registry.resolve("detector", H3)(tr, te, _feats(p), _ctx("Ridge"))
    b, _ = fwd.forward_gate(20, tr, te, _feats(p), _ctx("Ridge"))
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_three():
    exp = config.resolve_experiment("dev_recovery_time")
    assert exp["detectors"] == [rt.NAME] and exp["model"] == rt.LEARNER and exp["features_from"] == "own_2018"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 3             # レジストリの n_trials_planned
    assert rt.DEPTH_ONLY in exp["baselines"]


def test_state_and_label_match_the_definition():
    p = _panel(200, 3).sample(frac=1.0, random_state=1)                               # 並びを崩しても行で返す
    st = rt.drawdown_state(p)
    T, C = rt.recovery_days(st)
    for s in p["symbol"].unique():
        rows = np.flatnonzero((p["symbol"] == s).to_numpy())
        rows = rows[np.argsort(p["ts"].to_numpy()[rows])]
        P = np.cumsum(p["own_ret_1"].to_numpy()[rows])
        n = len(P)
        for t in range(n):
            lo = max(0, t - rt.WINDOW + 1)
            top = lo + int(np.argmax(P[lo:t + 1]))
            i = rows[t]
            assert np.isclose(st["dd"].iloc[i], P[t] - P[top], atol=1e-9) and st["age"].iloc[i] == t - top
            ahead = [k for k in range(1, min(rt.HORIZON, n - 1 - t) + 1) if P[t + k] >= P[top] - rt.EPS]
            assert T[i] == (ahead[0] if ahead else 0) and C[i] == min(rt.HORIZON, n - 1 - t)
    top_rows = (st["age"] == 0).to_numpy()
    assert top_rows.any() and (st["dd"].to_numpy()[top_rows] == 0).all() and (st["dd"] <= 0).all()


def test_label_stays_inside_the_given_rows():
    st = rt.drawdown_state(_panel(200, 10, strength=0.0))
    days = np.sort(st["t"].unique())
    early = (st["t"] <= days[149]).to_numpy()
    T, C = rt.recovery_days(st)
    Te, Ce = rt.recovery_days(st.loc[early])
    left = 149 - np.searchsorted(days, st["t"].to_numpy()[early])                     # 渡した期間の中に残っている足の数
    assert np.array_equal(Ce, np.minimum(left, rt.HORIZON))
    assert np.array_equal(Te, np.where(T[early] <= left, T[early], 0))                # 期間の外で届いた行は「届いていない」＝ 打ち切り
    assert ((T[early] > 0) & (Te == 0)).any()


def test_contract_and_calibration_ignores_the_evaluation():
    p = _panel()
    tr, te = _split(p)
    before = tr.copy()
    res = _run(tr, te, _feats(p))
    assert len(res) == 2                                                              # 出口% は返さない
    buy, doc = res
    assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
    assert doc["columns"] == ["own_ret_1", "own_x0", "own_x1", rt.DEPTH, rt.AGE]
    assert doc["source"] == "holdout" and len(doc["区間ごと"]) == len(rt.STAGES) and doc["訓練の終わりで打ち切った行"] > 0
    assert doc[AUC] > 0.6                                                             # 取り戻しやすい状態を拾う
    json.dumps(doc, ensure_ascii=False)                                               # 記録に書ける
    pd.testing.assert_frame_equal(tr, before)                                         # 渡されたテーブルを書き換えない
    assert np.array_equal(buy, _run(tr, te, _feats(p))[0])                            # 同じ入力なら同じ
    one = te[te["ts"] == te["ts"].min()].reset_index(drop=True)                       # 評価が 1 日だけでも動く
    b1, d1 = _run(tr, one, _feats(p))
    assert np.allclose(b1, buy[(te["ts"] == te["ts"].min()).to_numpy()]) and d1["a"] == doc["a"] and d1["b"] == doc["b"]


def test_no_returns_label_and_no_lookahead():
    p = _panel(400)
    tr, te = _split(p)
    feats = _feats(p)
    a, _ = _run(tr, te, feats)
    drop = ["y", "y_fwd_20"]
    assert np.array_equal(a, _run(tr.drop(columns=drop), te.drop(columns=drop), feats)[0])    # リターンのラベルは読まない
    days = np.sort(te["ts"].unique())
    late = (te["ts"] >= days[len(days) // 2]).to_numpy()
    te2 = te.copy()
    te2.loc[late, "own_ret_1"] = -0.05
    te2.loc[late, "own_x0"] = 9.0
    assert np.allclose(a[~late], _run(tr, te2, feats)[0][~late], atol=1e-9)           # 後ろ半分を壊しても前半分は同じ


def test_depth_only_baseline_uses_depth_only():
    p = _panel(400)
    tr, te = _split(p)
    fn = registry.resolve("model", rt.DEPTH_ONLY)
    pr = np.asarray(fn(tr, te, _feats(p), _ctx()), dtype=float)
    assert len(pr) == len(te) and np.isfinite(pr).all() and (np.abs(pr) <= 50).all()
    assert np.array_equal(pr, fn(tr, te.assign(own_x0=0.0, own_x1=0.0), _feats(p), _ctx()))   # ほかの列は見ない
    _buy, doc = _run(tr, te, _feats(p))
    assert doc["下落率だけの形の休む行の割合"] == round(float((pr <= 0).mean()), 4)


def test_leak_adds_the_true_remaining_days_and_jumps():
    p = _panel(400, strength=0.0)                                                     # own の列に情報なし
    p["LEAK_future_ret"] = p["y"]
    tr, te = _split(p)
    _b, doc = _run(tr, te, _feats(p))
    assert rt.LEAK_TRUE in doc["columns"] and rt.LEAK_TRUE not in tr and rt.LEAK_TRUE not in te
    _b, plain = _run(tr, te, ["own_ret_1", "own_x0", "own_x1"])
    assert rt.LEAK_TRUE not in plain["columns"]                                       # LEAK_ の列が無ければ足さない
    assert doc[AUC] > 0.95 and doc[AUC] > plain[AUC]


def test_other_learner_stops():
    p = _panel(200, 2)
    tr, te = _split(p)
    with pytest.raises(SystemExit):
        registry.resolve("detector", rt.NAME)(tr, te, _feats(p), _ctx("Ridge"))
