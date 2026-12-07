"""レジストリ `20261207-corr-regime-cluster`（参考なし・枠の外。rules.md 31 章・記録 dev-loop.md）:
ラベルを使わずに銘柄どうしの相関の形から日を局面に分け、**局面ごとに持つ銘柄のクラスタを決める** 検知器 CG1 と、局面を使わない対の相手。

- 1 段目（局面・ラベルを読まない）: 日ごとに直近 60 本の `own_ret_1` の相関行列を 2 つの数に要約する
  ＝ 平均相関 ／ 上位 3 つの固有値の割合（和 ÷ 銘柄数）。訓練分割の日だけで標準化し、混合ガウス（共分散は full・n_init 10）で分ける。
  局面の数は 2 ／ 3 ／ 4 のうち訓練分割の BIC が最小のもの。評価の日は当てるだけ（評価の日の要約もその日までの 60 本だけ）。
- 2 段目（銘柄のクラスタ）: 訓練分割の `own_ret_1` の相関 → 距離 √(2(1 − ρ)) → 階層型クラスタリング（Ward 法）→ 8 個に切る。
- 局面 × クラスタの値: 訓練分割のクラスタの日次リターン（翌日 `y` の銘柄平均）の局面ごとの平均を、全体平均へ縮める
  ＝ 全体平均 ＋ D ／ (D ＋ 252) × (平均 − 全体平均)（D ＝ その局面の訓練の日数。同じ日の銘柄は一緒に動くので、行ではなく日で数える）。
- 買い%: 100 × Φ((縮めた値 − 境目) ÷ 標準誤差)。境目 ＝ その局面の上位半分の最下位と、その次の値の中間。
  標準誤差 ＝「クラスタの日次リターン − 同じ日の全クラスタの平均」の標準偏差 ÷ √D。
  ＝ θ 50 では局面ごとに必ず上位半分のクラスタを持つ（全部を休む日は無い）。θ 55 ／ 60 は境目からの差が大きいクラスタだけを新しく買う
  （⚠ 差が小さければ買いが減る ＝ レジストリの failure_modes の 4 つ目）。
- 対の相手（数える）: 局面を使わず、全部の訓練の日のクラスタの値だけで同じ式を回す。
- 基準線（数えない・シード 5 本）: 訓練の日の局面のラベルを 60 営業日のブロックごとに並べ替えてから、同じ式で局面 × クラスタの値を作る
  （評価の日の局面はそのまま ＝ 切り替わる時期は CG1 と同じで、局面とリターンの対応だけが壊れる）。⚠ 基準線の買い% は 0 ／ 100 ＝ θ 50 の行と比べる。
- leak 対照: LEAK_ 列の断面平均を局面の要約に足す（レジストリの structure）。⚠ 対の相手は局面を使わないので本番と同じ値（差 0）が正しい。
- ⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）: 固有値は上位 3 つ ／ クラスタ 8 個・Ward 法 ／ 縮小の 252 日 ／
  買い% の式 ／ ブロック 60 日 ／ 要約の作れない日（最初の 59 本）と訓練の日が 2 日未満の局面は局面なしの値を使う ／ 訓練に居なかった銘柄は 50（買わない）。
- 学習器（ctx の model）は呼ばない。「クラスタ平均（標本数で縮小）」は識別項目の表記（key_shape の cluster-mean）のための登録だけ。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform
from scipy.stats import norm
from sklearn.mixture import GaussianMixture
from sklearn.preprocessing import StandardScaler

from ail.registry import register

DAILY = "own_ret_1"
WINDOW = 60                # ⚠ 事前固定（レジストリ）。相関の観測期間
KS = (2, 3, 4)             # ⚠ 事前固定（レジストリ）。局面の数の候補（訓練分割の BIC で決める）
N_EIG = 3
N_CLUSTERS = 8
SHRINK_DAYS = 252
BLOCK = 60
MIN_OVERLAP = 60           # 2 銘柄の重なりがこれ未満の相関は 0
MIN_FIT_DAYS = 50          # 要約の作れた訓練の日がこれ未満なら局面を作らない
SEEDS = (0, 1, 2, 3, 4)
INDICATORS = (f"平均相関{WINDOW}日", f"上位{N_EIG}固有値の割合{WINDOW}日")

LEARNER = "クラスタ平均（標本数で縮小）"
REGIME = f"CG1 相関の形の局面ごとに持つクラスタを決める（混合ガウス・クラスタ{N_CLUSTERS}個）"
STATIC = f"CG1 クラスタの平均だけで持つクラスタを決める（局面なし・クラスタ{N_CLUSTERS}個）"
BASELINES = {s: f"局面のラベルを{BLOCK}日ブロックで入れ替えて持つクラスタを決める（シード{s}）" for s in SEEDS}


def _days(ts) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.to_datetime(ts, utc=True)).tz_localize(None)


def _wide(df: pd.DataFrame, col: str) -> pd.DataFrame:
    d = pd.DataFrame({"t": _days(df["ts"]), "s": df["symbol"].astype(str).to_numpy(), "v": df[col].to_numpy(dtype=float)})
    return d.pivot_table(index="t", columns="s", values="v", aggfunc="mean").sort_index()


def corr_shape(block: np.ndarray) -> tuple[float, float]:
    """60 本 × 銘柄 → (平均相関, 上位 3 固有値の割合)。全部の足がそろい、ばらつきのある銘柄だけ。"""
    x = block[:, np.isfinite(block).all(axis=0)]
    x = x[:, x.std(axis=0) > 0]
    n = x.shape[1]
    if n < 2:
        return np.nan, np.nan
    c = np.corrcoef(x, rowvar=False)
    return float((c.sum() - n) / (n * (n - 1))), float(np.linalg.eigvalsh(c)[-N_EIG:].sum() / n)


def day_indicators(df: pd.DataFrame, leak_cols=()) -> pd.DataFrame:
    """日ごとの要約（index ＝ 日）。その日までの直近 WINDOW 本だけを使う。作れない日は欠損。"""
    R = _wide(df, DAILY)
    A = R.to_numpy(dtype=float)
    v = np.full((len(A), 2), np.nan)
    for t in range(WINDOW - 1, len(A)):
        v[t] = corr_shape(A[t - WINDOW + 1: t + 1])
    out = pd.DataFrame(v, index=R.index, columns=list(INDICATORS))
    for c in leak_cols:                                     # ⚠ leak 対照だけ（先の値を局面の要約に混ぜる）
        out[c] = _wide(df, c).mean(axis=1).reindex(out.index)
    return out


def regimes(tr: pd.DataFrame, te: pd.DataFrame, feats, seed: int) -> tuple[pd.Series, pd.Series, dict]:
    """(訓練の日 → 局面, 評価の日 → 局面, 記録)。要約の作れない日は −1。⚠ y を読まない・fit は訓練分割の日だけ。"""
    leak = [c for c in feats if str(c).startswith("LEAK_")]
    ind = day_indicators(pd.concat([tr, te], ignore_index=True), leak)
    Itr, Ite = (ind.reindex(_days(d["ts"]).unique().sort_values()) for d in (tr, te))
    ltr, lte = pd.Series(-1, index=Itr.index), pd.Series(-1, index=Ite.index)
    ok_tr, ok_te = Itr.notna().all(axis=1).to_numpy(), Ite.notna().all(axis=1).to_numpy()
    doc: dict = {"要約": list(ind.columns), "局面の数": 0}
    if ok_tr.sum() < MIN_FIT_DAYS:
        return ltr, lte, {**doc, "注記": "要約の作れた訓練の日が足りない（局面なしの値を使う）"}
    sc = StandardScaler().fit(Itr[ok_tr].to_numpy())
    Z = sc.transform(Itr[ok_tr].to_numpy())
    fits = {k: GaussianMixture(n_components=k, covariance_type="full", n_init=10, random_state=int(seed)).fit(Z) for k in KS}
    bic = {k: float(g.bic(Z)) for k, g in fits.items()}
    k = min(KS, key=lambda x: bic[x])
    ltr[ok_tr] = fits[k].predict(Z)
    if ok_te.any():
        lte[ok_te] = fits[k].predict(sc.transform(Ite[ok_te].to_numpy()))
    doc.update({"局面の数": k, "BIC": {str(a): round(b, 2) for a, b in bic.items()},
                "中心（標準化）": np.round(fits[k].means_, 3).tolist(),
                "訓練の日の局面": {str(r): int((ltr == r).sum()) for r in range(k)},
                "評価の日の局面": {str(r): int((lte == r).sum()) for r in range(k)},
                "訓練の局面の切り替え": int((np.diff(ltr[ok_tr].to_numpy()) != 0).sum()),
                "評価の局面の切り替え": int((np.diff(lte.to_numpy()) != 0).sum())})
    return ltr, lte, doc


def clusters(tr: pd.DataFrame, n: int = N_CLUSTERS) -> dict[str, int]:
    """訓練分割だけで 銘柄 → クラスタの番号（0 始まり）。"""
    W = _wide(tr, DAILY)
    syms = [str(s) for s in W.columns]
    if len(syms) <= n:
        return {s: i for i, s in enumerate(syms)}
    rho = W.corr(min_periods=MIN_OVERLAP).fillna(0.0).to_numpy(copy=True)
    d = np.sqrt(np.clip(2.0 * (1.0 - (rho + rho.T) / 2.0), 0.0, None))
    np.fill_diagonal(d, 0.0)
    lab = fcluster(linkage(squareform(d, checks=False), method="ward"), t=n, criterion="maxclust")
    return {s: int(i) for s, i in zip(syms, np.unique(lab, return_inverse=True)[1])}


def cluster_returns(tr: pd.DataFrame, cl: dict[str, int]) -> pd.DataFrame:
    """日 × クラスタの翌日リターン（訓練分割の y の銘柄平均）。"""
    g = tr["symbol"].astype(str).map(cl)
    d = pd.DataFrame({"t": _days(tr["ts"]), "c": g.to_numpy(), "y": tr["y"].to_numpy(dtype=float)}).dropna()
    return (d.groupby(["t", "c"])["y"].mean().unstack("c").sort_index()
            .reindex(columns=range(max(cl.values()) + 1)))


def pick_pct(C: pd.DataFrame, grand: float) -> np.ndarray:
    """クラスタごとの買い%（C ＝ その局面の 日 × クラスタ）。上位半分（切り上げ）が 50 を超える。"""
    n = C.shape[1]
    if n == 1:
        return np.array([100.0])                            # クラスタが 1 つなら持つ（全部を休む日を作らない）
    D = C.notna().sum().to_numpy(dtype=float)
    mean = C.mean().fillna(grand).to_numpy()
    v = grand + D / (D + SHRINK_DAYS) * (mean - grand)
    se = C.sub(C.mean(axis=1), axis=0).std(ddof=1).to_numpy() / np.sqrt(np.maximum(D, 1.0))
    s = np.sort(v)[::-1]
    top = (n + 1) // 2
    ref = (s[top - 1] + s[top]) / 2.0
    z = np.where(np.isfinite(se), (v - ref) / np.maximum(np.nan_to_num(se), 1e-12), 0.0)
    return 100.0 * norm.cdf(z)


def pct_table(C: pd.DataFrame, ltr: pd.Series, k: int) -> np.ndarray:
    """(局面 k 行 ＋ 局面なし 1 行) × (クラスタ ＋ 訓練に居なかった銘柄の 1 列 ＝ 50)。⚠ 局面 −1 は最後の行に当たる。"""
    grand = float(np.nanmean(C.to_numpy()))
    static = pick_pct(C, grand)
    lab = ltr.reindex(C.index).fillna(-1).to_numpy().astype(int)
    rows = [pick_pct(C[lab == r], grand) if (lab == r).sum() >= 2 else static for r in range(k)]
    T = np.vstack([*rows, static])
    return np.column_stack([T, np.full(len(T), 50.0)])


def rows_pct(T: np.ndarray, te: pd.DataFrame, cl: dict[str, int], lte: pd.Series | None) -> np.ndarray:
    c = te["symbol"].astype(str).map(cl).fillna(-1).to_numpy().astype(int)
    r = np.full(len(te), -1) if lte is None else lte.reindex(_days(te["ts"])).to_numpy().astype(int)
    return T[r, c]


def shuffle_blocks(labels: np.ndarray, rng, block: int = BLOCK) -> np.ndarray:
    """日付順のラベルを block 日ずつに切り、ブロックの順番だけを入れ替える（局面ごとの日数は変わらない）。"""
    parts = [labels[i:i + block] for i in range(0, len(labels), block)]
    return np.concatenate([parts[i] for i in rng.permutation(len(parts))]) if parts else labels.copy()


def _doc(feats, cl: dict[str, int], T: np.ndarray, buy: np.ndarray, with_leak: bool) -> dict:
    sizes = pd.Series(cl).value_counts().sort_index()
    return {"columns": [DAILY] + ([c for c in feats if str(c).startswith("LEAK_")] if with_leak else []),
            "較正": "なし（縮めた値と上位半分の境目の差を標準誤差で割って買い% に）", "学習器": "呼ばない",
            "クラスタの大きさ": {str(i): int(v) for i, v in sizes.items()}, "クラスタ": dict(sorted(cl.items())),
            "局面ごとの買い%（最後の行は局面なし）": np.round(T[:, :-1], 2).tolist(),
            "買い%が50を超える行の割合": round(float((buy > 50).mean()), 4) if len(buy) else None}


def detect_regime(tr, te, feats, ctx):
    cl = clusters(tr)
    ltr, lte, rdoc = regimes(tr, te, feats, int(ctx.get("seed", 0)))
    T = pct_table(cluster_returns(tr, cl), ltr, rdoc["局面の数"])
    buy = rows_pct(T, te, cl, lte)
    return buy, {**rdoc, **_doc(feats, cl, T, buy, True)}


def detect_static(tr, te, feats, ctx):
    """対の相手: 局面を使わない（クラスタも式も同じ）。"""
    cl = clusters(tr)
    T = pct_table(cluster_returns(tr, cl), pd.Series(dtype=float), 0)
    buy = rows_pct(T, te, cl, None)
    return buy, _doc(feats, cl, T, buy, False)


def shuffled_regime(s: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線（数えない）: 訓練の局面のラベルをブロックごとに入れ替える。買い% ＞ 50 なら正（`fold_buy_pct` が 100 ／ 0 にする）。"""
    seed = int(ctx.get("seed", 0))
    cl = clusters(tr)
    ltr, lte, rdoc = regimes(tr, te, feats, seed)
    rng = np.random.default_rng(zlib.crc32(f"{seed}|{s}|{len(ltr)}".encode("utf-8")))
    ok = (ltr >= 0).to_numpy()
    ltr = ltr.copy()
    ltr[ok] = shuffle_blocks(ltr[ok].to_numpy(), rng)
    return rows_pct(pct_table(cluster_returns(tr, cl), ltr, rdoc["局面の数"]), te, cl, lte) - 50.0


@register("model", LEARNER)
def cluster_mean_learner(Xtr, ytr, Xte, ctx):
    """学習器の列の表記のための登録だけ。⚠ 呼ばれたら止める（CG1 は学習器を使わない）。"""
    raise SystemExit(f"⚠ 「{LEARNER}」は学習器ではない（検知器 CG1 の config だけで使う。選別 × モデルの経路に入れない）")


register("detector", REGIME)(detect_regime)
register("detector", STATIC)(detect_static)
for _s, _name in BASELINES.items():
    register("model", _name)(lambda tr, te, feats, ctx, _s=_s: shuffled_regime(_s, tr, te, feats, ctx))
