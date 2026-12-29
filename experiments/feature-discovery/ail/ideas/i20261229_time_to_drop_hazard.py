"""レジストリ `20261229-time-to-drop-hazard`（参考なし・枠の外。rules.md 31 章・記録 dev-loop.md）:
当てるものを「翌日上がるか」から **「今日の終値から一定幅下がるまで、あと何営業日か」** に変えた検知器 HZ1（離散時間の生存時間モデル）。

- ラベル（行 t）: 終値からの累積リターンが −D 以下に初めて届くまでの営業日数 T（1〜H）。D ＝ A × 直近 20 日の日次 σ × √H（銘柄ごと・行ごと）。
- 打ち切り（censored）: H 日までに届かない行 ／ 訓練分割の終わりまでに決着しない行。後者は、終わりまで観測できた区間にだけ使う。
- ハザード: 経過日数を 4 つの区間（1〜2 ／ 3〜5 ／ 6〜10 ／ 11〜20 日）に分け、「区間の頭まで届いていない行が、その区間で届く」確率を
  own 列のロジスティック回帰で学ぶ。区間ごとに別の回帰 ＝ 区間 × own 列の交互作用を全部持つ 1 本の回帰と同じ形。
  ⚠ 区間に入れるかは「区間の終わりまで終値があるか」だけで決める（届いたかどうかで決めると、訓練の末尾で届いた行だけが残って偏る）。
- H 日を下落なしで過ごす確率 S ＝ ∏(1 − ハザード)。買い% ＝ 100 × σ(logit(S) − logit(S0))（`fwd.center_by_base`）。
  S0 ＝ 訓練の生存率（区間ごとの「届いた割合」から同じ積で作る）。出口% は返さない（100 − 買い% で回る）。
- ⚠ 別の較正（Platt）は掛けない: 出力の直しは S0 を 50 に合わせる 1 段だけ（レジストリの structure のとおり）。

⚠ ステージ 2 で決めた細部（レジストリは「D 1 種類・H 1 種類」とだけ書いている。回す前にここで固定・結果を見て振らない）:
   H ＝ 20 営業日・A ＝ 1.0・σ の観測期間 20 日（`B1` の線の幅と同じ）・区間の切り方は上の 4 つ。
⚠ ラベルは渡された訓練分割の `y` だけで作る。σ_t は y_{t-20}〜y_{t-1}（行 t の終値までに確定したリターン）。
⚠ leak 対照（`LEAK_` の列があるテーブル）のときだけ、本当の残り日数の列 `LEAK_days_to_drop` を 1 本足す（配線の検査。評価の行の `y` を読む）。
   `LEAK_` の列が無ければ、評価の行の `y` は買い% ができた後の併記にだけ使う。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler

from ail.detectors import fwd
from ail.features import labels, trend
from ail.ideas.i20261104_calm_day import LEARNER
from ail.registry import register

NAME = "HZ1 先20日を大きな下落なしで過ごす確率（own・生存時間・学習・土台差）"
HORIZON = 20                                      # ⚠ 事前固定（H）
A = 1.0                                           # ⚠ 事前固定（D の倍率）
SIGMA_WINDOW = 20                                 # ⚠ 事前固定（σ の観測期間）
STAGES = ((1, 2), (3, 5), (6, 10), (11, 20))      # ⚠ 事前固定（経過日数の区間。両端を含む）
MAX_GAP_DAYS = 10                                 # 隣の行と暦でこれより離れたら、そこで観測を打ち切る（データの穴）
LEAK_PREFIX = "LEAK_"
LEAK_TRUE = "LEAK_days_to_drop"


def time_to_drop(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(T, C, σ)。T ＝ −D に初めて届いた営業日数（1〜H・届かなければ 0）／ C ＝ 終値を観測できた営業日数（0〜H）。並びは df と同じ。

    σ が取れない行（銘柄の頭の 20 行）は T ＝ 0・C ＝ 0。⚠ 使うのは渡された df の `y` だけ。
    """
    d = pd.DataFrame({"s": df["symbol"].astype(str).to_numpy(), "t": pd.DatetimeIndex(pd.to_datetime(df["ts"])),
                      "y": df["y"].to_numpy(dtype=float)})
    d = d.sort_values(["s", "t"], kind="stable")          # 添字 ＝ 元の行の位置
    g = d.groupby("s", sort=False)
    sigma = g["y"].transform(lambda s: s.shift(1).rolling(SIGMA_WINDOW).std()).to_numpy(dtype=float)
    ok = np.isfinite(sigma) & (sigma > 0)
    line = -A * np.where(ok, sigma, np.nan) * np.sqrt(HORIZON)
    n = len(d)
    hit, seen = np.zeros(n, dtype=int), np.zeros(n, dtype=int)
    cum, obs, prev = np.zeros(n), ok.copy(), d["t"]
    for k in range(HORIZON):
        yk = g["y"].shift(-k).to_numpy(dtype=float)
        if k:
            tk = g["t"].shift(-k)
            obs &= ((tk - prev).dt.days <= MAX_GAP_DAYS).to_numpy()     # 欠けた先は NaN の比較 ＝ False
            prev = tk
        obs &= np.isfinite(yk)
        cum = cum + np.where(obs, yk, 0.0)
        seen += obs
        hit[obs & (hit == 0) & (cum <= line)] = k + 1                   # σ が取れない行は obs が False
    pos = d.index.to_numpy()
    T, C, S = np.zeros(n, dtype=int), np.zeros(n, dtype=int), np.full(n, np.nan)
    T[pos], C[pos], S[pos] = hit, seen, sigma
    return T, C, S


