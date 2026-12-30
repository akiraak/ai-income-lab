"""レジストリ `20261230-crowding-forecast-rest`（参考なし・枠の外。rules.md 31 章・記録 dev-loop.md）:
リターンの向きではなく **全銘柄の値動きがどれだけ 1 つの成分にまとまるか（集中度）** を先に当て、まとまりが強くなる見込みの間だけ全銘柄を休む検知器 CF1。

- 集中度（日ごとに 1 値）: 過去 60 営業日の `own_ret_1` の相関行列で、第 1 主成分が説明する割合（最大の固有値 ÷ 銘柄数）。
  使う銘柄は、その日までの 60 日分が全部そろっているものだけ。
- 目的変数: 先 20 営業日（翌日〜20 日後）の集中度が、訓練分割の日々の「先 20 営業日の集中度」の上位 2 割に入るか。
- 入力は 3 種類だけ: 集中度の水準 ／ 20 営業日前からの変化 ／ 全銘柄平均のボラティリティ（同じ 60 日の日次リターンの標準偏差）。
- 学習器: ロジスティック回帰 1 本。**日を 1 行として** 学ぶ（銘柄の数で水増ししない）。
- 買い% ＝ 100 × （1 − 上位 2 割に入る確率）。その日の全銘柄に同じ値を配る。別の較正（Platt）は掛けない。出口% は返さない（100 − 買い%）。
- パージ 20 営業日: 目的変数は渡された訓練分割のリターンだけで作る ＝ 訓練の最後の 20 営業日は目的変数が無く、学習に入らない。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）: 上位 2 割の水準は「先 20 日の集中度」自身の訓練の 80 分位
  （20 日と 60 日の相関行列は集中度の水準が違うので、60 日の分位を流用しない）／ 変化の幅 20 営業日 ／ ボラティリティの観測期間 60 日。
⚠ 訓練と評価の間でパージされた 1 営業日はテーブルから落ちている ＝ 評価期間の頭の 60 日の観測期間は、その 1 日を飛ばして訓練の末尾から継ぐ。
- 基準線（数えない・登録は model）:
  規則だけ ＝ 今日の集中度が訓練の 80 分位を超えていれば休む ／
  乱択 5 本 ＝ CF1 の休む日（θ 50）の並びを、評価期間の中で日付の向きに乱数の幅だけずらす（全銘柄が同じ日に休む形・休む日の数は同じ）／
  配線の確かめ ＝ leak 対照だけ、翌日のリターン（`LEAK_future_ret`）の日ごとの平均が負の日に休む。本番のテーブルでは常に持つ（ドリフトと同じ値）。
- leak 対照（`LEAK_` の列があるテーブル）: CF1 の入力に「先 20 営業日の実際の集中度」を 1 本足す（評価の行の先のリターンを読む）。
  ⚠ 跳ねるのは記録の AUC。上乗せの跳ねは上の「配線の確かめ」の基準線の行で見る（レジストリの prediction）。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler

from ail.ideas.i20261104_calm_day import LEARNER
from ail.ideas.i20261207_corr_regime_cluster import _days, _wide
from ail.registry import register

NAME = "CF1 値動きが1つにまとまる時期を当てて休む（先20日の集中度・日ごと・学習）"
RULE = "今日の集中度が訓練の上の2割なら休む（規則だけ）"
SEEDS = (0, 1, 2, 3, 4)
RANDOM = {s: f"集中度の予測で休む日を日付の向きにずらす（シード{s}）" for s in SEEDS}
WIRING = "翌日のリターンの日ごとの平均が負なら休む（leak対照の配線の確かめ・本番は常に持つ）"

DAILY = "own_ret_1"
WINDOW = 60            # ⚠ 事前固定（レジストリ）
HORIZON = 20           # ⚠ 事前固定（レジストリ）。目的変数の先 ＝ パージ
TOP = 0.20             # ⚠ 事前固定（レジストリ）
CHANGE = 20            # ⚠ 事前固定（ステージ 2）
MIN_FIT_DAYS = 100     # 学習に使える日がこれ未満なら止める
INPUTS = [f"集中度{WINDOW}日", f"集中度の変化{CHANGE}日", f"平均ボラティリティ{WINDOW}日"]
LEAK_PREFIX = "LEAK_"
LEAK_RET = "LEAK_future_ret"
LEAK_TRUE = "LEAK_fwd_concentration"


def concentration(block: np.ndarray) -> float:
    """日 × 銘柄のリターン → 第 1 主成分が説明する割合。値がそろい、ばらつきのある銘柄だけ。2 銘柄未満は欠損。"""
    x = block[:, np.isfinite(block).all(axis=0)]
    x = x[:, x.std(axis=0) > 0]
    n = x.shape[1]
    if n < 2:
        return np.nan
    return float(np.linalg.eigvalsh(np.corrcoef(x, rowvar=False))[-1] / n)


def day_inputs(df: pd.DataFrame) -> pd.DataFrame:
    """日ごとの入力 3 本（index ＝ 日）。その日までのリターンだけを使う。作れない日は欠損。"""
    R = _wide(df, DAILY)
    A = R.to_numpy(dtype=float)
    level, vol = np.full(len(A), np.nan), np.full(len(A), np.nan)
    for t in range(WINDOW - 1, len(A)):
        block = A[t - WINDOW + 1: t + 1]
        level[t] = concentration(block)
        full = np.isfinite(block).all(axis=0)
        if full.any():
            vol[t] = float(block[:, full].std(axis=0, ddof=1).mean())
    s = pd.Series(level, index=R.index)
    return pd.DataFrame({INPUTS[0]: s, INPUTS[1]: s - s.shift(CHANGE), INPUTS[2]: vol}, index=R.index)


def forward_concentration(df: pd.DataFrame) -> pd.Series:
    """日ごとの「先 HORIZON 営業日の集中度」。⚠ 渡された df の中だけで作る ＝ 最後の HORIZON 日と最初の WINDOW − 1 日は欠損。"""
    R = _wide(df, DAILY)
    A = R.to_numpy(dtype=float)
    out = np.full(len(A), np.nan)
    for t in range(WINDOW - 1, len(A) - HORIZON):
        full = np.isfinite(A[t - WINDOW + 1: t + 1]).all(axis=0)      # その日までに 60 日分そろっている銘柄だけ
        out[t] = concentration(A[t + 1: t + 1 + HORIZON][:, full])
    return pd.Series(out, index=R.index)


def _joined(tr: pd.DataFrame, te: pd.DataFrame) -> pd.DataFrame:
    c = ["symbol", "ts", DAILY]
    return pd.concat([tr[c], te[c]], ignore_index=True)


def _unique_days(df: pd.DataFrame) -> pd.DatetimeIndex:
    return _days(df["ts"]).unique().sort_values()


def _is_leak(feats) -> bool:
    return any(str(c).startswith(LEAK_PREFIX) for c in feats)


def _auc(target: np.ndarray, score: np.ndarray) -> float | None:
    ok = np.isfinite(score)
    up = target[ok]
    if not len(up) or up.all() or not up.any():
        return None
    return round(float(roc_auc_score(up, score[ok])), 4)


def forecast(tr: pd.DataFrame, te: pd.DataFrame, feats, ctx) -> tuple[pd.Series, pd.DataFrame, float, dict]:
    """(評価の日 → 上位 2 割に入る確率, 評価の日の入力, 目的変数の水準, 記録)。⚠ 標準化・水準・学習は訓練分割の日だけ。"""
    model = ctx["model"]
    if getattr(model, "__ail_name__", None) != LEARNER:
        raise SystemExit(f"⚠ CF1: 学習器は「{LEARNER}」だけ（出力を logit として確率に直すため）")
    inp = day_inputs(_joined(tr, te))
    Dtr, Dte = inp.reindex(_unique_days(tr)), inp.reindex(_unique_days(te))
    fwd = forward_concentration(tr).reindex(Dtr.index)
    cols = list(INPUTS)
    if _is_leak(feats):                                               # ⚠ leak 対照だけ（評価の行の先のリターンを読む）
        cols.append(LEAK_TRUE)
        Dtr[LEAK_TRUE] = fwd
        Dte[LEAK_TRUE] = forward_concentration(_joined(tr, te)).reindex(Dte.index)
    ok = (Dtr[cols].notna().all(axis=1) & fwd.notna()).to_numpy()
    if ok.sum() < MIN_FIT_DAYS:
        raise SystemExit(f"⚠ CF1: 学習に使える訓練の日が {int(ok.sum())} 日しか無い（{MIN_FIT_DAYS} 日以上要る）")
    X, f = Dtr.loc[ok, cols], fwd[ok]
    line = float(f.quantile(1.0 - TOP))
    crowded = (f > line).to_numpy()
    sc = StandardScaler().fit(X)
    Xtr = pd.DataFrame(sc.transform(X), columns=cols)
    Xte = pd.DataFrame(sc.transform(Dte[cols].fillna(X.median())), columns=cols)
    z = np.asarray(model(Xtr, np.where(crowded, 1.0, -1.0), Xte, ctx), dtype=float)
    p = pd.Series(1.0 / (1.0 + np.exp(-np.clip(z, -50.0, 50.0))), index=Dte.index)
    doc = {"columns": cols, "ラベル": f"先 {HORIZON} 営業日の集中度 > 訓練の {round(100 * (1 - TOP))} 分位", "水準": round(line, 6),
           "訓練の日": int(len(Dtr)), "学習に使った日": int(ok.sum()), "まとまる日の割合（訓練）": round(float(crowded.mean()), 4),
           "評価の日": int(len(Dte)), "入力が欠けて中央値で埋めた評価の日": int(Dte[cols].isna().any(axis=1).sum())}
    return p, Dte, line, doc


def rule_rest(tr: pd.DataFrame, te: pd.DataFrame) -> pd.Series:
    """評価の日 → 今日の集中度が訓練の 80 分位を超えているか（学習なし）。"""
    level = day_inputs(_joined(tr, te))[INPUTS[0]]
    return level.reindex(_unique_days(te)) > float(level.reindex(_unique_days(tr)).quantile(1.0 - TOP))


def _to_rows(day: pd.Series, te: pd.DataFrame) -> np.ndarray:
    return day.reindex(_days(te["ts"])).to_numpy(dtype=float)


@register("detector", NAME)
def cf1_crowding(tr, te, feats, ctx):
    """戻り値は (買い% 0〜100・te の行の順, 記録)。"""
    p, Dte, line, doc = forecast(tr, te, feats, ctx)
    day_buy = 100.0 * (1.0 - p)
    rest = (day_buy <= 50.0).to_numpy()
    # 併記（採否に使わない・買い% ができた後に計算する。評価期間の中で先 20 日を見届けた日だけ）
    true = forward_concentration(_joined(tr, te)).reindex(Dte.index)
    seen = true.notna().to_numpy()
    crowded = (true[seen] > line).to_numpy()
    rule = rule_rest(tr, te).to_numpy()
    doc = {**doc, "source": "none（較正なし ＝ ロジスティック回帰の確率のまま）",
           "休む日の割合（買い% ≤ 50）": round(float(rest.mean()), 4) if len(rest) else None,
           "規則だけの休む日の割合": round(float(rule.mean()), 4) if len(rule) else None,
           "規則だけと休む ／ 持つが一致する日の割合": round(float((rule == rest).mean()), 4) if len(rest) else None,
           "まとまる日の割合（評価）": round(float(crowded.mean()), 4) if len(crowded) else None,
           "AUC（評価・先20日の集中度）": _auc(crowded, p[seen].to_numpy()),
           "AUC（評価・今日の集中度をそのまま使う）": _auc(crowded, Dte.loc[seen, INPUTS[0]].to_numpy(dtype=float)),
           "買い%の分位": {f"{q}%": round(float(np.percentile(day_buy, q)), 3) for q in (5, 50, 95)} if len(day_buy) else {}}
    return _to_rows(day_buy, te), doc


@register("model", RULE)
def rest_when_crowded_today(tr, te, feats, ctx):
    """基準線（数えない）: 学習なし。戻り値は ＋1（持つ）／ −1（休む）。"""
    return np.where(_to_rows(rule_rest(tr, te).astype(float), te) > 0, -1.0, 1.0)


def shifted_rest(s: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線（数えない）: CF1 の休む日の並びを、評価期間の中で乱数の幅だけ回す（休む日の数は同じ）。"""
    p, _, _, _ = forecast(tr, te, feats, ctx)
    rest = (100.0 * (1.0 - p) <= 50.0).to_numpy()
    if len(rest) > 1:
        key = f"{int(ctx.get('seed', 0))}|{int(s)}|{p.index[0].date()}"
        rng = np.random.default_rng(zlib.crc32(key.encode("utf-8")))
        rest = np.roll(rest, int(rng.integers(1, len(rest))))
    return np.where(_to_rows(pd.Series(rest.astype(float), index=p.index), te) > 0, -1.0, 1.0)


@register("model", WIRING)
def wiring_check(tr, te, feats, ctx):
    """基準線（数えない）: leak 対照のテーブルでだけ、翌日のリターンの日ごとの平均が負の日に休む。本番のテーブルでは常に持つ。"""
    if LEAK_RET not in list(feats):
        return np.ones(len(te))
    day = te[LEAK_RET].astype(float).groupby(np.asarray(_days(te["ts"]))).transform("mean")
    return np.where(day.to_numpy() < 0, -1.0, 1.0)


for _s, _name in RANDOM.items():
    register("model", _name)(lambda tr, te, feats, ctx, _s=_s: shifted_rest(_s, tr, te, feats, ctx))
