"""レジストリ `20261231-strangers-train-gate20`（参考あり・枠の内。rules.md 31 章）:
先 20 日ゲート（土台差）の **学ぶ銘柄だけ** を替える検知器 SG1 2 本。評価する銘柄は config のテーブル（own_2018 の 63 本）のまま。

- strangers: 中位株（`midcap_own`）＋ 小型株（`small_own`）の行だけで学ぶ。評価する 63 本の行は標準化・学習・較正・ベースレートのどれにも入らない。
- allpool:   それに 63 本の訓練の行を足した全部で学ぶ（1 行 1 票）。
- 学び方 ＝ 既存の `fwd.forward_gate(20, …, center=True)` をそのまま呼ぶ（渡す訓練の行を替えるだけ。式はここに書かない）。
- ラベル: 3 つのテーブルとも、銘柄ごとの `close` から log(20 本先 ／ 今日)。63 本のぶんは訓練分割の中の終値だけから作る（末尾 20 本は落ちる）。
- よその銘柄の行は、ラベルの確定日（20 本先の足の日付）が評価の初日より前のものだけ。ゲートと較正の内側の分割でも同じ関数を通る。
- leak 対照: `feats` に `LEAK_` の列があれば、よその銘柄も leak のテーブル（`midcap_own_leak` ・ `small_own_leak`）を読む（同じ `cli.build` が同じ式で作った列）。
- 基準線（数えない・シード 5 × 2 形）: 63 本の訓練の行だけを、日付の 63 営業日ブロックで引き直して、その形と同じ行数にそろえて学ぶ。
  ⚠ 基準線の買い% は 0 ／ 100 ＝ θ 50 の行と比べる。
- 併記（数えない・採否に使わない）: 63 本だけで学んだ同じゲートとの買い% の相関・休む行の重なり・係数の符号の一致数・学んだ行の内訳。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）: ブロック長 63 営業日（BV1 と同じ）・基準線は 2 形それぞれの
  行数に合わせて置く・よそのテーブルの既知の欠陥（APP の 2018〜2021 の偽の歴史・分割の日の終値）は直さず、|先 20 日の対数リターン| > 1 の行の数を記録に残す。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない（よそのテーブルも読まない）。
"""

from __future__ import annotations

import functools
import os

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler

from ail.data import store
from ail.detectors import fwd
from ail.features import labels, trend
from ail.registry import register

W = 20                                       # ⚠ 事前固定（レジストリ）。先の期間
TARGET = f"{labels.SCALE_PREFIX}{W}"
TABLES = ("midcap_own", "small_own")         # ⚠ 事前固定（レジストリ）。よその銘柄のテーブル
BLOCK = 63                                   # 基準線のブロックの長さ（営業日）
SEEDS = (0, 1, 2, 3, 4)
BIG = 1.0                                    # 記録だけ: |先 20 日の対数リターン| がこれを超えた行を数える

NAMES = {"strangers": f"SG1 評価する63本を使わず中位株と小型株だけで学んだ先{W}日ゲート（own・学習・土台差）",
         "allpool": f"SG1 評価する63本に中位株と小型株を足して学んだ先{W}日ゲート（own・学習・土台差）"}
_ROWS = {"strangers": "中位株と小型株だけ", "allpool": "3つのテーブル全部"}
BASELINES = {(k, s): f"63本の訓練の行だけを{BLOCK}日ブロックで引き直して{_ROWS[k]}と同じ行数で学ぶ（先{W}日・シード{s}）"
             for k in NAMES for s in SEEDS}


def input_columns(feats) -> list[str]:
    """own 35 列（＋ leak 対照の列）。既存のゲートの `fwd_columns = "own"` と同じ。"""
    cols = [c for c in feats if str(c).startswith("LEAK_")
            or (str(c).startswith("own_") and not str(c).startswith(f"{trend.PREFIX}trend"))]
    if not any(c.startswith("own_") for c in cols):
        raise SystemExit("⚠ SG1: feats に own_ の列が無い（own 層のテーブルを使う）")
    return cols


