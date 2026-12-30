"""レジストリ `20261230-hedge-gates-long-warm`（参考あり・枠の内。rules.md 31 章・記録 dev-loop.md）:
重みを毎日動かすゲート HG1（全銘柄で 1 組）を 1995 年からの長いテーブルに当て、「買い始めの遅れ」の分を切り離す検知器 HG2（始め方 2 種類）。

- 重み・持ち高・損益・買い% は `i20261208_expert_trust_online`（HG1）の部品をそのまま呼ぶ（エキスパート 5 本・初期の重み・学習率・戻す割合 1/63 は同じ）。
- 先 5 ／ 10 ／ 20 ／ 40 日のラベル: 借りるテーブルには 20 日しか無いので、4 本とも訓練分割の `close` から銘柄ごとに作る
  （log 終値の W 行先との差 ＝ `labels.build_scales` と同じ式）。訓練の末尾 W 行（銘柄ごと）は欠損 ＝ `forward_gate` が捨てる。
- 始め方: cash ＝ 現金から（HG1 と同じ）／ warm ＝ 各銘柄の評価期間の最初の行だけ買い% を 100 にして初日から持つ。
  ⚠ 2 日目からの買い% と重みは 2 つの始め方で同じ（重みの更新に使う損益はエキスパートのもので、この検知器の持ち高は読まない）。
- 基準線（数えない・model として登録）: ① 重みを初期値のまま動かさない × 始め方 2 種類（warm は B&H と同じ売買になる）
  ② 更新に使う損益の日付を 63 営業日の塊で入れ替えた形（warm・シード 5）。
- 併記（採否に使わない・買い% ができた後に計算する）: 上乗せを「最初に買う日まで」と「その後」に分けた値 ・ 降りていた区間の一覧。
⚠ ステージ 2 で決めた細部（レジストリに書いていない・回す前に固定・結果を見て振らない）:
  「最初に買う日まで」は買った日を含む（B&H の初日の費用と、遅れて買った日の費用を同じ側に入れるため）／
  「降りていた区間」＝ 持っている銘柄が半分未満の日が続く区間・長いほうから 30 個まで日付の順に残す ／
  基準線の買い% は 0 ／ 100 なので、θ 50 のシミュレーターの持ち高を写して返す ＝ 比べる相手は θ 50 の行。
⚠ 登録名は HG1 と別（HG1 は先 W 日のラベルがテーブルに要るので、借りるテーブルでは止まる。既存の名前は上書きしない）。
⚠ 登録するだけ ＝ この検知器 ・ 基準線を名指さない config は 1 ビットも変わらない。
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

from ail.features import labels
from ail.ideas import i20261208_expert_trust_online as hg
from ail.registry import register

UNIT = "mkt"                                       # ⚠ 事前固定（レジストリ）。重みは全銘柄で 1 組
SEEDS = (0, 1, 2, 3, 4)
MAX_SPANS = 30                                     # 併記: 降りていた区間を何個まで残すか

STARTS = {"cash": "現金から", "warm": "初日から持つ"}
NAMES = {k: f"HG2 常に持つとゲート4本の重みを毎日動かす（own・学習・土台差・先の日数のラベルは終値から・全銘柄で1組・{lab}）" for k, lab in STARTS.items()}
FIXED = {k: f"常に持つとゲート4本の重みを初期値のまま動かさない（own・土台差・先の日数のラベルは終値から・{lab}）" for k, lab in STARTS.items()}
SHUFFLED = {s: f"重みの更新に使う損益の日付を{hg.BLOCK}日ブロックで入れ替える（全銘柄で1組・先の日数のラベルは終値から・初日から持つ・シード{s}）" for s in SEEDS}


def with_labels(tr: pd.DataFrame) -> pd.DataFrame:
    """訓練分割に先 W 日のラベルを付けたコピー。⚠ 訓練分割の終値だけで作る ＝ 銘柄ごとの末尾 W 行は欠損。"""
    if "close" not in tr:
        raise SystemExit("⚠ HG2: テーブルに close が無い（先 W 日のラベルを作れない）")
    sym = pd.factorize(tr["symbol"].astype(str))[0]
    order = np.lexsort((pd.DatetimeIndex(tr["ts"]).asi8, sym))
    lc = pd.Series(np.log(tr["close"].to_numpy(dtype=float)[order]))
    by = lc.groupby(sym[order])
    new = {}
    for w in hg.WINDOWS:
        v = np.empty(len(tr))
        v[order] = (by.shift(-w) - lc).to_numpy()
        new[f"{labels.SCALE_PREFIX}{w}"] = v
    return tr.assign(**new)


def begin(start: str, buy: np.ndarray, lay: hg.Layout) -> np.ndarray:
    """始め方を当てた買い%。warm ＝ 各銘柄の最初の行だけ 100。"""
    return np.where(lay.prev < 0, 100.0, buy) if start == "warm" else buy


def row_excess(buy: np.ndarray, y: np.ndarray, lay: hg.Layout, theta: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(行ごとの上乗せ bp ＝ この売買 − 初日から持ち続ける, 「最初に買う日まで」のフラグ, 持ち高 0 ／ 1)。費用と末尾の清算はシミュレーターと同じ。"""
    half = hg.COST_BP / 2.0
    h = hg.held(buy, lay, theta).astype(float)

    def net(p: np.ndarray) -> np.ndarray:
        before = np.where(lay.prev >= 0, p[lay.prev], 0.0)
        return p * y * 1e4 - half * np.abs(p - before) - half * p * (lay.next < 0)

    order = np.lexsort((lay.pos, lay.sym))
    days_held = pd.Series(h[order]).groupby(lay.sym[order]).cumsum().to_numpy()
    until = np.empty(lay.n, dtype=bool)
    until[order] = (days_held == 0) | ((h[order] > 0) & (days_held == 1))
    return net(h) - net(np.ones(lay.n)), until, h


