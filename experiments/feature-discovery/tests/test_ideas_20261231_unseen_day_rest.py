"""レジストリ `20261231-unseen-day-rest`（2026-12-31 のステージ 2）: 市場全体の姿が訓練のどの日からも遠い日に休む UD1 2 本 ＋ 基準線 3 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存のゲートの出力）／ 出力の契約（行数・0 ／ 100・同じ日は全銘柄同じ）／
   成分は手計算と同じ ／ 近傍は前後 20 営業日を外す ／ 線は訓練の上側 5% ／ 未来とラベルを読まない ／ 基準線は同じ日数 ／ leak の列で跳ねる。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261231_unseen_day_rest as ud

H1C = "H1 先10日ゲート（全列・学習・土台差）"
N_DAYS, CUT, BURST = 520, 360, range(440, 450)          # 評価は CUT から。BURST ＝ 評価の中の荒れた 10 日
DAYS = pd.date_range("2018-01-31", periods=N_DAYS, freq="B", tz="UTC")
FEATS = [ud.RET, ud.VOL, ud.VRATIO]


def _panel(n_sym=10, seed=0, leak=False):
    rng = np.random.default_rng(seed)
    n = N_DAYS + 40                                       # 頭の 40 日は観測期間のためだけ（後で落とす）
    scale = np.ones(n)
    scale[[40 + b for b in BURST]] = 10.0
    fac = rng.normal(0, 0.006, n) * scale
    rows = []
    for j in range(n_sym):
        r = pd.Series(fac + rng.normal(0, 0.01, n) * scale)
        lc = r.cumsum()
        v = pd.Series(np.exp(rng.normal(0, 0.2, n)) * scale)
        df = pd.DataFrame({"symbol": f"S{j}", "close": 50.0 * np.exp(lc), ud.RET: r, ud.VOL: r.rolling(20).std(),
                           ud.VRATIO: v / v.rolling(20).mean(), "y": r.shift(-1), "y_fwd_10": lc.shift(-10) - lc}).iloc[40:]
        df.insert(1, "ts", DAYS)
        if leak:
            df[ud.LEAK_RET] = df["y"]
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).reset_index(drop=True)


def _split(p):
    return p[p["ts"] < DAYS[CUT - 1]].reset_index(drop=True), p[p["ts"] >= DAYS[CUT]].reset_index(drop=True)


def _ctx(model="Ridge"):
    return {"seed": 0, "model": registry.resolve("model", model), "k": 8, "fwd_columns": "own"}


def _run(kind, tr, te, feats=FEATS):
    # ⚠ 学習器は「呼ばれたら止まる」もの ＝ 呼んでいないことも同時に確かめる
    return registry.resolve("detector", ud.NAMES[kind])(tr, te, feats, _ctx("規則（学習なし）"))


def test_new_names_registered_spelled_and_existing_untouched():
    assert (ud.WINDOW, ud.TOP, ud.K, ud.GAP) == (60, 0.05, 10, 20) and len(ud.COMPONENTS) == 6      # 事前固定
    key = dict(鍵="", モデル="規則（学習なし）", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for kind, name in ud.NAMES.items():
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own.unseen-{kind}.rule.shared@50"
    base = {ud.VOL_LINE: "rest-highvol-line", **{n: f"rest-highvol-as-unseen-{k}" for k, n in ud.VOL_MATCHED.items()}}
    for name, slug in base.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == slug
    # 既存の登録名・表記・出力は、このモジュールを読んでも 1 ビットも変わらない
    assert names.method_slug(H1C) == "h1-gate10-centered" and names.learner_slug("規則（学習なし）") == "rule"
    tr, te = _split(_panel())
    a, _ = registry.resolve("detector", H1C)(tr, te, FEATS, _ctx())
    b, _ = fwd.forward_gate(10, tr, te, FEATS, _ctx(), center=True)
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_two():
    exp = config.resolve_experiment("dev_unseen_day")
    assert exp["detectors"] == list(ud.NAMES.values()) and exp["features_from"] == "own_2018"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 2             # レジストリの n_trials_planned
    assert {ud.VOL_LINE, *ud.VOL_MATCHED.values()} <= set(exp["baselines"])


@pytest.mark.parametrize("kind", ["knn", "cov"])
def test_contract_and_rests_on_the_unseen_days(kind):
    tr, te = _split(_panel())
    res = _run(kind, tr, te)
    assert len(res) == 2                                                              # 出口% は返さない
    buy, doc = res
    assert len(buy) == len(te) and set(np.unique(buy)) == {0.0, 100.0}
    day = pd.Series(buy).groupby(te["ts"]).agg(["min", "max"])
    assert (day["min"] == day["max"]).all()                                           # 同じ日は全銘柄同じ
    rest = day["min"] == 0.0
    burst = rest.index.isin(DAYS[list(BURST)])
    before = rest.index < DAYS[BURST[0]]
    assert burst.sum() == 10 and rest[burst].all() and rest[before].mean() < 1.0
    assert doc["columns"] == ud.COMPONENTS and doc["成分が欠けた評価の日"] == 0
    assert 0.04 <= doc["遠い日の割合（訓練）"] <= 0.06                                    # 線 ＝ 訓練の上側 5%
    assert doc["休む日"] == int(rest.sum()) == sum(doc["月ごとの休む日"].values()) and 1 <= doc["休む日のかたまりの数"] <= doc["休む日"]
    json.dumps(doc, ensure_ascii=False)                                               # 記録に書ける
    # 行の順を変えても、同じ行には同じ値
    order = np.random.default_rng(1).permutation(len(te))
    assert np.array_equal(_run(kind, tr, te.iloc[order].reset_index(drop=True))[0], buy[order])


def test_components_match_hand_calculation():
    p = _panel(n_sym=5)
    s = ud.day_state(p)
    d = DAYS[200]
    today = p[p["ts"] == d]
    row = s.loc[d.tz_localize(None)]
    r = today[ud.RET].to_numpy()
    assert row["リターンの平均"] == pytest.approx(r.mean()) and row["リターンのばらつき"] == pytest.approx(r.std())
    assert row["上昇銘柄の割合"] == pytest.approx((r > 0).mean())
    assert row["出来高の偏り"] == pytest.approx(np.median(np.log(today[ud.VRATIO].to_numpy())))
    W = p.pivot(index="ts", columns="symbol", values=ud.RET)
    c = np.corrcoef(W.iloc[141:201].to_numpy(), rowvar=False)
    assert row["平均相関"] == pytest.approx(c[np.triu_indices(5, 1)].mean())
    level = W.mean(axis=1).cumsum()
    assert row["直近の下げ幅"] == pytest.approx(level.iloc[200] - level.iloc[141:201].max()) and row["直近の下げ幅"] <= 0
    assert s.iloc[: ud.WINDOW - 1].isna().any(axis=1).all() and s.iloc[ud.WINDOW - 1:].notna().all().all()


def test_neighbours_skip_the_days_around():
    Z = np.random.default_rng(0).normal(size=(120, 6))
    pos = np.arange(120)
    got = ud.knn_distance(Z, pos, Z, pos)
    for t in (0, 60, 119):
        far = [float(np.linalg.norm(Z[t] - Z[u])) for u in range(120) if abs(u - t) > ud.GAP]
        assert got[t] == pytest.approx(np.mean(sorted(far)[: ud.K]))


@pytest.mark.parametrize("kind", ["knn", "cov"])
def test_no_future_and_no_labels(kind):
    tr, te = _split(_panel())
    a, _ = _run(kind, tr, te)
    drop = ["y", "y_fwd_10", "close"]
    assert np.array_equal(a, _run(kind, tr.drop(columns=drop), te.drop(columns=drop))[0])
    cut = DAYS[430]                                                                   # この日から後を壊しても、前の答えは同じ
    broken = te.copy()
    late = broken["ts"] >= cut
    broken.loc[late, FEATS] = broken.loc[late, FEATS].to_numpy() * 25.0
    b, _ = _run(kind, tr, broken)
    early = (te["ts"] < cut).to_numpy()
    assert np.array_equal(a[early], b[early])


def test_short_training_stops():
    tr, te = _split(_panel())
    with pytest.raises(SystemExit):
        _run("knn", tr[tr["ts"] < DAYS[120]], te)


def test_volatility_baselines():
    tr, te = _split(_panel())
    ts = te["ts"]
    vol = te.groupby("ts")[ud.VOL].mean()
    line = tr.groupby("ts")[ud.VOL].mean().quantile(0.95)
    out = np.asarray(registry.resolve("model", ud.VOL_LINE)(tr, te, FEATS, _ctx()))
    assert np.array_equal(out < 0, (ts.map(vol) > line).to_numpy())
    for kind, name in ud.VOL_MATCHED.items():
        out = np.asarray(registry.resolve("model", name)(tr, te, FEATS, _ctx()))
        assert len(out) == len(te) and set(np.unique(out)) <= {-1.0, 1.0}
        rest = pd.Series(out < 0).groupby(ts).first()
        assert int(rest.sum()) == _run(kind, tr, te)[1]["休む日"]                        # UD1 と同じ日数
        assert vol[rest].min() >= vol[~rest].max()                                    # 大きい順


def test_leak_rests_on_the_worst_days():
    tr, te = _split(_panel(leak=True))
    feats = [*FEATS, ud.LEAK_RET]
    a, doc = _run("knn", tr, te, feats)
    b, _ = _run("cov", tr, te, feats)
    assert np.array_equal(a, b) and "配線の確かめ" in doc and ud.LEAK_COMPONENT in doc["columns"]
    mkt = te.groupby("ts")["y"].mean()
    rest = pd.Series(a == 0.0).groupby(te["ts"]).first()
    assert 0 < rest.sum() < len(rest) and mkt[rest].max() < mkt[~rest].min()             # 翌日の市場が悪い日だけを休む
