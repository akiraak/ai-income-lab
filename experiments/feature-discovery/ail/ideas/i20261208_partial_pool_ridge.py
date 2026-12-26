"""レジストリ `20261208-partial-pool-ridge`（参考あり・枠の内。rules.md 31 章・記録 dev-loop.md）:
全銘柄共通の係数に、**縮めたグループごとのずれ**を足して先 20 日のリターンを当てる検知器 PP1 2 本（グループ ＝ 銘柄 ／ 相関のクラスタ 8 個）。

- 式: y ＝ a ＋ x・w ＋ a_g ＋ x・d_g。罰 ＝ α‖w‖² ＋ λ Σ_g (a_g² ＋ ‖d_g‖²)（a は罰なし。α ＝ 既存の Ridge の既定 1.0）。
  x とグループの指示変数の積を列に足した 1 本の Ridge と同じ解を、グループごとの積和行列から解く（テストが sklearn の Ridge と照合する）。
- λ（ずれの罰）は訓練の行だけから式で 1 つに決める:
  訓練の日付を前半と後半に割り（前半の末尾は 20 営業日落とす ＝ ラベルが後半にかからない）、半分ごとに共通の Ridge の残差へグループごとに
  同じ α の Ridge を当ててずれを求める。グループの間の平均を列ごとに引いてから、全部のグループ × 係数（切片を含む）で
  比 r ＝ 前半と後半の積の平均（共分散）÷ 前半と後半の二乗の平均（分散）。
  n 行で求めたずれの縮める割合 n ／ (n ＋ λ) が r になる λ ＝ n (1 − r) ／ r（n ＝ 半分の中の 1 グループの平均の行数）。α を下回らせない。
  共分散が 0 以下 ＝ ずれは 0 ＝ 既存の H3（共通だけ）と同じ呼び出しに戻る。
- 較正: 既存のゲートと同じ（`scale._fit_calibration` ＝ 訓練の末尾 1 割・20 営業日パージ）。クラスタと λ も較正の頭だけで決め直す。
  ベースレートは引かない・出口% は返さない。訓練の末尾のパージは分割の側（config の `horizon_min` ＝ 暦 60 日 ＞ 20 営業日。対の相手 H3 と同じ）。
- クラスタ: 訓練の行の `own_ret_1` の相関 → Ward 法で 8 個（CG1 の `clusters` と同じ関数）。
- 基準線（数えない・シード 5）: クラスタのラベルを銘柄の間で入れ替えて同じ計算。⚠ 基準線の買い% は 0 ／ 100 ＝ θ 50 の行と比べる。
- 併記（数えない・採否に使わない・買い% ができた後に計算する）: λ と比・共通だけに戻ったか・前半と後半のずれの相関・訓練と評価期間のずれの相関
  （係数と切片を分ける）・予測値の中の共通 ／ 切片のずれ ／ 係数のずれの大きさ・同じ日の買い% の銘柄間の幅。保有日率はシミュレーターの出力から読む。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）: λ の式の形・λ の下限 α・
  半分のどちらかで行数が係数の数の 2 倍に届かないグループは λ の計算に使わない（残りが 2 つ未満なら共通だけ）・訓練に居ないグループのずれは 0。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler

from ail.detectors.scale import _fit_calibration
from ail.features import labels, trend
from ail.ideas import i20261207_corr_regime_cluster as cg
from ail.registry import register

W = 20                                   # ⚠ 事前固定（レジストリ）。先の期間
TARGET = f"{labels.SCALE_PREFIX}{W}"
N_CLUSTERS = 8                           # ⚠ 事前固定（レジストリ）
SEEDS = (0, 1, 2, 3, 4)
DAILY = cg.DAILY

NAMES = {"sym": f"PP1 共通の係数に縮めた銘柄ごとのずれを足す（own・先{W}日・学習）",
         "clu": f"PP1 共通の係数に縮めたクラスタごとのずれを足す（own・先{W}日・学習・クラスタ{N_CLUSTERS}個）"}
BASELINES = {s: f"クラスタのラベルを銘柄の間で入れ替えて縮めたずれを足す（先{W}日・シード{s}）" for s in SEEDS}


def input_columns(feats) -> list[str]:
    """own 35 列（＋ leak 対照の列）。対の相手 H3 の `fwd_columns = "own"` と同じ。"""
    cols = [c for c in feats if str(c).startswith("LEAK_")
            or (str(c).startswith("own_") and not str(c).startswith(f"{trend.PREFIX}trend"))]
    if DAILY not in cols:
        raise SystemExit(f"⚠ PP1: feats に {DAILY} が無い（own 層のテーブルを使う）")
    return cols


# ---------------------------------------------------------------- 解く


def design(X) -> np.ndarray:
    """先頭に切片の列を足す。"""
    X = np.asarray(X, dtype=float)
    return np.column_stack([np.ones(len(X)), X])


def grams(Z: np.ndarray, y: np.ndarray, g: np.ndarray, n_groups: int):
    """グループごとの (Z'Z, Z'y, 行数)。"""
    p = Z.shape[1]
    S, c, n = np.zeros((n_groups, p, p)), np.zeros((n_groups, p)), np.zeros(n_groups, dtype=int)
    for k in range(n_groups):
        idx = np.flatnonzero(g == k)
        Zk = Z[idx]
        S[k], c[k], n[k] = Zk.T @ Zk, Zk.T @ y[idx], len(idx)
    return S, c, n


def _common_penalty(p: int, alpha: float) -> np.ndarray:
    d = np.full(p, float(alpha))
    d[0] = 0.0                           # 切片 a は罰なし（sklearn の Ridge と同じ）
    return np.diag(d)


def raw_deviations(S: np.ndarray, c: np.ndarray, alpha: float) -> np.ndarray:
    """共通の Ridge の残差に、グループごとに同じ α の Ridge を当てたずれ（グループ × [切片, 係数…]）。"""
    p = S.shape[1]
    beta = np.linalg.solve(_common_penalty(p, alpha) + S.sum(axis=0), c.sum(axis=0))
    return np.linalg.solve(S + float(alpha) * np.eye(p), (c - S @ beta)[..., None])[..., 0]


def solve_pooled(S: np.ndarray, c: np.ndarray, lam: float, alpha: float):
    """(共通 [a, w], ずれ [グループ × (a_g, d_g)])。ずれを消去した正規方程式を解く。"""
    p = S.shape[1]
    K = S + float(lam) * np.eye(p)
    M = float(lam) * np.linalg.inv(K)
    beta = np.linalg.solve(_common_penalty(p, alpha) + (M @ S).sum(axis=0), np.einsum("gij,gj->i", M, c))
    return beta, np.linalg.solve(K, (c - S @ beta)[..., None])[..., 0]


def _corr(a, b):
    a, b = np.ravel(a), np.ravel(b)
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0:
        return None
    return round(float(np.corrcoef(a, b)[0, 1]), 4)


def _center(D: np.ndarray) -> np.ndarray:
    return D - D.mean(axis=0)


def penalty(Z: np.ndarray, y: np.ndarray, g: np.ndarray, n_groups: int, days, alpha: float):
    """(λ, 記録)。λ が None ＝ 共通だけに戻る。days ＝ 行ごとの日付（訓練の行だけを渡す）。"""
    t = pd.Index(days)
    uniq = t.unique().sort_values()
    pos = np.asarray(uniq.get_indexer(t), dtype=int)
    mid = len(uniq) // 2
    # ⚠ 前半の末尾 W 営業日は落とす（先 W 日のラベルが後半にかかる）
    halves = [grams(Z[m], y[m], g[m], n_groups) for m in (pos < mid - W, pos >= mid)]
    N = [h[2] for h in halves]
    ok = np.minimum(N[0], N[1]) >= 2 * Z.shape[1]
    doc: dict = {"λの計算に使ったグループ": int(ok.sum()), "グループの数": int(n_groups)}
    if ok.sum() < 2:                              # ⚠ ずれを解く前に見る（行の無い半分は解けない）
        return None, {**doc, "λ": None, "共通だけ": True, "注記": "前半と後半の両方に行の足りるグループが 2 つ無い"}
    A, B = (_center(raw_deviations(S, c, alpha)[ok]) for S, c, _ in halves)
    cov = float((A * B).mean())
    var = float(((A ** 2).mean() + (B ** 2).mean()) / 2.0)
    r = cov / var if var > 0 else 0.0
    doc.update({"共分散÷分散": round(r, 5), "前半と後半のずれの相関": {"係数": _corr(A[:, 1:], B[:, 1:]), "切片": _corr(A[:, 0], B[:, 0])}})
    if not r > 0:
        return None, {**doc, "λ": None, "共通だけ": True}
    n_bar = float(np.mean([N[0][ok].mean(), N[1][ok].mean()]))
    lam = max(n_bar * (1.0 - r) / r, float(alpha))
    return lam, {**doc, "λ": round(lam, 3), "半分の中の1グループの平均の行数": round(n_bar, 1), "共通だけ": False}


# ---------------------------------------------------------------- グループ


def groups_of(kind: str, frame: pd.DataFrame, shuffle: int | None = None, seed: int = 0) -> dict[str, int]:
    """銘柄 → グループの番号（0 始まり）。frame ＝ 訓練の行の ts ・ symbol ・ own_ret_1 だけ。"""
    if kind == "sym":
        return {s: i for i, s in enumerate(sorted(frame["symbol"].astype(str).unique()))}
    m = cg.clusters(frame, N_CLUSTERS)
    if shuffle is None:
        return m
    syms = sorted(m)
    rng = np.random.default_rng(zlib.crc32(f"ppool|{seed}|{shuffle}".encode("utf-8")))
    vals = rng.permutation([m[s] for s in syms])            # クラスタの大きさは変えずに、どの銘柄が入るかだけを入れ替える
    return {s: int(v) for s, v in zip(syms, vals)}


def codes(symbols, m: dict[str, int]) -> np.ndarray:
    """行ごとのグループの番号。訓練に居なかった銘柄は −1（ずれ 0）。"""
    return np.array([m.get(str(s), -1) for s in symbols], dtype=int)


class PooledModel:
    """学習器と同じ形 `(X, y, Xv, ctx) → 予測`。⚠ 行の銘柄と日付は X の添字（訓練 0〜・評価はその後ろ）で引く。"""

    def __init__(self, kind: str, symbols: np.ndarray, days: pd.DatetimeIndex, shuffle: int | None = None):
        self.kind, self.symbols, self.days, self.shuffle = kind, symbols, days, shuffle
        self.fits: list[dict] = []       # 呼ばれた順（較正 → 本番）

    def __call__(self, X: pd.DataFrame, y, Xv: pd.DataFrame, ctx: dict) -> np.ndarray:
        i, iv = X.index.to_numpy(), Xv.index.to_numpy()
        y, alpha = np.asarray(y, dtype=float), float(ctx.get("alpha", 1.0))
        frame = pd.DataFrame({"ts": self.days[i], "symbol": self.symbols[i], DAILY: X[DAILY].to_numpy()})
        m = groups_of(self.kind, frame, self.shuffle, int(ctx.get("seed", 0)))
        g, n_groups = codes(self.symbols[i], m), max(m.values()) + 1
        Z = design(X)
        lam, doc = penalty(Z, y, g, n_groups, self.days[i], alpha)
        fit = {"doc": doc, "groups": m, "n_groups": n_groups, "parts": None}
        self.fits.append(fit)
        if lam is None:                  # ⚠ 共通だけ ＝ 既存の H3 と同じ学習器の同じ呼び出し
            return np.asarray(ctx["model"](X, y, Xv, ctx), dtype=float)
        S, c, _ = grams(Z, y, g, n_groups)
        beta, b = solve_pooled(S, c, lam, alpha)
        Zv = design(Xv)
        bv = np.vstack([b, np.zeros(b.shape[1])])[codes(self.symbols[iv], m)]     # −1 ＝ 最後の行 ＝ ずれ 0
        common, icpt, slope = Zv @ beta, bv[:, 0], (Zv[:, 1:] * bv[:, 1:]).sum(axis=1)
        fit["parts"] = {"共通": common, "切片のずれ": icpt, "係数のずれ": slope}
        return common + icpt + slope


# ---------------------------------------------------------------- 検知器


def _predict(kind: str, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict, shuffle: int | None = None):
    if TARGET not in tr:
        raise SystemExit(f"⚠ {TARGET} がテーブルに無い（`label_scales` に {W} を入れたテーブルを使う）")
    cols = input_columns(feats)
    tr = tr.loc[tr[TARGET].notna().to_numpy()]              # ラベルが取れない行は訓練からだけ落とす
    sc = StandardScaler().fit(tr[cols])
    n = len(tr)
    Xtr = pd.DataFrame(sc.transform(tr[cols]), columns=cols)
    Xte = pd.DataFrame(sc.transform(te[cols]), columns=cols, index=pd.RangeIndex(n, n + len(te)))
    ytr = tr[TARGET].to_numpy(dtype=float)
    symbols = np.concatenate([tr["symbol"].astype(str).to_numpy(dtype=object), te["symbol"].astype(str).to_numpy(dtype=object)])
    model = PooledModel(kind, symbols, cg._days(tr["ts"]).append(cg._days(te["ts"])), shuffle)
    cal = _fit_calibration(model, Xtr, ytr, tr["ts"], W, ctx)     # ⚠ 既存のゲートと同じ較正（末尾 1 割・W 営業日パージ）
    buy = cal.buy_pct(model(Xtr, ytr, Xte, ctx))
    return buy, {"cols": cols, "Xtr": Xtr, "Xte": Xte, "ytr": ytr, "cal": cal, "model": model}


def diagnostics(st: dict, te: pd.DataFrame, buy: np.ndarray, ctx: dict) -> dict:
    """併記（採否に使わない）。⚠ 評価期間のラベルはここでだけ読む（買い% ができた後）。"""
    fit, model = st["model"].fits[-1], st["model"]
    out: dict = {}
    if fit["parts"] is not None and len(te):
        out["予測値の中の標準偏差bp"] = {k: round(float(np.std(v)) * 1e4, 3) for k, v in fit["parts"].items()}
    if len(te):
        by = pd.Series(buy).groupby(pd.to_datetime(te["ts"]).to_numpy())
        out["同じ日の買い%の銘柄間の幅"] = {"最大−最小の平均": round(float((by.max() - by.min()).mean()), 3),
                                    "標準偏差の平均": round(float(by.std(ddof=0).mean()), 3)}
    if TARGET in te and len(te):
        ok = te[TARGET].notna().to_numpy()
        alpha, m, k = float(ctx.get("alpha", 1.0)), fit["groups"], fit["n_groups"]
        n = len(st["Xtr"])
        S1, c1, n1 = grams(design(st["Xtr"]), st["ytr"], codes(model.symbols[:n], m), k)
        g2 = codes(model.symbols[n:], m)
        ok = ok & (g2 >= 0)
        S2, c2, n2 = grams(design(st["Xte"])[ok], te[TARGET].to_numpy(dtype=float)[ok], g2[ok], k)
        use = np.minimum(n1, n2) >= 2 * S1.shape[1]
        doc = {"グループ": int(use.sum()), "係数": None, "切片": None}
        if use.sum() >= 2:
            A, B = _center(raw_deviations(S1, c1, alpha)[use]), _center(raw_deviations(S2, c2, alpha)[use])
            doc.update({"係数": _corr(A[:, 1:], B[:, 1:]), "切片": _corr(A[:, 0], B[:, 0])})
        out["訓練と評価期間のずれの相関"] = doc
    return out


def detect(kind: str, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    """戻り値は (買い% 0〜100・te の行数ぶん・te の行の順, 記録)。"""
    buy, st = _predict(kind, tr, te, feats, ctx)
    calib, main = st["model"].fits[0], st["model"].fits[-1]
    doc = {"scale": W, "target": TARGET, "columns": st["cols"], "ずれの単位": {"sym": "銘柄", "clu": "クラスタ"}[kind],
           "訓練の行": int(len(st["ytr"])), "上がる割合": round(float((st["ytr"] > 0).mean()), 4), **st["cal"].doc,
           "ずれの罰": main["doc"], "ずれの罰（較正の頭）": calib["doc"], **diagnostics(st, te, buy, ctx)}
    if kind == "clu":
        doc["クラスタ"] = dict(sorted(main["groups"].items()))
    return buy, doc


def shuffled(s: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線（数えない）。買い% ＞ 50 なら正（`fold_buy_pct` が 100 ／ 0 にする）。"""
    return _predict("clu", tr, te, feats, ctx, shuffle=s)[0] - 50.0


for _kind, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _kind=_kind: detect(_kind, tr, te, feats, ctx))
for _s, _name in BASELINES.items():
    register("model", _name)(lambda tr, te, feats, ctx, _s=_s: shuffled(_s, tr, te, feats, ctx))
