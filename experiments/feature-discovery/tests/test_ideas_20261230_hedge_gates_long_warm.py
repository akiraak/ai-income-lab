"""レジストリ `20261230-hedge-gates-long-warm`（2026-12-30 のステージ 2）: HG1 の重みを長いテーブルに当てる HG2（始め方 2 種類）＋ 基準線 7 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の HG1 と土台差のゲートの出力）／ 先 W 日のラベルは訓練分割の終値だけ ／
   現金から始める側は HG1 と同じ ／ 初日から持つ側の違いは最初の行だけ ／ 重みを動かさない「初日から持つ」側は B&H と同じ売買 ／
   長いテーブルの行の並び（銘柄ごと・上場日がばらばら）でも未来を読まない ／ 上乗せの内訳の合計がシミュレーターと同じ ／ leak の列が通る。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.detectors import fwd
from ail.ideas import i20261208_expert_trust_online as hg
from ail.ideas import i20261230_hedge_gates_long_warm as lw
from ail.validation.simulate import portfolio_daily, simulate

H1C = "H1 先10日ゲート（全列・学習・土台差）"
LATE = {6: 100, 7: 430}          # 銘柄の番号 → 最初の日（7 番は評価期間の途中から）


def _panel(n_days=600, n_sym=8, seed=0):
    """長いテーブルと同じ並び（銘柄ごとに日付順）・同じラベル（先 20 日だけ）。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2019-01-01", periods=n_days, freq="B", tz="UTC")
    rows = []
    for j in range(n_sym):
        x0, e = np.zeros(n_days), rng.normal(size=n_days)
        for i in range(1, n_days):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        r = rng.normal(0, 0.01, n_days)
        r[1:] += 0.002 * x0[:-1]
        s = pd.Series(np.cumsum(r))
        df = pd.DataFrame({"symbol": f"S{j}", "ts": ts, "close": 50.0 * np.exp(s), "own_ret_1": r, "own_x0": x0,
                           "own_x1": rng.normal(size=n_days), "own_trend200_dist": rng.normal(size=n_days),
                           "y": s.shift(-1) - s, "y_fwd_20": s.shift(-20) - s})
        rows.append(df.iloc[LATE.get(j, 0):])
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).reset_index(drop=True)


def _split(p, frac=0.6, gap_days=60):
    days = pd.Index(p["ts"].unique()).sort_values()
    cut = days[int(len(days) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=gap_days)], p[p["ts"] >= cut].reset_index(drop=True)   # ⚠ 訓練の添字は付け直さない


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 8, "fwd_columns": "own"}


def _run(name, tr, te, feats):
    return registry.resolve("detector", name)(tr, te, feats, _ctx())


def _base(name, tr, te, feats):
    return registry.resolve("model", name)(tr, te, feats, _ctx())


def _by_symbol(te):
    return {s: np.flatnonzero((te["symbol"] == s).to_numpy()) for s in te["symbol"].unique()}


def test_new_names_registered_spelled_and_existing_untouched():
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own trend", 層="adjusted", 期間="1995-08-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通", 較正="std", 閾値="50")
    for start, name in lw.NAMES.items():
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own-trend.hedge-gates-mkt-{start}.ridge.shared~p1995-08-31@50"
    slugs = {**{n: f"hedge-gates-fixed-{k}" for k, n in lw.FIXED.items()}, **{n: f"rand-hedge-gates-mkt-warm-s{s}" for s, n in lw.SHUFFLED.items()}}
    assert len(slugs) == 7
    for name, slug in slugs.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == slug
    # 既存の登録名と表記は前のまま
    assert names.method_slug(hg.NAMES["mkt"]) == "hedge-gates-mkt" and names.method_slug(hg.NAMES["sym"]) == "hedge-gates-sym"
    assert names.method_slug(hg.FIXED_NAME) == "hedge-gates-fixed" and names.method_slug(H1C) == "h1-gate10-centered"
    # 既存の検知器の出力は、このモジュールを読んでも 1 ビットも変わらない（登録を上書きしていない）
    p = _panel(400, 6)
    tr, te = _split(p)
    tr = lw.with_labels(tr)
    a, _ = _run(H1C, tr, te, _feats(p))
    b, _ = fwd.forward_gate(10, tr, te, _feats(p), _ctx(), center=True)
    assert np.array_equal(a, b)
    for unit, name in hg.NAMES.items():
        assert np.array_equal(_run(name, tr, te, _feats(p))[0], hg.detect(unit, tr, te, _feats(p), _ctx())[0])


