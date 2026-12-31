"""レジストリ `20261230-recovery-time-hazard`（参考なし・枠の外。rules.md 31 章・記録 dev-loop.md）:
当てるものを「翌日上がるか」から **「直近 60 日の高値を取り戻すまで、あと何営業日か」** に変えた検知器 RT1（離散時間の生存時間モデル）。

- 状態（行 t・その日までの足だけ）: `own_ret_1` を銘柄ごとに累積した対数価格 P。高値 ＝ 過去 60 営業日（当日を含む）の P の最大。
  下落率 ＝ P − 高値（0 以下）／ 経過日数 ＝ その高値を付けてからの営業日数。高値の位置にいる行は 0 ・ 0。
- ラベル: 翌日以降の終値が、行 t の高値に初めて届く（以上になる）までの営業日数 T（1〜20）。高値の位置にいる行も同じ定義。
- 打ち切り（censored）: 20 日までに届かない行 ／ 訓練分割の終わりまでに届いていない行。後者は捨てず、終わりまで観測できた区間にだけ使う。
- ハザード: 経過日数を 5 つの区間（1 ／ 2〜3 ／ 4〜7 ／ 8〜12 ／ 13〜20 日）に分け、行 × 区間を縦に積んで **ロジスティック回帰 1 本** で
  「区間の頭まで届いていない行が、その区間で届く」確率を学ぶ。入力 ＝ own の列 ＋ 下落率 ＋ 経過日数 ＋ 区間のダミー変数。
  ⚠ 区間に入れるかは「区間の終わりまで終値があるか」だけで決める（`HZ1` の `stage_rows` と同じ関数）。
- 20 日以内に取り戻す確率 p ＝ 1 − ∏(1 − ハザード)。買い% ＝ logit(p) を訓練分割の内側の holdout で Platt 較正した値。出口% は返さない（100 − 買い%）。
- 較正の holdout: 20 日先まで観測できた訓練の行の末尾 10%（`date_holdout`・20 営業日ぶんパージ）。頭の学習のラベルは頭の期間の終値だけで作り直す。
- 基準線（数えない・登録は model）: 入力を下落率だけにした同じハザード・同じ較正。

⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）: 区間の切り方 ／ own の列も入力に入れる
  （対の相手が「同じ列の own × Ridge」なので）／ 高値は終値で測る ／ 訓練は 60 日分の足がそろった行だけ（評価の行は、足りなければあるだけの足で測る）。
⚠ 訓練と評価の間でパージされた 1 営業日はテーブルから落ちている ＝ 評価期間の頭の 60 日は、その 1 日のリターンを飛ばして訓練の末尾から継ぐ。
⚠ ラベルは終値（`own_ret_1`）だけから作る ＝ `y` は 1 度も読まない。評価の行の先の足を読むのは、買い% ができた後の併記と leak 対照だけ。
⚠ leak 対照（`LEAK_` の列があるテーブル）のときだけ、本当の残り日数の列 `LEAK_days_to_recover` を 1 本足す（配線の検査）。
⚠ 登録するだけ ＝ この検知器 ・ 学習器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler

from ail.ideas.i20261104_calm_day import logistic
from ail.ideas.i20261207_corr_regime_cluster import _days
from ail.ideas.i20261229_time_to_drop_hazard import MAX_GAP_DAYS, columns_of, stage_rows
from ail.models import calibrate
from ail.models.holdout import date_holdout
from ail.registry import register

NAME = "RT1 直近60日の高値を先20日で取り戻す確率（own・生存時間・学習・較正）"
LEARNER = "離散時間ハザードのロジスティック回帰"
DEPTH_ONLY = "下落率だけで高値を取り戻す確率を当てる（先20日・生存時間）"

DAILY = "own_ret_1"
WINDOW = 60                                                  # ⚠ 事前固定（レジストリ）
HORIZON = 20                                                 # ⚠ 事前固定（レジストリ）。較正のパージも同じ
STAGES = ((1, 1), (2, 3), (4, 7), (8, 12), (13, 20))         # ⚠ 事前固定（ステージ 2。両端を含む）
EPS = 1e-9                                                   # 累積の丸め誤差（対数価格）
DEPTH, AGE = "高値からの下落率", "高値からの経過日数"
LEAK_PREFIX = "LEAK_"
LEAK_TRUE = "LEAK_days_to_recover"


@register("model", LEARNER)
def hazard_logistic(Xtr, ytr, Xte, ctx):
    """行 × 区間を縦に積んだテーブルに掛けるロジスティック回帰（中身は「ロジスティック回帰」と同じ関数。返すのは決定関数）。"""
    return logistic(Xtr, ytr, Xte, ctx)


def drawdown_state(df: pd.DataFrame) -> pd.DataFrame:
    """行ごとの s ・ t ・ P（対数価格）・ H（高値）・ dd ・ age ・ n（その銘柄の何本目の足か）。並びは df と同じ・その日までの足だけを使う。"""
    d = pd.DataFrame({"s": df["symbol"].astype(str).to_numpy(), "t": _days(df["ts"]), "r": df[DAILY].to_numpy(dtype=float)})
    d = d.sort_values(["s", "t"], kind="stable")             # 添字 ＝ 元の行の位置
    d["P"] = d["r"].fillna(0.0).groupby(d["s"], sort=False).cumsum()
    g = d.groupby("s", sort=False)["P"]
    d["H"] = g.transform(lambda s: s.rolling(WINDOW, min_periods=1).max())
    d["age"] = g.transform(lambda s: s.rolling(WINDOW, min_periods=1).apply(lambda w: float(np.argmax(w[::-1])), raw=True))
    d["dd"] = d["P"] - d["H"]
    d["n"] = d.groupby("s", sort=False).cumcount() + 1
    return d.sort_index()


def recovery_days(state: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """(T, C)。T ＝ 高値に初めて届いた営業日数（1〜20・届かなければ 0）／ C ＝ 先の終値を観測できた営業日数（0〜20）。並びは state と同じ。

    ⚠ 先の終値は渡された state の行だけ ＝ 訓練の行だけを渡せば、訓練の終わりより後の終値は入らない。
    """
    d = state[["s", "t", "P", "H"]].reset_index(drop=True).sort_values(["s", "t"], kind="stable")
    g = d.groupby("s", sort=False)
    n = len(d)
    hit, seen, obs = np.zeros(n, dtype=int), np.zeros(n, dtype=int), np.ones(n, dtype=bool)
    line, prev = d["H"].to_numpy(dtype=float) - EPS, d["t"]
    for k in range(1, HORIZON + 1):
        tk, pk = g["t"].shift(-k), g["P"].shift(-k).to_numpy(dtype=float)
        obs = obs & ((tk - prev).dt.days <= MAX_GAP_DAYS).to_numpy()      # 欠けた先は NaN の比較 ＝ False
        prev = tk
        seen += obs.astype(int)
        hit[obs & (hit == 0) & (pk >= line)] = k
    pos = d.index.to_numpy()
    T, C = np.zeros(n, dtype=int), np.zeros(n, dtype=int)
    T[pos], C[pos] = hit, seen
    return T, C


def _remaining(T: np.ndarray) -> np.ndarray:
    return np.where(T > 0, T, HORIZON + 1).astype(float)


def _logit(p: np.ndarray) -> np.ndarray:
    q = np.clip(np.asarray(p, dtype=float), 1e-6, 1.0 - 1e-6)
    return np.log(q / (1.0 - q))


def _with_stage(X: np.ndarray, j: int) -> np.ndarray:
    """入力 ＋ 区間のダミー変数（最初の区間が基準 ＝ 全部 0）。"""
    D = np.zeros((len(X), len(STAGES) - 1))
    if j:
        D[:, j - 1] = 1.0
    return np.hstack([X, D])


def recover_prob(model, X: np.ndarray, T: np.ndarray, C: np.ndarray, Xnew: np.ndarray, ctx) -> tuple[np.ndarray, list[dict]]:
    """行 × 区間を積んで 1 本だけ fit → 新しい行が 20 日以内に取り戻す確率。"""
    parts, events, doc = [], [], []
    for j, stage in enumerate(STAGES):
        rows, event = stage_rows(T, C, stage)
        parts.append(_with_stage(X[rows], j))
        events.append(event[rows])
        doc.append({"区間": f"{stage[0]}〜{stage[1]}日", "行": int(rows.sum()),
                    "届いた割合": round(float(event[rows].mean()), 4) if rows.any() else None})
    ev = np.concatenate(events)
    if not len(ev):
        raise SystemExit("⚠ RT1: 訓練分割に、残り日数を観測できる行が無い")
    if ev.all() or not ev.any():
        return np.full(len(Xnew), float(ev.all())), doc                   # 片方の答えしか無ければ学べない
    names = [f"x{i}" for i in range(parts[0].shape[1])]
    Xte = np.vstack([_with_stage(Xnew, j) for j in range(len(STAGES))])
    z = np.asarray(model(pd.DataFrame(np.vstack(parts), columns=names), np.where(ev, 1.0, -1.0),
                         pd.DataFrame(Xte, columns=names), ctx), dtype=float)
    hazard = (1.0 / (1.0 + np.exp(-np.clip(z, -50.0, 50.0)))).reshape(len(STAGES), len(Xnew))
    return 1.0 - np.prod(1.0 - hazard, axis=0), doc


def _states(tr: pd.DataFrame, te: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    c = ["symbol", "ts", DAILY]
    both = drawdown_state(pd.concat([tr[c], te[c]], ignore_index=True))
    return both, both.iloc[:len(tr)].reset_index(drop=True), both.iloc[len(tr):].reset_index(drop=True)


def forecast(Ftr: pd.DataFrame, Fte: pd.DataFrame, str_: pd.DataFrame, ctx) -> tuple[np.ndarray, np.ndarray, dict]:
    """(買い%, 較正の前の確率, 記録)。Ftr ・ Fte ＝ 入力、str_ ＝ 訓練の行の状態。⚠ 標準化・学習・較正は訓練分割だけ。"""
    model = ctx["model"]
    if getattr(model, "__ail_name__", None) != LEARNER:
        raise SystemExit(f"⚠ RT1: 学習器は「{LEARNER}」だけ（出力を logit としてハザードに直すため）")
    T, C = recovery_days(str_)
    full = (str_["n"] >= WINDOW).to_numpy()
    lab = np.flatnonzero(full & (C >= HORIZON))                           # 20 日先まで見届けた行 ＝ 較正に使える行
    if not len(lab):
        raise SystemExit("⚠ RT1: 訓練分割に、20 日先まで観測できる行が無い")
    sc = StandardScaler().fit(Ftr.loc[full])                              # ⚠ 標準化も訓練の内側で fit
    X, Xte = sc.transform(Ftr), sc.transform(Fte)
    target = np.where(T > 0, 1.0, -1.0)
    days = str_["t"]
    split = date_holdout(days.iloc[lab], label_bars=HORIZON)
    if split is None:                                                     # 訓練が薄い: in-sample の過信ごと source に残す
        p_in, _ = recover_prob(model, X[full], T[full], C[full], X[lab], ctx)
        cal = calibrate.fit_from_predictions(_logit(p_in), target[lab], "train")
    else:
        head, hold = lab[split[0]], lab[split[1]]
        early = (days <= days.iloc[head].max()).to_numpy()                # 頭の期間の行。ラベルもこの期間の終値だけで作り直す
        Th, Ch = recovery_days(str_.loc[early])
        ok = full[early]
        p_in, _ = recover_prob(model, X[early][ok], Th[ok], Ch[ok], X[hold], ctx)
        cal = calibrate.fit_from_predictions(_logit(p_in), target[hold], "holdout")
    p, stages = recover_prob(model, X[full], T[full], C[full], Xte, ctx)
    doc = {"訓練の行": int(len(Ftr)), "学習に使った行": int((full & (C >= STAGES[0][1])).sum()),
           "訓練の終わりで打ち切った行": int((full & (T == 0) & (C < HORIZON)).sum()),
           "20日以内に取り戻した割合（訓練）": round(float((target[lab] > 0).mean()), 4), "区間ごと": stages, **cal.doc}
    return np.asarray(cal.buy_pct(_logit(p)), dtype=float), p, doc


def depth_only(str_: pd.DataFrame, ste: pd.DataFrame, ctx) -> np.ndarray:
    """基準線の買い%（入力は下落率 1 本だけ）。"""
    return forecast(pd.DataFrame({DEPTH: str_["dd"]}), pd.DataFrame({DEPTH: ste["dd"]}), str_, ctx)[0]


def _auc(up: np.ndarray, score: np.ndarray) -> float | None:
    if not len(up) or up.all() or not up.any():
        return None
    return round(float(roc_auc_score(up, score)), 4)


@register("detector", NAME)
def rt1_recovery(tr, te, feats, ctx):
    """戻り値は (買い% 0〜100・te の行の順, 記録)。"""
    both, str_, ste = _states(tr, te)
    cols = columns_of(feats)
    Ftr, Fte = tr[cols].reset_index(drop=True), te[cols].reset_index(drop=True)
    for F, s in ((Ftr, str_), (Fte, ste)):
        F[DEPTH], F[AGE] = s["dd"].to_numpy(), s["age"].to_numpy()
    cols = [*cols, DEPTH, AGE]
    Te, Ce = (v[len(tr):] for v in recovery_days(both))                   # ⚠ 評価の行の先の足を読む ＝ leak 対照と併記だけが使う
    if any(str(c).startswith(LEAK_PREFIX) for c in cols):                 # ⚠ leak 対照だけ
        Ftr[LEAK_TRUE], Fte[LEAK_TRUE] = _remaining(recovery_days(str_)[0]), _remaining(Te)
        cols = [*cols, LEAK_TRUE]
    buy, p, doc = forecast(Ftr[cols], Fte[cols], str_, ctx)
    # 併記（採否に使わない・買い% ができた後に計算する）
    base = depth_only(str_, ste, ctx)
    seen = Ce >= HORIZON
    doc = {"ラベル": f"直近 {WINDOW} 日の高値（終値）を取り戻すまでの営業日数（上限 {HORIZON} 日）", "scale": HORIZON, "columns": cols, **doc,
           "休む行の割合（買い% ≤ 50）": round(float((buy <= 50.0).mean()), 4) if len(buy) else None,
           "下落率だけの形の休む行の割合": round(float((base <= 50.0).mean()), 4) if len(buy) else None,
           "下落率だけの形と休む ／ 持つが一致する行の割合": round(float(((buy <= 50.0) == (base <= 50.0)).mean()), 4) if len(buy) else None,
           "AUC（評価・20日以内に取り戻すか）": _auc(Te[seen] > 0, p[seen]),
           "AUC（評価・下落率だけ）": _auc(Te[seen] > 0, ste["dd"].to_numpy()[seen]),
           "買い%の分位": {f"{q}%": round(float(np.percentile(buy, q)), 3) for q in (5, 50, 95)} if len(buy) else {}}
    return buy, doc


@register("model", DEPTH_ONLY)
def depth_only_baseline(tr, te, feats, ctx):
    """基準線（数えない）: 戻り値は買い% − 50（呼ぶ側が 0 より大きければ持つに直す）。"""
    _both, str_, ste = _states(tr, te)
    return depth_only(str_, ste, ctx) - 50.0