def _naive(ts) -> np.ndarray:
    return pd.DatetimeIndex(pd.to_datetime(ts, utc=True)).tz_localize(None).to_numpy().astype("datetime64[ns]")


def labelled(frame: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """symbol ・ ts ・ cols ・ TARGET（log(20 本先の終値 ／ 今日)）・ label_end（20 本先の足の日付）。⚠ 渡された行の終値だけを使う。"""
    miss = [c for c in ("symbol", "ts", "close", *cols) if c not in frame]
    if miss:
        raise SystemExit(f"⚠ SG1: テーブルに列が無い: {miss[:5]}")
    d = frame[list(cols)].astype(float)
    d.insert(0, "ts", _naive(frame["ts"]))
    d.insert(0, "symbol", frame["symbol"].astype(str).to_numpy())
    d["_lc"] = np.log(frame["close"].to_numpy(dtype=float))
    d = d.sort_values(["ts", "symbol"], kind="stable").reset_index(drop=True)
    g = d.groupby("symbol", sort=False)
    d[TARGET] = g["_lc"].shift(-W) - d["_lc"]
    d["label_end"] = g["ts"].shift(-W)
    return d.drop(columns="_lc")


@functools.lru_cache(maxsize=4)
def _read(path: str, stamp: int, cols: tuple[str, ...]) -> pd.DataFrame:
    return labelled(pd.read_parquet(path), list(cols))        # ⚠ 呼んだ側は書き換えない


def foreign(cols: list[str], before) -> pd.DataFrame:
    """よその銘柄の行。⚠ ラベルの確定日が `before`（評価の初日）より前のものだけ。"""
    leak = any(c.startswith("LEAK_") for c in cols)
    parts = []
    for t in TABLES:
        path = os.path.join(store.DATA, "features", t + ("_leak" if leak else ""), "d.parquet")
        if not os.path.exists(path):
            raise SystemExit(f"⚠ SG1: {path} が無い。先に `cli.build --experiment {t}{' --leak' if leak else ''}` を回す")
        parts.append(_read(path, os.stat(path).st_mtime_ns, tuple(cols)))
    both = set(parts[0]["symbol"]) & set(parts[1]["symbol"])
    if both:
        raise SystemExit(f"⚠ SG1: 2 つのテーブルに同じ銘柄がある: {sorted(both)[:5]}")
    return pd.concat([p[(p["label_end"] < before).to_numpy()] for p in parts], ignore_index=True)


def learning_rows(kind: str, tr: pd.DataFrame, te: pd.DataFrame, cols: list[str]):
    """(学ぶ行, 63 本だけの学ぶ行)。どちらもラベルのある行だけ・日付順。"""
    home = labelled(tr, cols)
    home = home[home[TARGET].notna().to_numpy()].reset_index(drop=True)
    away = foreign(cols, _naive(te["ts"]).min())
    seen = set(away["symbol"]) & (set(tr["symbol"].astype(str)) | set(te["symbol"].astype(str)))
    if seen:
        raise SystemExit(f"⚠ SG1: 評価する銘柄がよそのテーブルに居る: {sorted(seen)[:5]}")
    learn = away if kind == "strangers" else pd.concat([home, away], ignore_index=True)
    if learn.empty:
        raise SystemExit("⚠ SG1: 評価の初日より前に確定したラベルの行が 1 つも無い")
    return learn.sort_values(["ts", "symbol"], kind="stable").reset_index(drop=True), home


def resample(home: pd.DataFrame, n_rows: int, seed: int) -> pd.DataFrame:
    """日付の BLOCK 営業日ブロックを復元抽出し、ちょうど n_rows 行にそろえる（最後のブロックは途中で切る）。日付順に並べて返す。"""
    days = pd.Index(home["ts"].unique()).sort_values()
    block = np.asarray(days.get_indexer(home["ts"]), dtype=int) // BLOCK
    rows = [np.flatnonzero(block == b) for b in range(int(block.max()) + 1)]
    rng = np.random.default_rng(int(seed))
    picked, total = [], 0
    while total < n_rows:
        r = rows[int(rng.integers(0, len(rows)))]
        picked.append(r[: n_rows - total])
        total += len(picked[-1])
    return home.iloc[np.sort(np.concatenate(picked), kind="stable")].reset_index(drop=True)


def gate(learn: pd.DataFrame, te: pd.DataFrame, cols: list[str], ctx: dict):
    """既存の先 20 日ゲート（土台差）を、渡された行で学ばせる。"""
    return fwd.forward_gate(W, learn, te, cols, {**ctx, "fwd_columns": fwd.COLUMNS_OWN}, center=True)


def coefficients(learn: pd.DataFrame, cols: list[str], ctx: dict) -> np.ndarray:
    """併記だけ: 標準化した列の係数。線形の学習器の予測を 0 と単位ベクトルで読む（学習器の中身には触らない）。"""
    X = pd.DataFrame(StandardScaler().fit_transform(learn[cols]), columns=cols)
    probe = pd.DataFrame(np.vstack([np.zeros(len(cols)), np.eye(len(cols))]), columns=cols)
    p = np.asarray(ctx["model"](X, learn[TARGET].to_numpy(dtype=float), probe, ctx), dtype=float)
    return p[1:] - p[0]


def compare(buy: np.ndarray, ref: np.ndarray) -> dict:
    """併記だけ: 63 本だけで学んだゲートとの買い% の相関と、休む行（買い% 50 以下）の重なり。"""
    a, b = buy <= 50.0, ref <= 50.0
    either = int((a | b).sum())
    corr = float(np.corrcoef(buy, ref)[0, 1]) if len(buy) > 2 and np.std(buy) > 0 and np.std(ref) > 0 else None
    return {"買い%の相関": None if corr is None else round(corr, 4),
            "休む行の割合": round(float(a.mean()), 4), "休む行の割合（63本だけ）": round(float(b.mean()), 4),
            "休む行の重なり（両方 ÷ どちらか）": round(int((a & b).sum()) / either, 4) if either else None}


def detect(kind: str, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    """戻り値は (買い% 0〜100・te の行数ぶん・te の行の順, 記録)。"""
    cols = input_columns(feats)
    learn, home = learning_rows(kind, tr, te, cols)
    buy, doc = gate(learn, te, cols, ctx)
    buy = np.asarray(buy, dtype=float)
    ref, rdoc = gate(home, te, cols, ctx)
    same = np.sign(coefficients(learn, cols, ctx)) == np.sign(coefficients(home, cols, ctx))
    doc = {**doc, "学ぶ銘柄": kind, "学ぶ銘柄の数": int(learn["symbol"].nunique()), "63本の訓練の行": int(len(home)),
           "学ぶ行の最後のラベルの確定日": str(pd.Timestamp(learn["label_end"].max()).date()),
           "先20日の対数リターンの絶対値が1を超える行": int((learn[TARGET].abs() > BIG).sum()),
           "63本だけのゲートとの比べ": {**compare(buy, np.asarray(ref, dtype=float)), "係数の符号の一致": int(same.sum()),
                                "列の数": len(cols), "上がる割合（63本だけ）": rdoc["上がる割合"]}}
    return buy, doc


def resampled(kind: str, s: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線（数えない）。買い% ＞ 50 なら正（`fold_buy_pct` が 100 ／ 0 にする）。"""
    cols = input_columns(feats)
    learn, home = learning_rows(kind, tr, te, cols)
    seed = 1000 * int(ctx.get("seed", 0)) + s
    return np.asarray(gate(resample(home, len(learn), seed), te, cols, ctx)[0], dtype=float) - 50.0


for _kind, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _kind=_kind: detect(_kind, tr, te, feats, ctx))
for (_kind, _s), _name in BASELINES.items():
    register("model", _name)(lambda tr, te, feats, ctx, _kind=_kind, _s=_s: resampled(_kind, _s, tr, te, feats, ctx))