def test_config_resolves_and_counts_six():
    exp = config.resolve_experiment("dev_hedge_gates_long_warm")
    assert exp["detectors"] == list(lw.NAMES.values()) and exp["model"] == "Ridge" and exp["features_from"] == "trend_scales_1995"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 6             # レジストリの n_trials_planned
    assert set(exp["baselines"]) >= {*lw.FIXED.values(), *lw.SHUFFLED.values()}
    assert exp["cost_bp"] == hg.COST_BP and exp["horizon_min"] / 1440.0 > 1.5 * max(hg.WINDOWS)      # パージが先 40 営業日を覆う


def test_labels_come_from_the_training_close_only():
    p = _panel(200, 3)
    tr, _ = _split(p)
    before = tr.copy()
    out = lw.with_labels(tr)
    pd.testing.assert_frame_equal(tr, before)                                         # 渡されたテーブルを書き換えない
    assert out.index.equals(tr.index)
    for s, g in out.groupby("symbol"):
        lc = np.log(g["close"].to_numpy())
        for w in hg.WINDOWS:
            v = g[f"y_fwd_{w}"].to_numpy()
            assert np.isnan(v[-w:]).all() and np.allclose(v[:-w], lc[w:] - lc[:-w], atol=1e-12)
        assert np.allclose(g["y_fwd_20"].to_numpy()[:-20], tr.loc[g.index, "y_fwd_20"].to_numpy()[:-20], atol=1e-9)   # テーブルのラベルと同じ
    mixed = tr.sample(frac=1.0, random_state=0)                                       # 行の並びに依らない
    again = lw.with_labels(mixed).loc[tr.index]
    for w in hg.WINDOWS:
        assert np.allclose(again[f"y_fwd_{w}"], out[f"y_fwd_{w}"], atol=1e-12, equal_nan=True)
    with pytest.raises(SystemExit):
        lw.with_labels(tr.drop(columns=["close"]))


def test_cash_equals_hg1_and_warm_differs_only_on_the_first_row():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    cash, warm = _run(lw.NAMES["cash"], tr, te, feats)[0], _run(lw.NAMES["warm"], tr, te, feats)[0]
    assert np.array_equal(cash, _run(hg.NAMES["mkt"], lw.with_labels(tr), te, feats)[0])
    first = np.zeros(len(te), dtype=bool)
    for idx in _by_symbol(te).values():
        first[idx[0]] = True                                                          # 途中から上場した銘柄も、その銘柄の最初の行
    assert first.sum() == 8 and (warm[first] == 100.0).all() and np.array_equal(warm[~first], cash[~first])


def test_contract_and_no_lookahead_in_the_long_table_order():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    pos = hg.Layout(te).pos
    late = pos >= 100
    te_y = te.copy()
    te_y.loc[late, "y"] = -te_y.loc[late, "y"] - 0.05
    te_x = te.copy()
    te_x.loc[late, ["own_x0", "own_x1"]] = 9.0
    for name in lw.NAMES.values():
        res = _run(name, tr, te, feats)
        assert len(res) == 2                                                          # 出口% は返さない
        buy, doc = res
        assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
        assert doc["columns"] == ["own_ret_1", "own_x0", "own_x1"]                    # own_trend* は見ない
        json.dumps(doc, ensure_ascii=False)                                           # 記録に書ける
        assert np.array_equal(buy, _run(name, tr, te, feats)[0])                      # 同じ入力なら同じ
        assert np.array_equal(buy, _run(name, tr.drop(columns=["y_fwd_20"]), te.drop(columns=["y_fwd_20", "close"]), feats)[0])   # 評価の終値とラベルは読まない
        assert np.array_equal(buy[pos < 102], _run(name, tr, te_y, feats)[0][pos < 102])      # 日 100 の y は 101 に確定 ＝ 102 から使う
        assert np.allclose(buy[~late], _run(name, tr, te_x, feats)[0][~late], atol=1e-9)      # 後ろの列を壊しても前は同じ


