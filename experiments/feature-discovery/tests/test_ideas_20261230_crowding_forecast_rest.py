"""レジストリ `20261230-crowding-forecast-rest`（2026-12-30 のステージ 2）: 先 20 日の集中度を当てて休む検知器 CF1 ＋ 基準線 7 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H3 の出力）／ 集中度が定義どおり・60 日分そろった銘柄だけ ／
   目的変数は訓練分割の中だけ（最後の 20 日は欠損）／ 出力の契約（行数・0〜100・同じ日は同じ値）／ 評価の `y` を読まない・先を見ない ／
   基準線は休む日の数が同じ ／ leak 対照だけ本当の集中度が入って AUC が跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261230_crowding_forecast_rest as cf
from cli import build

H3 = "H3 先20日ゲート（全列・学習）"


def _panel(n_days=700, n_sym=10, seed=0):
    """200 日ごとに 50 日間だけ、全銘柄が共通の値動きで強く動く。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    together = (np.arange(n_days) % 200) >= 150
    common = rng.normal(0, 1, n_days) * np.where(together, 0.02, 0.003)
    rows = []
    for j in range(n_sym):
        r = common + rng.normal(0, 0.01, n_days)
        y = np.r_[r[1:], 0.0]
        rows.append(pd.DataFrame({"symbol": f"S{j}", "ts": ts, "own_ret_1": r, "own_x0": rng.normal(size=n_days), "y": y,
                                  "y_fwd_20": pd.Series(y)[::-1].rolling(20).sum()[::-1].to_numpy()}))
    return pd.concat(rows, ignore_index=True).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _split(p, frac=0.65):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=1)], p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx(model=cf.LEARNER):
    return {"seed": 0, "model": registry.resolve("model", model), "k": 8}


def _run(tr, te, feats):
    return registry.resolve("detector", cf.NAME)(tr, te, feats, _ctx())


def _day_signal(te, pr):
    """日ごとの休む ／ 持つ（全銘柄で同じことも確かめる）。"""
    g = pd.Series(pr).groupby(te["ts"].to_numpy())
    assert (g.nunique() == 1).all()
    return g.first().sort_index().to_numpy()


