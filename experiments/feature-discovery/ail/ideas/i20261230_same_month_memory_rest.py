"""レジストリ `20261230-same-month-memory-rest`（参考あり・枠の外。rules.md 31 章・記録 dev-loop.md）:
直近の値動きを使わず、銘柄ごとの **過去の同じ暦月の相対リターン** だけで、月ごとに休む銘柄を決める規則の検知器 SM1（学習なし）。

- 月のリターン R(M) ＝ log(翌月の最初の行の終値 ／ その月の最初の行の終値)。月は **行の日付の月** で決める
  ＝ その月の行の買い% が受け取る損益の合計と同じ（買い% の側と記憶の側で月の境目が同じ）。
- 相対リターン ＝ R(M) − 同じ月の全銘柄の平均。
- 同じ月の記憶（月 M・銘柄 s）＝ M より前の年の同じ暦月の相対リターンの平均 − s の M より前の全部の月の相対リターンの平均。
- 記憶で並べ、下の端（3 分の 1 ／ 5 分の 1）を 1 か月休む（買い% 0）。残りは持つ（買い% 100）。
  過去の同じ月が 5 回未満の銘柄は並べずに持つ。記憶には評価期間の中で済んだ月も足す。
- 先読みなし: 月 M の決定が使う一番新しい値は M の最初の行の終値（R(M−1) がそこで確定する）＝ M の最初の行の買い% で使える。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）:
  休む数 ＝ 並べた銘柄の数 × 割合の四捨五入（並べない銘柄は分母に入れない）／ 前の月 ・ その月 ・ 翌月に行がある月だけを使う
  （上場した月・パージで切れた月・テーブルの最後の月は欠損。訓練と評価の間でパージされた月も記憶に入らない）。
- 基準線（数えない・model として登録）: 記憶に使う暦月を銘柄ごとに乱数で 1〜11 か月ずらす × 割合 2 種類 × シード 5。
  並べる銘柄と休む数は SM1 と同じ ＝ 違いはどの銘柄を休むかだけ。
- leak 対照（`LEAK_` の列があるテーブル）: 記憶の代わりに、混ぜた未来の列（あれば先 20 日）の月初の行の値で並べる。
- 併記（採否に使わない）: 持った組 − 休んだ組の月次リターンの差と t ・ 暦月ごとの内訳 ・ 記憶を 3 か月ずらした差 ・ 基準線の差。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

from ail.ideas.i20261207_corr_regime_cluster import _days
from ail.registry import register

SHARES = {"rest33": 1.0 / 3.0, "rest20": 1.0 / 5.0}      # ⚠ 事前固定（レジストリ）
LABELS = {"rest33": "下の3分の1", "rest20": "下の5分の1"}
MIN_YEARS = 5                                            # ⚠ 事前固定（レジストリ）。過去の同じ月がこれ未満の銘柄は並べない
SEEDS = (0, 1, 2, 3, 4)
QUARTER = 3                                              # 併記: 決算の月との区別
LEAK_PREFIX, LEAK_BEST = "LEAK_", "LEAK_fwd_20"

NAMES = {k: f"SM1 過去の同じ月に弱かった銘柄をその月は休む（{lab}・規則）" for k, lab in LABELS.items()}
SHIFTED = {(k, s): f"記憶の暦月を銘柄ごとに乱数でずらして休む（{lab}・シード{s}）" for k, lab in LABELS.items() for s in SEEDS}


def _month(ts) -> np.ndarray:
    """行の日付の月（通し番号 ＝ 年 × 12 ＋ 月 − 1）。"""
    d = _days(ts)
    return np.asarray(d.year) * 12 + np.asarray(d.month) - 1


def first_of_month(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """月 × 銘柄: その月の最初の行の値。月は抜けなく並べる（行の無い月は欠損）。"""
    d = pd.DataFrame({"m": _month(df["ts"]), "t": _days(df["ts"]), "s": df["symbol"].astype(str).to_numpy(),
                      "v": df[col].to_numpy(dtype=float)}).sort_values(["s", "t"], kind="stable")
    w = d.drop_duplicates(["s", "m"], keep="first").pivot(index="m", columns="s", values="v")
    return w.reindex(range(int(w.index.min()), int(w.index.max()) + 1))


def month_returns(df: pd.DataFrame) -> pd.DataFrame:
    """月 × 銘柄の R(M)。前の月・その月・翌月のどれかに行が無ければ欠損。"""
    F = np.log(first_of_month(df, "close"))
    return (F.shift(-1) - F).where(F.shift(1).notna())


def memory(rel: pd.DataFrame, m: int, shift: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(銘柄ごとの同じ月の記憶, 過去の同じ月の回数)。⚠ 月 m より前の月だけを読む。shift ＝ 銘柄ごとに暦月をずらす月数。"""
    past = rel.loc[rel.index < m]
    A, idx = past.to_numpy(dtype=float), past.index.to_numpy()
    c = np.zeros(rel.shape[1], dtype=int) if shift is None else np.asarray(shift, dtype=int)
    ok = np.isfinite(A)
    same = ok & ((idx[:, None] - m - c[None, :]) % 12 == 0)
    n_same, n_all = same.sum(axis=0), ok.sum(axis=0)
    total = np.where(ok, A, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        value = np.where(same, total, 0.0).sum(axis=0) / n_same - total.sum(axis=0) / n_all
    return np.where(n_same > 0, value, np.nan), n_same


def pick(value: np.ndarray, ranked: np.ndarray, share: float) -> np.ndarray:
    """並べる銘柄（ranked）のうち値の小さい端を休む。欠損は最後（持つ側）。同じ値は列の順。"""
    rest = np.zeros(len(value), dtype=bool)
    at = np.flatnonzero(ranked)
    k = int(np.floor(share * len(at) + 0.5))
    rest[at[np.argsort(np.where(np.isnan(value[at]), np.inf, value[at]), kind="stable")[:k]]] = True
    return rest


def random_shift(symbols, s: int, ctx: dict) -> np.ndarray:
    """銘柄ごとに 1〜11 か月。fold をまたいで同じ。"""
    return np.array([np.random.default_rng(zlib.crc32(f"same-month|{int(ctx.get('seed', 0))}|{int(s)}|{x}".encode("utf-8"))).integers(1, 12)
                     for x in symbols], dtype=int)


def _joined(tr: pd.DataFrame, te: pd.DataFrame) -> pd.DataFrame:
    if "close" not in tr or "close" not in te:
        raise SystemExit("⚠ SM1: テーブルに close が無い（月のリターンを作れない）")
    c = ["symbol", "ts", "close"]
    return pd.concat([tr[c], te[c]], ignore_index=True)


def decide(R: pd.DataFrame, te: pd.DataFrame, share: float, shift=None, leak: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(休むか, 並べたか)。どちらも評価の月 × 銘柄。"""
    rel = R.sub(R.mean(axis=1), axis=0)
    start = first_of_month(te, leak or "close").reindex(columns=R.columns)
    months = np.unique(_month(te["ts"]))
    rest, ranked = [], []
    for m in months:
        here = start.loc[m].to_numpy(dtype=float)
        if leak:                                     # ⚠ leak 対照だけ（月初の行に混ぜた未来の値で並べる）
            value, ok = here, np.isfinite(here)
        else:
            value, n = memory(rel, int(m))
            ok = np.isfinite(here) & (n >= MIN_YEARS)
            if shift is not None:                    # 並べる銘柄と休む数は同じまま、記憶だけ別の月にする
                value, _ = memory(rel, int(m), shift)
        rest.append(pick(value, ok, share))
        ranked.append(ok)
    return tuple(pd.DataFrame(np.array(x), index=months, columns=R.columns) for x in (rest, ranked))


def to_rows(table: pd.DataFrame, te: pd.DataFrame) -> np.ndarray:
    i = table.index.get_indexer(_month(te["ts"]))
    j = table.columns.get_indexer(te["symbol"].astype(str))
    return table.to_numpy()[i, j]


def monthly_gap(R: pd.DataFrame, rest: pd.DataFrame) -> pd.Series:
    """評価の月ごとの「持った組 − 休んだ組」の平均リターン（bp。正 ＝ 弱い銘柄を選べた）。両方の組がある月だけ。"""
    X = R.reindex(index=rest.index)
    return ((X.where(~rest).mean(axis=1) - X.where(rest).mean(axis=1)) * 1e4).dropna()


def _summary(gap: pd.Series) -> dict:
    n = len(gap)
    sd = float(gap.std(ddof=1)) if n > 1 else 0.0
    return {"月の数": n, "差bp/月": round(float(gap.mean()), 2) if n else None,
            "t": round(float(gap.mean()) / (sd / np.sqrt(n)), 3) if sd > 0 else None}


def _leak_column(feats) -> str | None:
    lk = [str(c) for c in feats if str(c).startswith(LEAK_PREFIX)]
    return None if not lk else (LEAK_BEST if LEAK_BEST in lk else lk[0])


def detect(key: str, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    """戻り値は (買い% 0 ／ 100・te の行の順, 記録)。"""
    share, leak = SHARES[key], _leak_column(feats)
    R = month_returns(_joined(tr, te))
    rest, ranked = decide(R, te, share, leak=leak)
    off = to_rows(rest, te)
    # 併記（採否に使わない・買い% が決まった後に計算する）
    gap = monthly_gap(R, rest)
    by = gap.groupby(gap.index.to_numpy() % 12 + 1)
    quarter = np.full(R.shape[1], QUARTER)
    others = [_summary(monthly_gap(R, decide(R, te, share, shift=random_shift(R.columns, s, ctx))[0])) for s in SEEDS]
    doc = {"columns": [leak] if leak else [], "source": "none（規則・学習なし・較正なし）", "休む割合": LABELS[key], "並べた値": leak or "同じ月の記憶",
           "評価の月": int(len(rest)), "1 つも休まない月": int((rest.sum(axis=1) == 0).sum()),
           "並べた銘柄の数（月の平均）": round(float(ranked.sum(axis=1).mean()), 2),
           "休む行の割合": round(float(off.mean()), 4),
           "持った組 − 休んだ組": _summary(gap),
           "暦月ごとの差bp": {str(int(c)): {"月の数": int(len(g)), "差bp/月": round(float(g.mean()), 2)} for c, g in by},
           "記憶を3か月ずらした差": _summary(monthly_gap(R, decide(R, te, share, shift=quarter)[0])),
           "記憶の月を乱数でずらした差（シード順）": others}
    return np.where(off, 0.0, 100.0), doc


def shifted_rest(key: str, s: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線（数えない）。戻り値は ＋1（持つ）／ −1（休む）。"""
    R = month_returns(_joined(tr, te))
    rest, _ = decide(R, te, SHARES[key], shift=random_shift(R.columns, s, ctx))
    return np.where(to_rows(rest, te), -1.0, 1.0)


for _k, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _k=_k: detect(_k, tr, te, feats, ctx))
for (_k, _s), _name in SHIFTED.items():
    register("model", _name)(lambda tr, te, feats, ctx, _k=_k, _s=_s: shifted_rest(_k, _s, tr, te, feats, ctx))
