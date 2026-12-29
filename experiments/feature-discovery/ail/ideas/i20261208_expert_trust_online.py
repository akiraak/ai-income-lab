"""レジストリ `20261208-expert-trust-online`（参考あり・枠の外。rules.md 31 章・記録 dev-loop.md）:
「常に持つ」と先 5 ／ 10 ／ 20 ／ 40 日ゲート（土台差）の 5 本の重みを、評価期間の中で確定した損益だけで毎日動かす検知器 HG1 2 本。

- エキスパート 5 本 ＝ 「常に持つ」＋ 既存の `fwd.forward_gate(w, center=True)` 4 本（fold の初日に訓練分割で 1 度だけ学ぶ・own 35 列）。
  ゲートの持ち高 ＝ 買い% ＞ 50 なら 1、以外は 0。
- エキスパートの損益（行ごと）＝ 持ち高 × y − 片道 2.5bp × |持ち高の変化|（fold の頭は現金 ＝ シミュレーターと同じ。末尾の清算は入れない）。
- 時間の向き: 行 s の y（s → s＋1 の終値）は、その銘柄の次の行の日に確定する。日 t の重みに使うのは **確定した日が t より前** の損益だけ
  ＝ 欠けの無い銘柄では行 t−2 まで（`refit63` の「確定する日 < 初日」と同じ厳しい側）。
- 重みの更新（Hedge）: w ← w × exp(η × 損益 ÷ σ) を合計 1 に戻し、毎日 1/63 だけ初期値へ戻す（fixed-share）。
  初期値 ＝ 「常に持つ」0.5・ゲート 0.125 ずつ。σ ＝ 訓練分割の y の標準偏差（全銘柄で 1 組 ＝ 日ごとの銘柄平均の ／ 銘柄ごと ＝ その銘柄の）。
  η ＝ √(2 ln N ÷ T)（N ＝ 5 本・T ＝ 63 ＝ 戻す割合 1/63 の平均の長さ。σ で割った損益の二乗の平均を 1 とみたときの理論式）。
- 重みを持つ単位: mkt ＝ 全銘柄で 1 組（その日に届いた損益の銘柄平均で更新）／ sym ＝ 銘柄ごとに 1 組。
- 買い% ＝ 100 × Σ 重み × 持ち高（較正は通さない・出口% は返さない ＝ 100 − 買い% で回る）。
- 基準線（数えない・model として登録）: ① 重みを初期値のまま動かさない 1 本 ② 更新に使う損益の日付を 63 営業日の塊で入れ替えた形 × 単位 2 × シード 5。
  ⚠ ② は評価期間の後ろの損益を前で使う ＝ 比べるためだけの行で、手法ではない。
- 併記（採否に使わない）: 重みの推移 ・「常に持つ」の重みの最小値 ・ 保有日率 ・ 更新前の重みの順位と次の 20 日の損益の順位の相関。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）:
  η の T ＝ 63 ／ 買い% は小数 9 桁に丸める（ゲートが全部休む日に、丸めの誤差だけで 50 の線をまたがないため）／
  基準線の買い% は 0 ／ 100 なので、θ 50 のシミュレーターの持ち高（ちょうど 50 の日は前の日のまま）を写して返す ＝ 比べる相手は θ 50 の行。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない（`fwd.py` は呼ぶだけ）。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from ail.detectors import fwd
from ail.registry import register

WINDOWS = (5, 10, 20, 40)                          # ⚠ 事前固定（レジストリ）
EXPERTS = ("常に持つ", *(f"先{w}日ゲート" for w in WINDOWS))
W0 = np.array([0.5, 0.125, 0.125, 0.125, 0.125])   # ⚠ 事前固定（レジストリ）。重みの初期値
BLOCK = 63                                         # ⚠ 事前固定（レジストリ）。戻す割合 1/63 ・ 入れ替えの塊
SHARE = 1.0 / BLOCK
ETA = float(np.sqrt(2.0 * np.log(len(EXPERTS)) / BLOCK))
COST_BP = 5.0                                      # ⚠ config の cost_bp と同じ（テストが見る）
SEEDS = (0, 1, 2, 3, 4)
AHEAD = 20                                         # 併記: 重みの順位と比べる損益の長さ（営業日）
THETAS = (50, 55, 60)                              # 併記のためだけ（config の θ と同じ）

UNITS = {"mkt": "全銘柄で1組", "sym": "銘柄ごとに1組"}
NAMES = {u: f"HG1 常に持つとゲート4本の重みを確定した損益で毎日動かす（own・学習・土台差・{lab}）" for u, lab in UNITS.items()}
FIXED_NAME = "常に持つとゲート4本の重みを初期値のまま動かさない（own・土台差）"
SHUFFLED = {(u, s): f"重みの更新に使う損益の日付を{BLOCK}日ブロックで入れ替える（{lab}・シード{s}）" for u, lab in UNITS.items() for s in SEEDS}


class Layout:
    """評価の行の並び: 日付の番号・銘柄の番号・銘柄ごとの前の行 ／ 次の行。"""

    def __init__(self, te: pd.DataFrame):
        ts = pd.Index(pd.to_datetime(te["ts"]))
        days = ts.unique().sort_values()
        self.n, self.D = len(te), len(days)
        self.pos = np.asarray(days.get_indexer(ts), dtype=int)
        symbols = te["symbol"].astype(str).to_numpy(dtype=object)
        self.symbols = sorted(set(symbols))
        code = {s: i for i, s in enumerate(self.symbols)}
        self.sym = np.array([code[s] for s in symbols], dtype=int)
        order = np.lexsort((self.pos, self.sym))
        self.prev = np.full(self.n, -1, dtype=int)
        self.next = np.full(self.n, -1, dtype=int)
        same = self.sym[order[1:]] == self.sym[order[:-1]]
        self.prev[order[1:][same]] = order[:-1][same]
        self.next[order[:-1][same]] = order[1:][same]

    def arrival(self) -> np.ndarray:
        """行ごとの「その行の損益を重みに使ってよい最初の日」＝ 確定する日（次の行の日）の翌日。次の行が無ければ −1（使わない）。"""
        return np.where(self.next >= 0, self.pos[self.next] + 1, -1)

    def units(self, unit: str) -> tuple[np.ndarray, int]:
        return (np.zeros(self.n, dtype=int), 1) if unit == "mkt" else (self.sym, len(self.symbols))


def row_gains(H: np.ndarray, y: np.ndarray, lay: Layout) -> np.ndarray:
    """行 × エキスパートの損益（対数リターンの単位）。持ち高 × y − 片道の費用 × 持ち高の変化。"""
    before = np.where((lay.prev >= 0)[:, None], H[lay.prev], 0.0)
    return H * y[:, None] - (COST_BP / 2.0 / 1e4) * np.abs(H - before)


def by_day(g: np.ndarray, when: np.ndarray, unit: np.ndarray, D: int, U: int) -> np.ndarray:
    """日 × 単位 × エキスパートの平均。1 行も無い所は NaN。"""
    ok = (when >= 0) & (when < D) & np.isfinite(g).all(axis=1)
    total, count = np.zeros((D, U, g.shape[1])), np.zeros((D, U))
    np.add.at(total, (when[ok], unit[ok]), g[ok])
    np.add.at(count, (when[ok], unit[ok]), 1.0)
    out = np.full_like(total, np.nan)
    some = count > 0
    out[some] = total[some] / count[some][:, None]
    return out


def shuffle_days(G: np.ndarray, seed: int, block: int = BLOCK) -> np.ndarray:
    """基準線 ②: 損益が届いた日の並びを block 日ずつの塊で入れ替える（全部の単位で同じ入れ替え）。"""
    days = np.flatnonzero(np.isfinite(G).any(axis=(1, 2)))
    if len(days) <= block:
        return G
    parts = [days[i:i + block] for i in range(0, len(days), block)]
    rng = np.random.default_rng(seed)
    order = rng.permutation(len(parts))
    while np.array_equal(order, np.arange(len(parts))):
        order = rng.permutation(len(parts))
    out = G.copy()
    out[days] = G[np.concatenate([parts[i] for i in order])]
    return out


def hedge(G: np.ndarray, sigma: np.ndarray) -> np.ndarray:
    """日 × 単位 × エキスパートの重み。G[t] ＝ 日 t の朝までに届いた（日 t の重みに使ってよい）損益。"""
    D, U, _ = G.shape
    out = np.empty_like(G)
    w = np.tile(W0, (U, 1))
    for t in range(D):
        got = np.isfinite(G[t]).all(axis=1)
        if got.any():
            z = ETA * G[t, got] / sigma[got, None]
            v = w[got] * np.exp(z - z.max(axis=1, keepdims=True))
            w[got] = v / v.sum(axis=1, keepdims=True)
        w = W0 + (1.0 - SHARE) * (w - W0)
        out[t] = w
    return out


def train_sigma(tr: pd.DataFrame, lay: Layout, unit: str) -> np.ndarray:
    """単位ごとの σ（訓練分割の y だけ）。訓練に居ない ／ 動かない銘柄は全部の行の標準偏差。"""
    y = tr["y"].astype(float)
    if unit == "mkt":
        s = np.array([float(y.groupby(tr["ts"]).mean().std(ddof=0))])
    else:
        by = y.groupby(tr["symbol"].astype(str)).std(ddof=0)
        s = np.array([float(by.get(k, np.nan)) for k in lay.symbols])
    whole = float(y.std(ddof=0))
    s = np.where(np.isfinite(s) & (s > 0), s, whole)
    if not (np.isfinite(s).all() and (s > 0).all()):
        raise SystemExit("⚠ HG1: 訓練分割の y の標準偏差が 0 か計算できない")
    return s


def held(buy: np.ndarray, lay: Layout, theta: float = 50.0) -> np.ndarray:
    """シミュレーターと同じ持ち高（買い% ＞ θ で建てる・100 − 買い% ＞ θ で降りる・どちらでもなければ前の日のまま・頭は現金）。"""
    sig = np.where(buy > theta, 1.0, np.where(100.0 - buy > theta, 0.0, np.nan))
    order = np.lexsort((lay.pos, lay.sym))
    p = pd.Series(sig[order]).groupby(lay.sym[order]).ffill().fillna(0.0).to_numpy()
    out = np.empty(len(buy))
    out[order] = p
    return out > 0.5


def experts(tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict) -> tuple[np.ndarray, dict]:
    """(行 × エキスパートの持ち高 0 ／ 1, ゲートごとの記録)。⚠ 評価の y は読まない。"""
    cols, docs = [np.ones(len(te))], {}
    for w in WINDOWS:
        bp, docs[str(w)] = fwd.forward_gate(w, tr, te, feats, {**ctx, "fwd_columns": fwd.COLUMNS_OWN}, center=True)
        cols.append((np.asarray(bp, dtype=float) > 50.0).astype(float))
    return np.column_stack(cols), docs


def combine(H: np.ndarray, W: np.ndarray, lay: Layout, unit: str) -> np.ndarray:
    """買い% ＝ 100 × Σ 重み × 持ち高。"""
    u, _ = lay.units(unit)
    return np.clip(np.round(100.0 * (W[lay.pos, u] * H).sum(axis=1), 9), 0.0, 100.0)


def _weights(unit: str, H: np.ndarray, tr: pd.DataFrame, te: pd.DataFrame, lay: Layout, shuffle: int | None = None):
    """(重み, 行ごとの損益)。⚠ 評価の y を読むのはここだけ ＝ 確定した日の翌日から使う。"""
    if "y" not in te or "y" not in tr:
        raise SystemExit("⚠ HG1: テーブルに y（翌日のリターン）が無い")
    g = row_gains(H, te["y"].to_numpy(dtype=float), lay)
    u, n_units = lay.units(unit)
    G = by_day(g, lay.arrival(), u, lay.D, n_units)
    if shuffle is not None:
        G = shuffle_days(G, shuffle)
    return hedge(G, train_sigma(tr, lay, unit)), g


def rank_corr(W: np.ndarray, P: np.ndarray, ahead: int = AHEAD) -> dict:
    """併記: 日 t の重みの順位と、日 t からの ahead 日の損益の順位の相関（日 × 単位ごとに測って平均）。"""
    D = len(W)
    if D < ahead:
        return {"日×単位の数": 0, "平均": None}
    c = np.concatenate([np.zeros((1, *P.shape[1:])), np.cumsum(np.nan_to_num(P), axis=0)])   # 行の無い日の損益は 0
    future = (c[ahead:] - c[:-ahead]).reshape(-1, P.shape[2])
    now = W[:len(c) - ahead].reshape(-1, W.shape[2])
    # 損益の計算の丸めの誤差で同点が割れないように丸めてから順位にする
    a = rankdata(np.round(now, 12), axis=1)
    b = rankdata(np.round(future, 12), axis=1)
    a, b = a - a.mean(axis=1, keepdims=True), b - b.mean(axis=1, keepdims=True)
    den = np.sqrt((a ** 2).sum(axis=1) * (b ** 2).sum(axis=1))
    use = den > 0
    r = (a * b).sum(axis=1)[use] / den[use]
    return {"日×単位の数": int(use.sum()), "平均": round(float(r.mean()), 4) if len(r) else None}


def diagnostics(unit: str, H: np.ndarray, W: np.ndarray, g: np.ndarray, buy: np.ndarray, lay: Layout) -> dict:
    """併記（採否に使わない・買い% ができた後に計算する）。"""
    u, n_units = lay.units(unit)
    P = by_day(g, lay.pos, u, lay.D, n_units)
    mean = W.mean(axis=1)
    marks = sorted({*range(0, lay.D, BLOCK), lay.D - 1})
    return {"重みの推移（単位の平均）": {str(t): [round(float(x), 4) for x in mean[t]] for t in marks},
            "常に持つの重みの最小値": round(float(W[:, :, 0].min()), 4),
            "常に持つの重みが0.5未満の割合": round(float((np.round(W[:, :, 0], 11) < 0.5).mean()), 4),
            "エキスパートの持つ割合": {e: round(float(H[:, i].mean()), 4) for i, e in enumerate(EXPERTS)},
            "保有日率": {str(th): round(float(held(buy, lay, th).mean()), 4) for th in THETAS},
            f"重みの順位と次の{AHEAD}日の損益の順位の相関": rank_corr(W, P),
            f"重み÷初期値の順位と次の{AHEAD}日の損益の順位の相関": rank_corr(W / W0, P)}


def detect(unit: str, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    """戻り値は (買い% 0〜100・te の行の順, 記録)。"""
    H, gates = experts(tr, te, feats, ctx)
    lay = Layout(te)
    W, g = _weights(unit, H, tr, te, lay)
    buy = combine(H, W, lay, unit)
    doc = {"columns": gates[str(WINDOWS[0])]["columns"], "エキスパート": list(EXPERTS), "重みの単位": UNITS[unit],
           "学習率": round(ETA, 6), "戻す割合": round(SHARE, 6), "source": "none（重みの合成は較正を通さない）", "ゲート": gates}
    return buy, {**doc, **(diagnostics(unit, H, W, g, buy, lay) if len(te) else {})}


def fixed_weights(tr, te, feats, ctx) -> np.ndarray:
    """基準線 ①（数えない）。"""
    H, _ = experts(tr, te, feats, ctx)
    lay = Layout(te)
    return np.where(held(combine(H, np.tile(W0, (lay.D, 1, 1)), lay, "mkt"), lay), 1.0, -1.0)


def shuffled_weights(unit: str, s: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線 ②（数えない）。"""
    H, _ = experts(tr, te, feats, ctx)
    lay = Layout(te)
    seed = zlib.crc32(f"hedge|{int(ctx.get('seed', 0))}|{int(s)}".encode("utf-8"))
    W, _ = _weights(unit, H, tr, te, lay, shuffle=seed)
    return np.where(held(combine(H, W, lay, unit), lay), 1.0, -1.0)


for _u, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _u=_u: detect(_u, tr, te, feats, ctx))
register("model", FIXED_NAME)(fixed_weights)
for (_u, _s), _name in SHUFFLED.items():
    register("model", _name)(lambda tr, te, feats, ctx, _u=_u, _s=_s: shuffled_weights(_u, _s, tr, te, feats, ctx))
