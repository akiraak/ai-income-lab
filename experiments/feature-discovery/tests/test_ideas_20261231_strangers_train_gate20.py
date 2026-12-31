"""レジストリ `20261231-strangers-train-gate20`（2026-12-31 のステージ 2）: 学ぶ銘柄だけを替えた先 20 日ゲート SG1 2 本 ＋ 基準線 10 本。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・表記・既存の H3 の出力）／ 識別項目の表記がレジストリの key_shape と同じ ／
   学び方が既存の土台差のゲートと同じ ／ 出力の契約（行数・0〜100）／ strangers は 63 本の訓練の行に依らない ／ よその行はラベルの確定日で切る ／
   評価のラベルを見ない ／ 基準線は行数だけをそろえる ／ leak 対照はよその leak のテーブルを読んで跳ねる。
⚠ 本物のテーブルは読まない（`store.DATA` を一時ディレクトリに向ける）。
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import config, names, registry
from ail.data import store
from ail.detectors import fwd
from ail.ideas import i20261231_strangers_train_gate20 as sg

H3 = "H3 先20日ゲート（全列・学習）"
H3C = "H3 先20日ゲート（全列・学習・土台差）"
DAYS = pd.date_range("2018-01-31", periods=900, freq="B", tz="UTC")


def _panel(prefix, n_symbols, slope=1.0, seed=0, start=0, trend=False, leak=False):
    """own_x0 が先のリターンを動かす（slope の符号で向きが決まる）。"""
    rng = np.random.default_rng(seed)
    ts = DAYS[start:]
    n = len(ts)
    fac = rng.normal(0, 0.003, n)
    rows = []
    for j in range(n_symbols):
        x0, e = np.zeros(n), rng.normal(size=n)
        for i in range(1, n):
            x0[i] = 0.95 * x0[i - 1] + e[i]
        r = fac + rng.normal(0, 0.02, n)
        r[1:] += 0.004 * slope * x0[:-1]
        lc = pd.Series(np.cumsum(r))
        df = pd.DataFrame({"symbol": f"{prefix}{j}", "ts": ts, "close": 50.0 * np.exp(lc), "own_ret_1": r, "own_x0": x0,
                           "own_x1": rng.normal(size=n)})
        if trend:
            df["own_trend20_dist"] = rng.normal(size=n)
        df["y"] = lc.shift(-1) - lc
        if leak:
            df["LEAK_future_ret"] = df["y"]
        rows.append(df)
    return pd.concat(rows, ignore_index=True).dropna(subset=["y"]).reset_index(drop=True)


def _write(root, frames, leak=False):
    for name, df in zip(sg.TABLES, frames):
        d = root / "features" / (name + ("_leak" if leak else ""))
        d.mkdir(parents=True, exist_ok=True)
        df.to_parquet(d / "d.parquet", index=False)
    sg._read.cache_clear()


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", str(tmp_path))
    sg._read.cache_clear()
    yield tmp_path
    sg._read.cache_clear()


def _others(slope=1.0, leak=False):
    return [_panel("M", 6, slope, seed=11, start=100, leak=leak), _panel("S", 6, slope, seed=12, start=100, leak=leak)]


def _split(p, frac=0.7):
    p = p.sort_values("ts", kind="stable").reset_index(drop=True)
    cut = DAYS[int(len(DAYS) * frac)]
    return p[p["ts"] < cut - pd.Timedelta(days=1)], p[p["ts"] >= cut].reset_index(drop=True)


def _feats(p):
    return [c for c in p.columns if c.startswith(("own_", "LEAK_"))]


def _ctx():
    return {"seed": 0, "model": registry.resolve("model", "Ridge"), "k": 16, "fwd_columns": "own"}


def _run(name, tr, te, feats):
    return registry.resolve("detector", name)(tr, te, feats, _ctx())


def test_new_names_registered_spelled_and_existing_untouched(data):
    assert sg.W == 20 and sg.TABLES == ("midcap_own", "small_own") and sg.SEEDS == (0, 1, 2, 3, 4) and sg.BLOCK == 63   # 事前固定
    key = dict(鍵="", モデル="Ridge", 粒度="日足", 地平="1 本（1 日）", 特徴量の層="own", 層="adjusted", 期間="2018-01-31",
               銘柄="63", 検証方式="閾値売買", 形式="共通",較正="std", 閾値="50")
    for kind, name in sg.NAMES.items():
        assert name in registry.available("detector")
        assert names.trial_name({**key, "鍵": name}) == f"own.gate20c-{kind}.ridge.shared@50"     # レジストリの key_shape
    for (kind, s), name in sg.BASELINES.items():
        assert name in registry.available("model")
        assert names.method_slug(name) == names.learner_slug(name) == f"rand-gate20c-{kind}-s{s}"
    # 既存の登録名と表記は前のまま
    for n in (H3, H3C, "T3 QUANT（60日窓）"):
        assert n in registry.available("detector")
    for n in ("Ridge", "LightGBM", "常に上（ドリフト）", "直前リターンの符号"):
        assert n in registry.available("model")
    assert names.trial_name({**key, "鍵": H3C}) == "own.h3-gate20-centered.ridge.shared@50"
    assert names.trial_name({**key, "鍵": "全部使う（基準）"}) == "own.all.ridge.shared@50"
    # 既存の H3（土台差）の出力は変わらず、よそのテーブルも読まない（一時ディレクトリは空）
    p = _panel("H", 8, trend=True)
    p["y_fwd_20"] = np.log(p["close"]).groupby(p["symbol"]).shift(-20) - np.log(p["close"])
    tr, te = _split(p)
    a, _ = _run(H3C, tr, te, _feats(p))
    b, _ = fwd.forward_gate(20, tr, te, _feats(p), _ctx(), center=True)
    assert np.array_equal(a, b)


def test_config_resolves_and_counts_six():
    exp = config.resolve_experiment("dev_strangers_train")
    assert exp["detectors"] == list(sg.NAMES.values()) and exp["model"] == "Ridge" and exp["features_from"] == "own_2018"
    assert len(exp["detectors"]) * len(exp["trading"]["thresholds"]) == 6             # レジストリの n_trials_planned
    assert set(sg.BASELINES.values()) <= set(exp["baselines"])


def test_learning_is_the_existing_centered_gate():
    """63 本の行だけを渡せば、既存の H3（土台差）と同じ答え ＝ 違いは学ぶ行だけ。"""
    p = _panel("H", 8, trend=True)
    tr, te = _split(p)
    cols = sg.input_columns(_feats(p))
    assert cols == ["own_ret_1", "own_x0", "own_x1"]                                  # own_trend* は見ない
    home = sg.labelled(tr, cols)
    home = home[home[sg.TARGET].notna()].reset_index(drop=True)
    lc = np.log(tr["close"])
    old = tr.assign(y_fwd_20=lc.groupby(tr["symbol"]).shift(-20) - lc).sort_values(["ts", "symbol"], kind="stable")
    a, da = sg.gate(home, te, cols, _ctx())
    b, db = fwd.forward_gate(20, old, te, _feats(p), _ctx(), center=True)
    assert np.allclose(a, b, atol=1e-7) and da["訓練の行"] == db["訓練の行"] and da["土台"] == db["土台"]


def test_contract_and_direction_follows_the_learning_symbols(data):
    p = _panel("H", 8, trend=True)
    tr, te = _split(p)
    _write(data, _others(1.0))
    n = {}
    for kind, name in sg.NAMES.items():
        res = _run(name, tr, te, _feats(p))
        assert len(res) == 2                                                          # 出口% は返さない
        buy, doc = res
        assert len(buy) == len(te) and np.isfinite(buy).all() and (buy >= 0).all() and (buy <= 100).all()
        assert doc["columns"] == ["own_ret_1", "own_x0", "own_x1"] and doc["中心化"] is True
        n[kind] = doc["訓練の行"]
        c = doc["63本だけのゲートとの比べ"]
        assert c["買い%の相関"] > 0.7 and 0 <= c["係数の符号の一致"] <= c["列の数"] == 3
        json.dumps(doc, ensure_ascii=False)                                           # 記録に書ける
        assert np.array_equal(buy, _run(name, tr, te, _feats(p))[0])                  # 同じ入力なら同じ
        assert doc["学ぶ銘柄の数"] == {"strangers": 12, "allpool": 20}[kind]
    assert n["allpool"] == n["strangers"] + doc["63本の訓練の行"]
    # よその銘柄の関係が逆向きなら、よその銘柄だけで学んだ買い% は 63 本だけのゲートと逆を向く
    _write(data, _others(-1.0))
    _, doc = _run(sg.NAMES["strangers"], tr, te, _feats(p))
    assert doc["63本だけのゲートとの比べ"]["買い%の相関"] < -0.5


def test_strangers_never_use_home_rows_and_no_evaluation_labels(data):
    p = _panel("H", 8)
    tr, te = _split(p)
    _write(data, _others())
    broken = tr.copy()
    broken["own_x0"] = broken["own_x0"].to_numpy()[::-1] * 7.0
    broken["close"] = broken["close"].to_numpy()[::-1]
    a, _ = _run(sg.NAMES["strangers"], tr, te, _feats(p))
    assert np.array_equal(a, _run(sg.NAMES["strangers"], broken, te, _feats(p))[0])
    for name in sg.NAMES.values():
        a, _ = _run(name, tr, te, _feats(p))
        assert np.array_equal(a, _run(name, tr, te.drop(columns=["y", "close"]), _feats(p))[0])


def test_foreign_rows_are_cut_by_label_end(data):
    p = _panel("H", 8)
    tr, te = _split(p)
    first = te["ts"].min()
    others = _others()
    _write(data, others)
    rows = sg.foreign(["own_x0"], sg._naive(te["ts"]).min())
    naive_first = first.tz_localize(None)
    assert (rows["label_end"] < naive_first).all()
    days = DAYS.tz_localize(None)
    assert rows["ts"].max() == days[days.get_loc(naive_first) - 1 - sg.W]             # ちょうど 20 本前まで（1 本も余計に捨てない）
    before = {k: _run(name, tr, te, _feats(p))[0] for k, name in sg.NAMES.items()}
    # 評価の初日から後のよその値を壊しても、答えは同じ
    for df in others:
        late = df["ts"] >= first
        df.loc[late, ["own_ret_1", "own_x0", "own_x1"]] = 99.0
        df.loc[late, "close"] = 1.0
    _write(data, others)
    for k, name in sg.NAMES.items():
        assert np.array_equal(before[k], _run(name, tr, te, _feats(p))[0])


def test_stops_on_missing_table_or_overlapping_symbols(data):
    p = _panel("H", 8)
    tr, te = _split(p)
    with pytest.raises(SystemExit):                                                   # テーブルが無い
        _run(sg.NAMES["strangers"], tr, te, _feats(p))
    _write(data, [_panel("H", 3, seed=5, start=100), _panel("S", 3, seed=6, start=100)])
    with pytest.raises(SystemExit):                                                   # 評価する銘柄がよそに居る
        _run(sg.NAMES["strangers"], tr, te, _feats(p))
    same = _panel("M", 3, seed=5, start=100)
    _write(data, [same, same])
    with pytest.raises(SystemExit):                                                   # 2 つのテーブルに同じ銘柄
        _run(sg.NAMES["strangers"], tr, te, _feats(p))


def test_resampled_baseline_matches_row_count_with_home_rows_only(data):
    p = _panel("H", 8)
    tr, te = _split(p)
    _write(data, _others())
    learn, home = sg.learning_rows("allpool", tr, te, ["own_x0"])
    for n_rows in (len(learn), len(home) // 2):
        r = sg.resample(home, n_rows, 0)
        assert len(r) == n_rows and set(r["symbol"]) <= set(home["symbol"]) and r["ts"].is_monotonic_increasing
    assert sg.resample(home, 3000, 1).equals(sg.resample(home, 3000, 1))
    assert not sg.resample(home, 3000, 1).equals(sg.resample(home, 3000, 2))
    for kind in sg.NAMES:
        fn = registry.resolve("model", sg.BASELINES[(kind, 0)])
        a = np.asarray(fn(tr, te, _feats(p), _ctx()), dtype=float)
        assert len(a) == len(te) and np.isfinite(a).all() and (np.abs(a) <= 50).all()


def test_leak_reads_leak_tables_and_jumps(data):
    p = _panel("H", 8, slope=0.0, leak=True)
    tr, te = _split(p)
    _write(data, _others(0.0))                                                        # 本番のテーブルだけでは足りない
    with pytest.raises(SystemExit):
        _run(sg.NAMES["strangers"], tr, te, _feats(p))
    _write(data, _others(0.0, leak=True), leak=True)
    y = te["y"].to_numpy()
    for name in sg.NAMES.values():
        buy, doc = _run(name, tr, te, _feats(p))
        assert "LEAK_future_ret" in doc["columns"]
        assert buy[y > 0].mean() > buy[y < 0].mean() + 3.0