def test_fixed_weights_warm_trades_exactly_like_buy_and_hold():
    p = _panel()
    tr, te = _split(p)
    feats, y = _feats(p), te["y"].to_numpy()
    warm, cash = _base(lw.FIXED["warm"], tr, te, feats), _base(lw.FIXED["cash"], tr, te, feats)
    assert (warm == 1.0).all()
    for idx in _by_symbol(te).values():
        assert (np.diff(cash[idx]) >= 0).all()                                        # 現金から始めた側も 1 度買ったら降りない
        for th in hg.THETAS:
            a = simulate(np.where(warm[idx] > 0, 100.0, 0.0), y[idx], float(th), hg.COST_BP)
            b = simulate(np.full(len(idx), 100.0), y[idx], float(th), hg.COST_BP)
            assert np.array_equal(a["net_bp"], b["net_bp"]) and a["trades"] == 1


def test_excess_parts_add_up_to_the_simulator():
    p = _panel(500)
    _, te = _split(p)
    lay, y = hg.Layout(te), te["y"].to_numpy()
    buy = np.random.default_rng(2).choice([0.0, 30.0, 42.0, 50.0, 53.0, 57.0, 80.0], len(te))
    for start in lw.STARTS:
        b = lw.begin(start, buy, lay)
        parts = lw.start_diagnostics(te, b, lay)["上乗せの内訳（対 初日から持ち続ける）"]
        for th in hg.THETAS:
            mine, hold = {}, {}
            for s, idx in _by_symbol(te).items():
                stamp = te["ts"].iloc[idx].to_numpy()
                mine[s] = pd.Series(simulate(b[idx], y[idx], float(th), hg.COST_BP)["net_bp"], index=stamp)
                hold[s] = pd.Series(simulate(np.full(len(idx), 100.0), y[idx], float(th), hg.COST_BP)["net_bp"], index=stamp)
            want = float(portfolio_daily(mine).sum() - portfolio_daily(hold).sum())
            got = parts[str(th)]
            assert got["合計bp"] == pytest.approx(want, abs=0.02)
            assert got["最初に買う日までbp"] + got["その後bp"] == pytest.approx(got["合計bp"], abs=0.02)
            if start == "warm":
                assert got["最初に買う日までbp"] == 0.0                               # 初日から持つ ＝ 遅れの分は無い


def test_rest_spans_list_the_days_out():
    ts = pd.date_range("2024-01-01", periods=10, freq="B")
    te = pd.DataFrame([{"symbol": s, "ts": t} for s in ("A", "B") for t in ts])
    lay = hg.Layout(te)
    h = np.tile([0, 0, 1, 1, 1, 0, 0, 0, 1, 1], 2).astype(float)
    y = np.tile(np.arange(10) * 1e-4, 2)
    spans = lw.rest_spans(h, y, lay, pd.Index(ts))
    assert [(s["開始"], s["日数"], s["評価の初日から"]) for s in spans] == [(str(ts[0].date()), 2, True), (str(ts[5].date()), 3, False)]
    assert spans[1]["全銘柄の平均リターンbp/日"] == pytest.approx(6.0) and spans[1]["合計bp"] == pytest.approx(18.0)
    assert lw.rest_spans(np.ones(20), y, lay, pd.Index(ts)) == []


def test_shuffled_baselines_contract():
    p = _panel()
    tr, te = _split(p)
    feats = _feats(p)
    for s in (0, 1):
        v = _base(lw.SHUFFLED[s], tr, te, feats)
        assert len(v) == len(te) and set(np.unique(v)) <= {-1.0, 1.0}
        assert all(v[idx[0]] == 1.0 for idx in _by_symbol(te).values())               # 初日から持つ
        assert np.array_equal(v, _base(lw.SHUFFLED[s], tr, te, feats))


def test_leak_column_passes_through_and_jumps():
    p = _panel()
    p["LEAK_fwd_20"] = p["y_fwd_20"].fillna(0.0)
    tr, te = _split(p)
    H, docs = hg.experts(lw.with_labels(tr), te, _feats(p), _ctx())
    assert all("LEAK_fwd_20" in d["columns"] for d in docs.values())
    y = te["y_fwd_20"].to_numpy()
    ok = np.isfinite(y)
    i = 1 + hg.WINDOWS.index(20)
    assert H[ok & (y > 0), i].mean() > H[ok & (y < 0), i].mean() + 0.5
