"""レジストリ `20261202-earnings-window-out`: 決算の推定日の前後だけ降りる規則の検知器 EW1（`ail/ideas/`）。

⚠ 見るもの: 無い config は 1 ビットも変わらない（既存の登録名・既存の検知器の出力・`layer_order`）／
   出力の契約（2 つ返す・行数・0 か 100）／ 定義どおり（推定日 ＝ 最後の提出 ＋ 直前 4 回の間隔の中央値・
   (a) 前営業日 ／ (b) 5 営業日前に降り、提出の翌営業日に戻る・時点の遅れ 1 日）／ 系列の無い会社は持つ ／
   規則は表の列を読まない（leak の列を変えても同じ）／ 学習器の登録は呼ばれたら止まる ／ 表記。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import names, registry
from ail.detectors import fwd
from ail.ideas import i20261202_earnings_window_out as idea
from cli import build

D = lambda s: np.datetime64(s, "D")  # noqa: E731


def _filings():
    # 間隔 91 ／ 91 ／ 91 ／ 92 日（中央値 91）。最後の提出 2020-01-30
    return np.array([D("2019-01-30"), D("2019-05-01"), D("2019-07-31"), D("2019-10-30"), D("2020-01-30")])


def test_estimates_definition():
    f = _filings()
    e = idea.estimates(f)
    assert np.isnat(e[0]) and np.isnat(e[1])
    assert e[2] == D("2019-05-01") + np.timedelta64(91, "D")       # 間隔 1 つ
    assert e[5] == D("2020-01-30") + np.timedelta64(91, "D")       # 直前 4 回（91, 91, 91, 92）の中央値 91
    g = np.array([D("2019-01-01"), D("2019-01-11"), D("2019-04-11"), D("2019-07-10"), D("2019-10-08"), D("2020-01-06")])
    # k = 6: 間隔は直前 4 回だけ（10 日の間隔は外れる）＝ 90, 90, 90, 90 → 中央値 90
    assert idea.estimates(g)[6] == D("2020-01-06") + np.timedelta64(90, "D")


def test_window_a_and_b():
    f = _filings()
    est = D("2020-01-30") + np.timedelta64(91, "D")                # 2020-04-30（木）
    days = np.arange(D("2020-04-20"), D("2020-05-08"))
    days = days[np.is_busday(days)]
    out_a, e = idea.window_out(days, f, idea.LEADS["a"])
    out_b, _ = idea.window_out(days, f, idea.LEADS["b"])
    assert (e == est).all()
    # (a) 前営業日（4/29）から降りたまま（次の提出が無い）
    assert not out_a[days < D("2020-04-29")].any() and out_a[days >= D("2020-04-29")].all()
    # (b) 5 営業日前（4/23）から
    assert not out_b[days < D("2020-04-23")].any() and out_b[days >= D("2020-04-23")].all()
    # 提出 2020-04-30 が加わると、時点の遅れ 1 日 ＝ 5/1 の足から戻る（4/30 の足はまだ窓の中）
    g = np.r_[f, D("2020-04-30")]
    out2, _ = idea.window_out(days, g, idea.LEADS["a"])
    assert out2[days == D("2020-04-30")].all()
    assert not out2[days >= D("2020-05-01")].any()


def test_few_filings_hold():
    days = np.arange(D("2020-01-01"), D("2020-03-01"))
    out, e = idea.window_out(days, np.array([D("2019-12-01")]), 1)
    assert not out.any() and np.isnat(e).all()
    out, _ = idea.window_out(days, np.array([], dtype="datetime64[D]"), 5)
    assert not out.any()


def _te():
    ts = pd.bdate_range("2020-04-01", "2020-05-29", tz="UTC")
    rows = [pd.DataFrame({"ts": ts, "symbol": s, "own_ret_1": np.linspace(-1, 1, len(ts)), "y": 0.001}) for s in ("AA", "BB")]
    return pd.concat(rows, ignore_index=True).sort_values(["ts", "symbol"]).reset_index(drop=True)


def test_rule_buy_contract_and_no_series_holds():
    te = _te()
    fil = {"AA": _filings()}
    buy, doc = idea.rule_buy(te, 1, 1, filings_of=lambda s: fil.get(s, np.array([], dtype="datetime64[D]")))
    assert len(buy) == len(te) and set(np.unique(buy)) <= {0.0, 100.0}
    assert (buy[te["symbol"].to_numpy() == "BB"] == 100.0).all()   # 系列が無い会社は持つ
    a = te["symbol"].to_numpy() == "AA"
    assert (buy[a] == 0.0).any() and doc["系列の無い会社"] == ["BB"] and doc["columns"] == []


def test_detector_contract_and_ignores_columns(monkeypatch):
    te = _te()
    tr = te.iloc[:0]
    monkeypatch.setattr(idea, "load_filings", lambda s: _filings() if s == "AA" else np.array([], dtype="datetime64[D]"))
    for tag, name in idea.NAMES.items():
        fn =registry.resolve("detector", name)
        out = fn(tr, te, ["own_ret_1"], {"seed": 0})
        assert len(out) == 2
        buy, doc = out
        assert len(buy) == len(te) and np.isin(buy, (0.0, 100.0)).all()
        te2 = te.copy()
        te2["own_ret_1"] = -te2["own_ret_1"]
        te2["LEAK_y"] = te2["y"]
        buy2, _ = fn(tr, te2, ["own_ret_1", "LEAK_y"], {"seed": 0})
        assert np.array_equal(buy, buy2)                              # 表の列を読まない ＝ leak でも同じ
    with pytest.raises(ValueError):
        registry.resolve("detector", idea.NAMES["a"])(tr, te, [], {"evt_lag_days": 0})


def test_learner_refuses():
    with pytest.raises(SystemExit):
        registry.resolve("model", idea.LEARNER)(None, None, None, {})


def test_existing_paths_are_unchanged():
    """⚠ 無い config は 1 ビットも変わらない: 登録するだけ・既存の登録名を上書きしない・既存の検知器の出力は前と同じ。"""
    old = {fwd.PICK_NAME, *fwd.EXTRA_NAMES, *fwd.CENTERED_NAMES, f"H1 先{fwd.WINDOW}日ゲート（全列・学習）"}
    avail = set(registry.available("detector"))
    assert set(idea.NAMES.values()) <= avail and not (set(idea.NAMES.values()) & old) and old <= avail
    assert "Ridge" in registry.available("model") and idea.LEARNER != "Ridge"
    assert build.layer_order(["own"]) == ["own"]
    assert build.layer_order(["own", "evt"]) == ["own", "evt"]
    # 既存の検知器・学習器・層は、もとのモジュールの関数のまま（このモジュールは上書きしていない）
    assert registry.resolve("detector", fwd.centered_name_of("H1", 10)).__module__.startswith("ail.detectors")
    assert registry.resolve("model", "Ridge").__module__.startswith("ail.models")
    assert registry.resolve("feature", "evt").__module__ == "ail.ideas.i20261108_evt_layer"
    for n in idea.NAMES.values():
        assert registry.resolve("detector", n).__module__ == idea.__name__
    assert names.table()["method"]["H3 先20日ゲート（全列・学習・銘柄別土台差）"] == "h3-gate20-centered-sym"   # 既存の行は触っていない
    assert names.learner_slug("Ridge") == "ridge" and names.learner_slug("ロジスティック回帰") == "logit"


def test_spelling_registered():
    assert names.method_slug(idea.NAMES["a"]) == "earn-window-out-a"
    assert names.method_slug(idea.NAMES["b"]) == "earn-window-out-b"
    assert names.learner_slug(idea.LEARNER) == "rule"