def stage_rows(T: np.ndarray, C: np.ndarray, stage: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    """(その区間の学習に使う行, その区間で届いたか)。区間の終わりまで観測でき、区間の頭まで届いていない行だけ。"""
    a, b = stage
    return (C >= b) & ((T == 0) | (T >= a)), (T >= a) & (T <= b)


def columns_of(feats) -> list[str]:
    """own の列（＋ leak 対照の `LEAK_` の列）。先のラベルと trend 層の列は見ない。"""
    return [c for c in feats if not str(c).startswith((labels.SCALE_PREFIX, f"{trend.PREFIX}trend"))]


def _remaining(T: np.ndarray) -> np.ndarray:
    return np.where(T > 0, T, HORIZON + 1).astype(float)


def _eval_times(tr: pd.DataFrame, te: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """評価の行の (T, C, σ)。σ の頭 20 日ぶんは訓練の末尾から継ぐ。⚠ 評価の行の `y` を読む ＝ leak 対照と併記だけが呼ぶ。"""
    both = pd.concat([tr[["symbol", "ts", "y"]], te[["symbol", "ts", "y"]]], ignore_index=True)
    return tuple(v[len(tr):] for v in time_to_drop(both))


def _spearman(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0:
        return None
    return round(float(np.corrcoef(pd.Series(a).rank(), pd.Series(b).rank())[0, 1]), 4)


def diagnostics(tr: pd.DataFrame, te: pd.DataFrame, buy: np.ndarray) -> dict:
    """併記（採否に使わない・買い% ができた後に計算する）。残り日数は、評価期間の中で決着した行だけ（届いた ／ H 日を見届けた）。"""
    out: dict = {"持つ割合（買い%＞50）": round(float((buy > 50.0).mean()), 4) if len(buy) else None}
    if "y" not in te or not len(te):
        return out
    T, C, sigma = _eval_times(tr, te)
    done = (T > 0) | (C >= HORIZON)
    out["決着した評価の行"] = int(done.sum())
    out["買い%と本当の残り日数の順位相関"] = _spearman(buy[done], _remaining(T)[done])
    has = np.isfinite(sigma)
    out["買い%とσの順位相関"] = _spearman(buy[has], sigma[has])       # 荒い銘柄を避けるだけの形かを見る
    return out


@register("detector", NAME)
def hz1_time_to_drop(tr, te, feats, ctx):
    """戻り値は (買い% 0〜100・te の行の順, 記録)。"""
    model = ctx["model"]
    if getattr(model, "__ail_name__", None) != LEARNER:
        raise SystemExit(f"⚠ HZ1: 学習器は「{LEARNER}」だけ（出力を logit としてハザードに直すため）")
    cols = columns_of(feats)
    T, C, _ = time_to_drop(tr)
    Ftr, Fte = tr[cols].reset_index(drop=True), te[cols].reset_index(drop=True)
    if any(str(c).startswith(LEAK_PREFIX) for c in cols):              # ⚠ leak 対照だけ
        Ftr[LEAK_TRUE] = _remaining(T)
        Fte[LEAK_TRUE] = _remaining(_eval_times(tr, te)[0])
        cols = [*cols, LEAK_TRUE]
    use = C >= STAGES[0][1]                                            # 最初の区間を見届けた行 ＝ どれかの区間で使う行
    if not use.any():
        raise SystemExit("⚠ HZ1: 訓練分割に、残り日数を観測できる行が無い")
    sc = StandardScaler().fit(Ftr.loc[use, cols])                      # ⚠ 標準化も訓練の内側で fit
    Xtr = pd.DataFrame(sc.transform(Ftr[cols]), columns=cols)
    Xte = pd.DataFrame(sc.transform(Fte[cols]), columns=cols)
    surv, base, stages = np.ones(len(te)), 1.0, []
    for stage in STAGES:
        rows, event = stage_rows(T, C, stage)
        n, rate = int(rows.sum()), float(event[rows].mean()) if rows.any() else 0.0
        if 0.0 < rate < 1.0:
            z = np.asarray(model(Xtr.loc[rows], np.where(event[rows], 1.0, -1.0), Xte, ctx), dtype=float)
            hazard = 1.0 / (1.0 + np.exp(-np.clip(z, -50.0, 50.0)))
        else:
            hazard = np.full(len(te), rate)                            # 片方の答えしか無い区間は割合をそのまま使う
        surv *= 1.0 - hazard
        base *= 1.0 - rate
        stages.append({"区間": f"{stage[0]}〜{stage[1]}日", "行": n, "届いた割合": round(rate, 4)})
    buy = fwd.center_by_base(100.0 * surv, base)
    doc = {"ラベル": f"終値から {A:g}×σ{SIGMA_WINDOW}×√{HORIZON} 下がるまでの営業日数（上限 {HORIZON} 日）", "scale": HORIZON, "columns": cols,
           "訓練の行": int(len(tr)), "学習に使った行": int(use.sum()),
           "訓練の終わりで打ち切った行": int(((T == 0) & (C > 0) & (C < HORIZON)).sum()),
           "区間ごと": stages, "中心化": True, "土台": round(base, 4), "source": "none（較正なし ＝ 訓練の生存率で中心化）",
           "買い%の分位": {f"{q}%": round(float(np.percentile(buy, q)), 3) for q in (5, 50, 95)} if len(buy) else {}}
    return buy, {**doc, **diagnostics(tr, te, buy)}
