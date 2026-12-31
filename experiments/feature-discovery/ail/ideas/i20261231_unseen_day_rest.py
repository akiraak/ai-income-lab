"""レジストリ `20261231-unseen-day-rest`（参考なし・枠の外。rules.md 31 章・記録 dev-loop.md）:
上がるか下がるかは当てず、**その日の市場全体の姿が訓練のどの日からも遠い日** だけ全銘柄を休む検知器 UD1 2 本。ラベルは読まない。

- 1 日 ＝ 1 本のベクトル（6 成分。どれも当日の引けまでの値・全銘柄で同じ値）:
  当日リターンの平均 ／ ばらつき（標準偏差）／ 上昇銘柄の割合 ／ 銘柄どうしの平均相関 ／ 出来高の偏り ／ 直近の下げ幅。
- 標準化は訓練分割の日の平均と標準偏差。遠さは 2 種類:
  knn: 訓練の日のうち近い K 日までのユークリッド距離の平均 ／ cov: 訓練の日の平均と縮小した共分散からのマハラノビス距離の 2 乗（NV1 と同じ式）。
- 休む線 ＝ 訓練の日どうしで測った遠さの上側 5%（訓練の日の 95 分位）。評価の日の遠さが線を超えたら休む。
- 買い% ＝ 休む日 0 ・ それ以外 100（出口% は返さない ＝ 100 − 買い%）。成分が欠けた評価の日は休まない（日数を記録に残す）。
⚠ NV1（20261205-novelty-rest-own）との違い: NV1 は銘柄の行ごと（own 35 列）に、直近 252 日の中の順位で休む。こちらは日ごと・線は訓練で固定。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）:
  相関と下げ幅の観測期間 60 営業日 ／ 出来高の偏り ＝ `own_vratio_20`（20 日平均との比）の対数の全銘柄の中央値 ／
  下げ幅 ＝ 全銘柄の平均リターンを積んだ系列の、60 日の高値からの差 ／ K ＝ 10 ／ 共分散の縮小 0.1（NV1 と同じ）／
  近傍は前後 20 営業日以内の日を候補から外す（相関と下げ幅は隣の日とほぼ同じ値なので、外さないと訓練の日だけ近く見え、評価の日が何でも遠くなる）。
- 基準線（数えない・登録は model）: 直近 20 日のボラティリティ（`own_vol_20` の全銘柄の平均）だけで休む規則 3 本
  ＝ 訓練の 95 分位を超えたら休む ／ 評価期間の中で大きい順に、UD1 の knn ・ cov それぞれと同じ日数だけ休む。
  ⚠ 後ろの 2 本は評価期間を通した順位を使う（売買できる規則ではない）＝ 休む日の数をそろえた比べのためだけ。
- leak 対照（`LEAK_future_ret` のあるテーブル）: ベクトルに翌日の市場リターン（日ごとの平均）を 7 本目として混ぜ、その値が訓練の下側 5% 以下の日を休ませる
  （遠さは向きを持たないので、混ぜただけでは跳ねるとは限らない。2 本とも同じ買い% になる）。
- 併記（採否に使わない）: 休む日の割合（訓練 ／ 評価）・かたまりの数・月ごとの日数・ボラティリティの基準線との重なり・遠さとボラティリティの順位相関。
  ⚠ 休んだ日の平均リターンは検知器の中では出さない（評価の y を読まない）＝ 実行が残す `buy_pct.parquet` から後で出す。
- 学習器は呼ばない。config の model は「規則（学習なし）」（呼ばれたら止まる）。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist

from ail.ideas.i20261205_novelty_rest_own import _spearman, mahalanobis_sq, shrunk_precision
from ail.ideas.i20261207_corr_regime_cluster import _days, _wide, corr_shape
from ail.registry import register

RET, VOL, VRATIO = "own_ret_1", "own_vol_20", "own_vratio_20"
LEAK_RET = "LEAK_future_ret"
LEAK_COMPONENT = "LEAK_翌日の市場リターン"
WINDOW = 60          # ⚠ 事前固定（ステージ 2）。相関と下げ幅の観測期間
TOP = 0.05           # ⚠ 事前固定（レジストリ）。訓練の日の遠さの上側 5%
K = 10               # ⚠ 事前固定（ステージ 2）。近傍の日数
GAP = 20             # ⚠ 事前固定（ステージ 2）。前後この営業日以内の日は近傍の候補から外す
MIN_DAYS = 100       # 成分のそろった訓練の日がこれ未満なら止める
COMPONENTS = ["リターンの平均", "リターンのばらつき", "上昇銘柄の割合", "平均相関", "出来高の偏り", "直近の下げ幅"]

# ⚠ 名前に | を書かない（検証結果一覧の表が壊れる）
NAMES = {"knn": f"UD1 訓練のどの日からも遠い日は全銘柄を休む（断面6本・近傍{K}日までの距離・上の20分の1）",
         "cov": "UD1 訓練のどの日からも遠い日は全銘柄を休む（断面6本・平均と共分散からの距離・上の20分の1）"}
VOL_LINE = "直近20日の値動きが訓練の上の20分の1なら全銘柄を休む（規則だけ）"
VOL_MATCHED = {"knn": f"直近20日の値動きが大きい順に近傍{K}日までの距離と同じ日数だけ全銘柄を休む（対照）",
               "cov": "直近20日の値動きが大きい順に平均と共分散からの距離と同じ日数だけ全銘柄を休む（対照）"}


def _is_leak(feats) -> bool:
    return LEAK_RET in list(feats)


def _joined(tr: pd.DataFrame, te: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    miss = [c for c in cols if c not in tr or c not in te]
    if miss:
        raise SystemExit(f"⚠ UD1: テーブルに列が無い: {miss}")
    c = ["symbol", "ts", *cols]
    return pd.concat([tr[c], te[c]], ignore_index=True)


def _unique_days(df: pd.DataFrame) -> pd.DatetimeIndex:
    return _days(df["ts"]).unique().sort_values()


def day_state(df: pd.DataFrame, leak: bool = False) -> pd.DataFrame:
    """日ごとのベクトル（index ＝ 日の昇順）。その日までの行だけを使う（leak の列だけは翌日を読む）。作れない成分は欠損。"""
    R = _wide(df, RET)
    A = R.to_numpy(dtype=float)
    corr = np.full(len(A), np.nan)
    for t in range(WINDOW - 1, len(A)):
        corr[t] = corr_shape(A[t - WINDOW + 1: t + 1])[0]
    v = df[VRATIO].astype(float)
    volume = _wide(df.assign(**{VRATIO: np.log(v.where(v > 0))}), VRATIO).median(axis=1)
    mean = R.mean(axis=1)
    level = mean.cumsum()
    out = pd.DataFrame({COMPONENTS[0]: mean, COMPONENTS[1]: R.std(axis=1, ddof=0),
                        COMPONENTS[2]: (R > 0).astype(float).where(R.notna()).mean(axis=1), COMPONENTS[3]: corr,
                        COMPONENTS[4]: volume.reindex(R.index), COMPONENTS[5]: level - level.rolling(WINDOW).max()}, index=R.index)
    if leak:
        out[LEAK_COMPONENT] = _wide(df, LEAK_RET).mean(axis=1).reindex(R.index)
    return out


def knn_distance(Zq: np.ndarray, pos_q: np.ndarray, Zc: np.ndarray, pos_c: np.ndarray) -> np.ndarray:
    """候補の日のうち近い K 日までの距離の平均。⚠ 日の並びで |差| ≤ GAP の候補（自分を含む）は使わない。"""
    if len(Zq) == 0:
        return np.zeros(0)
    D = cdist(Zq, Zc)
    D[np.abs(np.asarray(pos_q)[:, None] - np.asarray(pos_c)[None, :]) <= GAP] = np.inf
    return np.partition(D, K - 1, axis=1)[:, :K].mean(axis=1)


def farness(kind: str, state: pd.DataFrame, tr_days, te_days) -> tuple[pd.Series, pd.Series]:
    """(訓練の日の遠さ, 評価の日の遠さ)。標準化 ・ 候補の日 ・ 共分散は訓練の日だけ。成分が欠けた日は、訓練では落とし、評価では欠損。"""
    Str, Ste = state.reindex(tr_days).dropna(), state.reindex(te_days)
    if len(Str) < MIN_DAYS:
        raise SystemExit(f"⚠ UD1: 成分のそろった訓練の日が {len(Str)} 日しか無い（{MIN_DAYS} 日以上要る）")
    ok = Ste.notna().all(axis=1).to_numpy()
    mu, sd = Str.mean(), Str.std(ddof=0)
    sd = sd.where(sd > 0, 1.0)
    Ztr, Zte = ((Str - mu) / sd).to_numpy(dtype=float), ((Ste[ok] - mu) / sd).to_numpy(dtype=float)
    if kind == "knn":
        pos_tr, pos_te = state.index.get_indexer(Str.index), state.index.get_indexer(Ste.index[ok])
        a, b = knn_distance(Ztr, pos_tr, Ztr, pos_tr), knn_distance(Zte, pos_te, Ztr, pos_tr)
    else:
        loc, prec = shrunk_precision(Ztr)
        a, b = mahalanobis_sq(Ztr, loc, prec), mahalanobis_sq(Zte, loc, prec)
    d_te = pd.Series(np.nan, index=Ste.index)
    d_te[ok] = b
    return pd.Series(a, index=Str.index), d_te


def rest_days(kind: str, tr: pd.DataFrame, te: pd.DataFrame, feats) -> tuple[pd.Series, pd.Series, dict]:
    """(評価の日 → 休むか, 評価の日の遠さ, 記録)。"""
    leak = _is_leak(feats)
    state = day_state(_joined(tr, te, [RET, VRATIO, *([LEAK_RET] if leak else [])]), leak)
    tr_days, te_days = _unique_days(tr), _unique_days(te)
    d_tr, d_te = farness(kind, state, tr_days, te_days)
    line = float(np.quantile(d_tr.to_numpy(), 1.0 - TOP))
    rest = d_te > line                                        # 欠損は False ＝ 休まない
    doc = {"columns": list(state.columns), "遠さ": kind, "休む線": round(line, 6), "成分のそろった訓練の日": int(len(d_tr)),
           "評価の日": int(len(d_te)), "成分が欠けた評価の日": int(d_te.isna().sum()),
           "遠い日の割合（訓練）": round(float((d_tr > line).mean()), 4),
           "遠い日の割合（評価）": round(float(rest.mean()), 4) if len(rest) else None}
    if leak:
        low = float(state[LEAK_COMPONENT].reindex(tr_days).quantile(TOP))
        rest = state[LEAK_COMPONENT].reindex(te_days) <= low
        doc["配線の確かめ"] = f"休む日を {LEAK_COMPONENT} が訓練の下側 {TOP:g} 以下の日に差し替えた（leak 対照）"
    return rest, d_te, doc


def market_vol(tr: pd.DataFrame, te: pd.DataFrame) -> pd.Series:
    """日 → `own_vol_20` の全銘柄の平均。"""
    return _wide(_joined(tr, te, [VOL]), VOL).mean(axis=1)


def vol_line_rest(tr: pd.DataFrame, te: pd.DataFrame) -> pd.Series:
    vol = market_vol(tr, te)
    return vol.reindex(_unique_days(te)) > float(vol.reindex(_unique_days(tr)).quantile(1.0 - TOP))


def vol_matched_rest(n: int, tr: pd.DataFrame, te: pd.DataFrame) -> pd.Series:
    """評価期間の中でボラティリティの大きい順に n 日（同じ値は早い日が先）。⚠ 評価期間を通した順位 ＝ 対照のためだけ。"""
    vol = market_vol(tr, te).reindex(_unique_days(te))
    order = np.argsort(-vol.fillna(-np.inf).to_numpy(), kind="stable")
    rest = np.zeros(len(vol), dtype=bool)
    rest[order[: int(n)]] = True
    return pd.Series(rest, index=vol.index)


def _overlap(a: pd.Series, b: pd.Series) -> float | None:
    """休む日の重なり（両方 ÷ どちらか）。どちらも 1 日も休まなければ None。"""
    either = int((a | b).sum())
    return round(int((a & b).sum()) / either, 4) if either else None


def _to_rows(day: pd.Series, te: pd.DataFrame) -> np.ndarray:
    return day.reindex(_days(te["ts"])).to_numpy(dtype=bool)


def detect(kind: str, tr, te, feats, ctx):
    """戻り値は (買い% 0 ／ 100・te の行の順, 記録)。"""
    rest, d_te, doc = rest_days(kind, tr, te, feats)
    r = rest.to_numpy(dtype=bool)
    months = pd.Series(rest.index[r].strftime("%Y-%m")).value_counts().sort_index()
    line, same = vol_line_rest(tr, te), vol_matched_rest(int(r.sum()), tr, te)
    doc = {**doc, "較正": "なし（休む日 0 ・ それ以外 100）", "学習器": "呼ばない（ラベルを読まない）",
           "休む日": int(r.sum()), "休む日のかたまりの数": int((r & ~np.r_[False, r[:-1]]).sum()),
           "月ごとの休む日": {str(m): int(n) for m, n in months.items()},
           "ボラティリティの基準線の休む日（訓練の線）": int(line.sum()),
           "ボラティリティの基準線との重なり（訓練の線）": _overlap(rest, line),
           "ボラティリティの基準線との重なり（同じ日数）": _overlap(rest, same),
           "遠さとボラティリティの順位相関（評価の日）": _spearman(d_te, market_vol(tr, te).reindex(d_te.index))}
    return np.where(_to_rows(rest, te), 0.0, 100.0), doc


@register("model", VOL_LINE)
def rest_above_vol_line(tr, te, feats, ctx):
    """基準線（数えない）。戻り値は ＋1（持つ）／ −1（休む）。"""
    return np.where(_to_rows(vol_line_rest(tr, te), te), -1.0, 1.0)


def rest_top_vol(kind: str, tr, te, feats, ctx) -> np.ndarray:
    """基準線（数えない）。UD1 の kind と同じ日数だけ休む。"""
    n = int(rest_days(kind, tr, te, feats)[0].sum())
    return np.where(_to_rows(vol_matched_rest(n, tr, te), te), -1.0, 1.0)


for _kind, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _kind=_kind: detect(_kind, tr, te, feats, ctx))
for _kind, _name in VOL_MATCHED.items():
    register("model", _name)(lambda tr, te, feats, ctx, _kind=_kind: rest_top_vol(_kind, tr, te, feats, ctx))
