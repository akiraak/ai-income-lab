"""レジストリ `20261201-roles-centered-alt5`: R10〜R13（土台差・損切りなし）の 20 章の形を、別の 5 本の組 B ／ C に当てる。

⚠ 新しいコードは無い（config 4 本 ＋ `names.toml` の `[trader]` の綴り 2 つ）。落としたいのは 4 つ。
  1. 元の config（`trader_roles_t16`〜`t19`）との違いは `name` と `[[trading.trader]]` だけ（モデル・役割・θ・最短保有・表は 1 ビットも同じ）
  2. 5 本の組は回す前に固定した規則どおり（us63 の会社 − 元の 5 本 − 2018-01-31 の終値 $120 超 → ティッカー順の先頭 2 組）
  3. 新しい条件の名前が元の 5 本の行（`-tr5-600`）と割れる ＝ 識別項目に飲み込まれない／既存の綴りは変わらない
  4. `trader_conditions` が組を受ける（tag に〔〕が無い・銘柄が表にある）
"""
from __future__ import annotations

import csv
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import ail.bootstrap  # noqa: F401
from ail import names
from cli.run import trader_conditions, trader_hold_name, trader_name

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / "config" / "experiment"
PAIRS = {"t16": "R10 買い先10日・売り先5日（土台差・損切りなし）",
         "t17": "R11 買い先20日・売り先5日（土台差・損切りなし）",
         "t18": "R12 買い先40日・売り先10日（土台差・損切りなし）",
         "t19": "R13 買い先5日・売り先20日（対照・土台差・損切りなし）"}
SLUGS = {"t16": "roles-b10-e5-centered-nostop", "t17": "roles-b20-e5-centered-nostop",
         "t18": "roles-b40-e10-centered-nostop", "t19": "roles-b5-e20-centered-nostop"}
TAG_B, TAG_C = "5本B・$600", "5本C・$600"
GROUP_B = ["AAPL", "ABBV", "ABT", "AMD", "AMZN"]
GROUP_C = ["AVGO", "CRM", "CSCO", "DIS", "GOOGL"]
ORIGINAL = {"T", "PFE", "NKE", "VZ", "BAC"}
FIRST_DAY = "2018-01-31"
CAP_USD = 120.0


def _load(name: str) -> dict:
    return tomllib.loads((EXP / f"{name}.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("p", sorted(PAIRS))
def test_only_trader_conditions_differ_from_the_original(p):
    new, old = _load(f"dev_roles_alt5_{p}"), _load(f"trader_roles_{p}")
    assert new["name"] == f"dev_roles_alt5_{p}"
    trader = new["trading"].pop("trader")
    old["trading"].pop("trader")
    new.pop("name"), old.pop("name")
    assert new == old                                   # ⚠ モデル・役割・θ・最短保有・表は元のまま
    assert trader == [
        {"tag": TAG_B, "symbols": GROUP_B, "budget_usd": 600, "methods": [PAIRS[p]]},
        {"tag": TAG_C, "symbols": GROUP_C, "budget_usd": 600, "methods": [PAIRS[p]]},
    ]


def _close_on(sym: str, day: str) -> float | None:
    path = ROOT / "data" / "adjusted" / "d" / f"{sym.replace('/', '-')}.csv"
    if not path.exists():
        return None
    ms = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)
    with path.open(newline="") as fh:
        for row in csv.DictReader(fh):
            if int(float(row["time_ms"])) == ms:
                return float(row["close"])
    return None


def test_groups_follow_the_rule_fixed_before_running():
    uni = tomllib.loads((ROOT / "config" / "universe" / "us63.toml").read_text(encoding="utf-8"))
    companies = sorted(set(uni["groups"]["company"]) - ORIGINAL)
    closes = {s: _close_on(s, FIRST_DAY) for s in companies}
    if any(v is None for v in closes.values()):
        pytest.skip("研究用の日足（data/adjusted/d）が無いマシン")
    ok = [s for s in companies if closes[s] <= CAP_USD]
    assert ok[:5] == GROUP_B and ok[5:10] == GROUP_C
    assert not (set(GROUP_B) | set(GROUP_C)) & ORIGINAL


def test_new_condition_names_split_from_the_original_five():
    for p, mix in PAIRS.items():
        assert names.method_slug(trader_name(mix, TAG_B)) == f"{SLUGS[p]}-tr5b-600"
        assert names.method_slug(trader_name(mix, TAG_C)) == f"{SLUGS[p]}-tr5c-600"
        assert names.method_slug(trader_name(mix, "5本・$600")) == f"{SLUGS[p]}-tr5-600"   # ⚠ 既存の行は変わらない
    for tag, slug in ((TAG_B, "hold-tr5b-600"), (TAG_C, "hold-tr5c-600")):
        assert trader_hold_name(tag).startswith("基準 ")                      # ⚠ 基準線は数えない
        assert names.method_slug(trader_hold_name(tag).removeprefix("基準 ")) == slug
    tr = names.table()["trader"]
    assert tr["5本・$600"] == "tr5-600" and tr["5本・$300"] == "tr5" and tr["全銘柄・全部を買える予算"] == "trall"


def test_trader_conditions_accept_the_groups():
    syms = sorted(set(GROUP_B) | set(GROUP_C) | ORIGINAL)
    panel = pd.DataFrame({"symbol": np.repeat(syms, 3), "close": np.linspace(10.0, 100.0, 3 * len(syms))})
    conds = trader_conditions(_load("dev_roles_alt5_t16")["trading"], panel)
    assert [c["tag"] for c in conds] == [TAG_B, TAG_C]
    assert conds[0]["symbols"] == sorted(GROUP_B) and conds[1]["symbols"] == sorted(GROUP_C)
    assert all(c["budget_usd"] == 600.0 and c["select"] is None for c in conds)
