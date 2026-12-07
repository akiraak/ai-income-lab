"""レジストリ `20261207-boot-vote-hold`（参考あり・枠の内。rules.md 31 章・記録 dev-loop.md）:
1 本のモデルの較正した確率ではなく、**訓練の日付をブロックで引き直した 100 本のモデルの票**（予測リターン > 0 の本数の割合）を買い% にする検知器 BV1 2 本。

- 訓練分割の日付を先頭から 63 営業日ずつのブロックに切る（最後のブロックは短くてよい）。ブロックを重複ありで、ブロックの数と同じ回数だけ引く
  ＝ 標本 1 組。これを 100 組。⚠ 引く単位は日付のブロック ＝ 同じ日の全銘柄は必ず一緒に動く（行 ・ 銘柄ごとには引かない）。
- 各組で学習器（ctx の model ＝ Ridge・既定の強さ・切片あり）を 1 本学び、評価の行の予測リターンが 0 を超えた本数の割合 × 100 ＝ 買い%。
  標準化は訓練分割の全部で 1 度だけ fit する（組ごとには変えない ＝ 票の揺れは係数と切片の揺れだけ）。
- 較正は通さない ・ ベースレートは引かない ・ 出口% は返さない（シミュレーターの既定 ＝ 100 − 買い%。θ 60 なら 60 票を超えたら買い、40 票を切ったら売り、
  間の票では持ち高を変えない）。
- 当てるリターンの期間は 2 種類: 翌日 `y` ／ 先 20 日 `y_fwd_20`。訓練の末尾のパージは分割の側（config の `horizon_min` ＝ 暦 60 日 ＞ 20 営業日。
  対の相手 H3 と同じ）。ラベルが取れない行は訓練から落とす。
- 入力は own 35 列だけ（損切りのための `own_trend*` は見ない ＝ 対の相手の `fwd_columns = "own"` と同じ）。`LEAK_` の列は feats にあればそのまま入る。
- 併記（数えない ・ 採否に使わない ・ 買い% には入らない）: 票の分布と幅 ・ 全訓練で学んだ 1 本の符号との一致率 ・
  票が割れた行（40〜60）と割れない行の翌日リターンの平均。取引回数はシミュレーターの出力（実行の記録）から読む。
⚠ 事前固定（レジストリ）: ブロック 63 営業日 ・ 100 組 ・ シードは config の 1 つ。結果を見て振らない。
⚠ 登録するだけ ＝ この検知器を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler

from ail.features import labels, trend
from ail.registry import register

BLOCK = 63               # ⚠ 事前固定（レジストリ）。ブロックの長さ（営業日）
N_BOOT = 100             # ⚠ 事前固定（レジストリ）。引き直す組の数
SPLIT_BAND = (40.0, 60.0)   # 併記のためだけ: 票が割れた行
TARGETS = {1: "y", 20: f"{labels.SCALE_PREFIX}20"}   # ⚠ 事前固定（レジストリ）。当てるリターンの期間
NAMES = {1: f"BV1 訓練の日付を{BLOCK}日ブロックで引き直した{N_BOOT}本の票（own・翌日・学習）",
         20: f"BV1 訓練の日付を{BLOCK}日ブロックで引き直した{N_BOOT}本の票（own・先20日・学習）"}


def input_columns(feats) -> list[str]:
    cols = [c for c in feats if str(c).startswith("LEAK_")
            or (str(c).startswith("own_") and not str(c).startswith(f"{trend.PREFIX}trend"))]
    if not any(c.startswith("own_") for c in cols):
        raise SystemExit("⚠ BV1: feats に own_ の列が無い")
    return cols


def block_rows(ts, block: int = BLOCK) -> list[np.ndarray]:
    """日付のブロックごとの行の位置。同じ日の行は必ず同じブロックに入る。"""
    t = pd.Index(pd.to_datetime(ts))
    days = t.unique().sort_values()
    blk = np.asarray(days.get_indexer(t), dtype=int) // int(block)
    return [np.flatnonzero(blk == b) for b in range(int(blk.max()) + 1)]


def draw_blocks(n_blocks: int, seed: int, n_boot: int = N_BOOT) -> np.ndarray:
    """(組, 引いたブロックの番号)。重複ありでブロックの数と同じ回数だけ引く。"""
    return np.random.default_rng(int(seed)).integers(0, n_blocks, size=(int(n_boot), n_blocks))


def vote_pct(model, Xtr: pd.DataFrame, ytr: np.ndarray, Xte: pd.DataFrame, rows: list[np.ndarray], draws: np.ndarray, ctx) -> np.ndarray:
    """評価の行ごとの「予測リターン > 0」の票の割合 × 100。"""
    X, cols = Xtr.to_numpy(dtype=float), list(Xtr.columns)
    up = np.zeros(len(Xte), dtype=int)
    for d in draws:
        idx = np.concatenate([rows[b] for b in d])
        pred = model(pd.DataFrame(X[idx], columns=cols), ytr[idx], Xte, ctx)
        up += np.asarray(pred, dtype=float) > 0.0
    return 100.0 * up / len(draws)


def _mean_bp(y: np.ndarray, mask: np.ndarray):
    v = y[mask & np.isfinite(y)]
    return round(float(v.mean()) * 1e4, 3) if len(v) else None


def diagnostics(buy: np.ndarray, full_pred: np.ndarray, te: pd.DataFrame) -> dict:
    """併記（採否に使わない）。⚠ 評価の翌日リターンはここでだけ読む（買い% ができた後）。"""
    if not len(buy):
        return {}
    split = (buy >= SPLIT_BAND[0]) & (buy <= SPLIT_BAND[1])
    out = {"票の幅": round(float(buy.max() - buy.min()), 3),
           "票の分位": {str(q): round(float(np.percentile(buy, q)), 2) for q in (1, 5, 25, 50, 75, 95, 99)},
           "票が100の行の割合": round(float((buy >= 100.0).mean()), 4), "票が0の行の割合": round(float((buy <= 0.0).mean()), 4),
           "1本の符号との一致率": round(float(((buy > 50.0) == (full_pred > 0.0)).mean()), 4),
           "1本の符号が正の行の割合": round(float((full_pred > 0.0).mean()), 4),
           "票が割れた行の割合（40〜60）": round(float(split.mean()), 4)}
    if "y" in te.columns:
        y = te["y"].to_numpy(dtype=float)
        out["翌日リターンの平均bp"] = {"割れた行（40〜60）": _mean_bp(y, split), "割れない行・上（60超）": _mean_bp(y, buy > SPLIT_BAND[1]),
                                  "割れない行・下（40未満）": _mean_bp(y, buy < SPLIT_BAND[0])}
    return out


def detect(w: int, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx):
    """戻り値は (買い% 0〜100・te の行数ぶん・te の行の順, 記録)。"""
    target = TARGETS[w]
    if target not in tr:
        raise SystemExit(f"⚠ {target} がテーブルに無い（`label_scales` に {w} を入れたテーブルを使う）")
    cols = input_columns(feats)
    tr = tr.loc[tr[target].notna().to_numpy()]        # ラベルが取れない行は訓練からだけ落とす
    sc = StandardScaler().fit(tr[cols])
    Xtr = pd.DataFrame(sc.transform(tr[cols]), columns=cols)
    Xte = pd.DataFrame(sc.transform(te[cols]), columns=cols)
    ytr = tr[target].to_numpy(dtype=float)
    rows = block_rows(tr["ts"])
    draws = draw_blocks(len(rows), int(ctx.get("seed", 0)))
    buy = vote_pct(ctx["model"], Xtr, ytr, Xte, rows, draws, ctx)
    full = np.asarray(ctx["model"](Xtr, ytr, Xte, ctx), dtype=float)      # 併記のためだけ（買い% には入らない）
    doc = {"columns": cols, "target": target, "scale": w, "較正": "なし（票の割合がそのまま買い%）", "ブロック長": BLOCK, "組の数": N_BOOT,
           "ブロックの数": len(rows), "訓練の行": int(len(tr)), "訓練の平均リターンbp": round(float(ytr.mean()) * 1e4, 3),
           **diagnostics(buy, full, te)}
    return buy, doc


for _w, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _w=_w: detect(_w, tr, te, feats, ctx))