def rest_spans(h: np.ndarray, y: np.ndarray, lay: hg.Layout, days: pd.Index) -> list[dict]:
    """持っている銘柄が半分未満の日が続く区間（日付の順）。平均リターンは全銘柄の等加重。"""
    count = np.bincount(lay.pos, minlength=lay.D)
    rest = np.bincount(lay.pos, weights=h, minlength=lay.D) / count < 0.5
    ret = np.bincount(lay.pos, weights=y, minlength=lay.D) / count * 1e4
    edge = np.flatnonzero(np.diff(np.concatenate([[0], rest.astype(int), [0]])))
    return [{"開始": str(days[a].date()), "日数": int(b - a), "全銘柄の平均リターンbp/日": round(float(ret[a:b].mean()), 3),
             "合計bp": round(float(ret[a:b].sum()), 1), "評価の初日から": bool(a == 0)} for a, b in zip(edge[::2], edge[1::2])]


def start_diagnostics(te: pd.DataFrame, buy: np.ndarray, lay: hg.Layout) -> dict:
    """併記（採否に使わない）: θ ごとの上乗せの内訳と、降りていた区間。"""
    y = te["y"].to_numpy(dtype=float)
    days = pd.Index(pd.to_datetime(te["ts"])).unique().sort_values()
    share = 1.0 / np.bincount(lay.pos, minlength=lay.D)[lay.pos]      # 等加重のポートフォリオ（日ごとの銘柄平均）
    parts, spans = {}, {}
    for th in hg.THETAS:
        ex, until, h = row_excess(buy, y, lay, float(th))
        a, b = float((ex * share)[until].sum()), float((ex * share)[~until].sum())
        off = ~until & (h == 0)
        parts[str(th)] = {"最初に買う日までbp": round(a, 2), "その後bp": round(b, 2), "合計bp": round(a + b, 2),
                          "合計bp/日": round((a + b) / lay.D, 4),
                          "その後に降りていた行の割合": round(float(off.mean()), 4),
                          "その後に降りていた行の平均リターンbp/日": round(float(y[off].mean() * 1e4), 3) if off.any() else None}
        found = rest_spans(h, y, lay, days)
        kept = sorted(sorted(found, key=lambda s: -s["日数"])[:MAX_SPANS], key=lambda s: s["開始"])
        spans[str(th)] = {"区間の数": len(found), "日数の合計": sum(s["日数"] for s in found), "区間": kept}
    return {"評価の日数": lay.D, "上乗せの内訳（対 初日から持ち続ける）": parts, "降りていた区間（持つ銘柄が半分未満）": spans}


def detect(start: str, tr: pd.DataFrame, te: pd.DataFrame, feats, ctx: dict):
    """戻り値は (買い% 0〜100・te の行の順, 記録)。"""
    tr = with_labels(tr)
    H, gates = hg.experts(tr, te, feats, ctx)
    lay = hg.Layout(te)
    W, g = hg._weights(UNIT, H, tr, te, lay)
    buy = begin(start, hg.combine(H, W, lay, UNIT), lay)
    doc = {"columns": gates[str(hg.WINDOWS[0])]["columns"], "エキスパート": list(hg.EXPERTS), "重みの単位": hg.UNITS[UNIT],
           "始め方": STARTS[start], "学習率": round(hg.ETA, 6), "戻す割合": round(hg.SHARE, 6),
           "source": "none（重みの合成は較正を通さない）", "ゲート": gates}
    if len(te):
        doc = {**doc, **hg.diagnostics(UNIT, H, W, g, buy, lay), **start_diagnostics(te, buy, lay)}
    return buy, doc


def _as_signal(buy: np.ndarray, lay: hg.Layout) -> np.ndarray:
    return np.where(hg.held(buy, lay), 1.0, -1.0)


def fixed_weights(start: str, tr, te, feats, ctx) -> np.ndarray:
    """基準線 ①（数えない）。"""
    H, _ = hg.experts(with_labels(tr), te, feats, ctx)
    lay = hg.Layout(te)
    return _as_signal(begin(start, hg.combine(H, np.tile(hg.W0, (lay.D, 1, 1)), lay, UNIT), lay), lay)


def shuffled_weights(s: int, tr, te, feats, ctx) -> np.ndarray:
    """基準線 ②（数えない）。⚠ 評価期間の後ろの損益を前で使う ＝ 比べるためだけの行。"""
    tr = with_labels(tr)
    H, _ = hg.experts(tr, te, feats, ctx)
    lay = hg.Layout(te)
    seed = zlib.crc32(f"hedge-long|{int(ctx.get('seed', 0))}|{int(s)}".encode("utf-8"))
    W, _ = hg._weights(UNIT, H, tr, te, lay, shuffle=seed)
    return _as_signal(begin("warm", hg.combine(H, W, lay, UNIT), lay), lay)


for _k, _name in NAMES.items():
    register("detector", _name)(lambda tr, te, feats, ctx, _k=_k: detect(_k, tr, te, feats, ctx))
for _k, _name in FIXED.items():
    register("model", _name)(lambda tr, te, feats, ctx, _k=_k: fixed_weights(_k, tr, te, feats, ctx))
for _s, _name in SHUFFLED.items():
    register("model", _name)(lambda tr, te, feats, ctx, _s=_s: shuffled_weights(_s, tr, te, feats, ctx))