def test_new_names_registered_spelled_and_existing_untouched():
    assert (cf.WINDOW, cf.HORIZON, cf.TOP, cf.CHANGE, cf.SEEDS) == (60, 20, 0.20, 20, (0, 1, 2, 3, 4))    # 事前固定
    key = dict(鍵=cf.NAME, モデル=cf.LEARNER, 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    assert cf.NAME in registry.available("detector")
    assert names.trial_name(key) == "own.crowd-fwd20.logit.shared@50"
    for n in (cf.RULE, cf.WIRING, *cf.RANDOM.values()):
        assert n in registry.available("model") and names.method_slug(n) == names.learner_slug(n)
        assert not any(c in n for c in "|〔〕")
    # 既存の登録名・表記・層の並びは前のまま
    assert H3 in registry.available("detector") and cf.LEARNER in registry.available("model")
    assert names.method_slug(H3) == "h3-gate20" and names.learner_slug("Ridge") == "ridge"
    assert build.layer_order(["own"]) == ["own"]
    # 既存の検知器 H3 の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(400, 6)
    tr, te = _split(p)
    a, _ = registry.resolve("detector", H3)(tr, te, _feats(p), _ctx("Ridge"))
    b, _ = fwd.forward_gate(20, tr, te, _feats(p), _ctx("Ridge"))
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_three():
    exp = config.resolve_experiment("dev_crowding_forecast")
    assert exp["detectors"] == [cf.NAME] and exp["model"] == cf.LEARNER and exp["features_from"] == "own_2018"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 3             # レジストリの n_trials_planned
    assert set(exp["baselines"]) >= {cf.RULE, cf.WIRING, *cf.RANDOM.values()}


def test_concentration_definition_and_only_full_history_symbols():
    rng = np.random.default_rng(1)
    m = rng.normal(size=(60, 1))
    assert np.isclose(cf.concentration(np.hstack([m, 2 * m, 3 * m])), 1.0)            # 全部同じ動き ＝ 1
    z = rng.normal(size=(5000, 4))
    assert 0.25 <= cf.concentration(z) < 0.30                                         # ばらばら ＝ およそ 1 ÷ 銘柄数
    assert np.isnan(cf.concentration(z[:, :1]))
    p = _panel(300, 5)
    days = np.sort(p["ts"].unique())
    q = p[~((p["symbol"] == "S0") & (p["ts"] < days[150]))]                           # S0 は 150 日目から
    without = cf.day_inputs(p[p["symbol"] != "S0"])
    got, full = cf.day_inputs(q), cf.day_inputs(p)
    assert np.allclose(got.iloc[59:209, 0], without.iloc[59:209, 0])                  # 60 日分そろうまで入らない
    assert np.allclose(got.iloc[209:, [0, 2]], full.iloc[209:, [0, 2]])
    assert got.iloc[:59, 0].isna().all() and got.iloc[59:, 0].notna().all()


def test_target_stays_inside_the_given_split():
    p = _panel(200, 5)
    f = cf.forward_concentration(p)
    assert f.iloc[:59].isna().all() and f.iloc[59:-20].notna().all() and f.iloc[-20:].isna().all()       # パージ 20 営業日
    R = p.pivot(index="ts", columns="symbol", values="own_ret_1").to_numpy()
    assert np.isclose(f.iloc[100], np.linalg.eigvalsh(np.corrcoef(R[101:121], rowvar=False))[-1] / 5)     # 翌日〜20 日後


def test_contract_one_value_per_day():
    p = _panel()
    tr, te = _split(p)
    before = tr.copy()
    res = _run(tr, te, _feats(p))
    assert len(res) == 2                                                              # 出口% は返さない
    buy, doc = res
    assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
    day = _day_signal(te, buy)
    assert len(np.unique(day)) > 10
    assert doc["columns"] == cf.INPUTS and doc["学習に使った日"] <= doc["訓練の日"] - 59 - 20
    assert abs(doc["まとまる日の割合（訓練）"] - 0.2) < 0.02
    assert doc["休む日の割合（買い% ≤ 50）"] == round(float((day <= 50).mean()), 4)
    json.dumps(doc, ensure_ascii=False)                                               # 記録に書ける
    pd.testing.assert_frame_equal(tr, before)                                         # 渡されたテーブルを書き換えない
    assert np.array_equal(buy, _run(tr, te, _feats(p))[0])                            # 同じ入力なら同じ
    one = te[te["ts"] == te["ts"].min()].reset_index(drop=True)                       # 評価が 1 日だけでも動く
    assert np.allclose(_run(tr, one, _feats(p))[0], day[0])


def test_no_returns_label_and_no_lookahead():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    a, _ = _run(tr, te, feats)
    drop = ["y", "y_fwd_20"]
    assert np.array_equal(a, _run(tr.drop(columns=drop), te.drop(columns=drop), feats)[0])    # リターンのラベルは読まない
    days = np.sort(te["ts"].unique())
    late = (te["ts"] >= days[len(days) // 2]).to_numpy()
    te2 = te.copy()
    te2.loc[late, "own_ret_1"] = np.random.default_rng(9).normal(0, 0.05, int(late.sum()))
    b, _ = _run(tr, te2, feats)
    assert np.allclose(a[~late], b[~late], atol=1e-9) and not np.allclose(a[late], b[late])   # 後ろ半分を壊しても前半分は同じ


def test_baselines_rule_random_and_wiring():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    rule = _day_signal(te, registry.resolve("model", cf.RULE)(tr, te, feats, _ctx()))
    assert np.array_equal(rule < 0, cf.rule_rest(tr, te).to_numpy()) and set(np.unique(rule)) <= {-1.0, 1.0}
    rest = _day_signal(te, _run(tr, te, feats)[0]) <= 50
    for n in cf.RANDOM.values():
        fn = registry.resolve("model", n)
        pr = fn(tr, te, feats, _ctx())
        assert len(pr) == len(te) and set(np.unique(pr)) <= {-1.0, 1.0}
        assert (_day_signal(te, pr) < 0).sum() == rest.sum()                          # 休む日の数は CF1 と同じ
        assert np.array_equal(pr, fn(tr, te, feats, _ctx()))                          # 同じ入力なら同じ並び
    wiring = registry.resolve("model", cf.WIRING)
    assert (wiring(tr, te, feats, _ctx()) == 1.0).all()                               # 本番のテーブルでは常に持つ
    te2 = te.assign(LEAK_future_ret=te["y"])
    w = wiring(tr.assign(LEAK_future_ret=tr["y"]), te2, [*feats, cf.LEAK_RET], _ctx())
    assert np.array_equal(_day_signal(te, w) < 0, te.groupby("ts")["y"].mean().sort_index().to_numpy() < 0)


def test_leak_adds_the_true_concentration_and_auc_jumps():
    p = _panel()
    p["LEAK_future_ret"] = p["y"]
    tr, te = _split(p)
    _b, doc = _run(tr, te, _feats(p))
    assert doc["columns"] == [*cf.INPUTS, cf.LEAK_TRUE] and cf.LEAK_TRUE not in tr and cf.LEAK_TRUE not in te
    _b, plain = _run(tr, te, ["own_ret_1", "own_x0"])
    assert plain["columns"] == cf.INPUTS                                              # LEAK_ の列が無ければ足さない
    k = "AUC（評価・先20日の集中度）"
    assert doc[k] is not None and doc[k] > 0.9 and doc[k] > plain[k]


def test_other_learner_or_too_little_training_stops():
    p = _panel(300, 4)
    tr, te = _split(p)
    with pytest.raises(SystemExit):
        registry.resolve("detector", cf.NAME)(tr, te, _feats(p), _ctx("Ridge"))
    days = np.sort(tr["ts"].unique())
    with pytest.raises(SystemExit):
        _run(tr[tr["ts"] >= days[-120]], te, _feats(p))
