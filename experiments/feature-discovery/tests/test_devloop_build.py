"""開発ループの段 2（`[build] mode = "claude"` ＝ `claude -p` が案を作る）を、本物の git の一時リポジトリで通す。

⚠ 2026-11-13 まで、この枝（`devloop.build` の mode = "claude"）にはテストが 1 本も無かった（試運転は mode = "manual" だけ）。
全段の試運転に進む前に、偽の `claude`（ファイルを書く関数）と本物の `git status` ／ `git checkout` で次を固定する:

  - 通った案 ＝ 書いたものが残り、レジストリは「作成中」・`experiments` が入る
  - ⚠ **通らなかった案が書いたものは必ず消える**（費用の上限に当たった回 ＝ 結果が空 ／ `experiments` が無い ／ テストのファイルが無い ／
    テストが落ちた ／ allowlist の外）。残ると作りかけの `ail/ideas/i*.py` を `ail.bootstrap` が読み、晩のコミット（`git add -A`）が main に入れる
  - その案より前からあった未コミットのファイル（その晩の段 1 が書いたレジストリ）は消さない
"""

from __future__ import annotations

import os
import subprocess
import tomllib

import pytest

from cli import devloop

FD = "experiments/feature-discovery"
BUILT_OK = '作った。\n\n```toml\n[[built]]\nid = "20261026-x"\nstatus = "作成中"\nexperiments = ["dev_x"]\n```\n'


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)


def _idea(root, id_, status="登録"):
    d = {"id": id_, "date": "2026-10-26", "title": id_, "kind": "モデル", "origin": {"source": "independent"}, "question": "q",
         "structure": "s", "n_trials_planned": 3, "key_shape": ["x.y.z.shared"], "failure_modes": ["f"], "prediction": "p", "effort": "小",
         "measurable": "測れる: r", "touches": "新しいモジュールだけ", "status": status, "registered_at": "2026-10-25 00:00 PDT"}
    devloop.write_idea(str(root / "config" / "ideas" / f"{id_}.toml"), d)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """一時のリポジトリ（本物の git）。ROOT ＝ <repo>/experiments/feature-discovery（本物と同じ深さ ＝ テストのファイルのパスの判定が同じ）。"""
    root = tmp_path / FD
    for d in ("config/ideas", "config/experiment", "ail/ideas", "tests", "cli", "prompts"):
        (root / d).mkdir(parents=True)
    (root / "prompts" / "build.md").write_text("作る\n", encoding="utf-8")
    (root / "config" / "names.toml").write_text('[detector]\n"old" = "old"\n', encoding="utf-8")
    (root / "cli" / "run.py").write_text("# 共有の経路\n", encoding="utf-8")
    monkeypatch.setattr(devloop, "ROOT", str(root))
    monkeypatch.setattr(devloop, "REPO", str(tmp_path))
    _idea(root, "20261026-x")
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "test")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    # その晩の段 1 が書いた、まだコミットされていないレジストリ（段 2 の前からある未追跡のファイル）
    _idea(root, "20261026-tonight", status="共有コード変更")
    cfg = {"ideation": {"prompts": "prompts", "reference_pct": 30, "ideas_per_night": 5},
           "build": {"mode": "claude", "max_turns": 10, "max_budget_usd": 5.0, "retries_per_idea": 2},
           "paths": {"ideas": str(root / "config" / "ideas"), "register": str(root / "register.md"), "log": str(root / "log")},
           "allowlist": {"write": ["config/ideas/", "config/experiment/dev_", "ail/ideas/", "tests/test_ideas_", "config/names.toml"],
                         "forbid": ["cli/run.py", "ail/validation/", "../../TODO.md"]}}
    return tmp_path, root, cfg


def _env(repo_dir, root, writes: dict[str, str], result: str, *, errors=(), tests_rc=0, calls=None):
    """偽の `claude` ＝ `writes`（ROOT 基準のパス → 中身）を書いて `result` を返す。git は本物。"""
    calls = calls if calls is not None else []

    def claude(prompt, *, tools, max_turns, budget, cwd, timeout=None):
        calls.append(("claude", round(budget, 2)))
        for rel, text in writes.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return {"result": result, "cost": 1.0, "turns": 5, "errors": list(errors), "rc": 0, "model": "claude-fable-5-2"}

    def tests(targets):
        calls.append(("tests", tuple(targets)))
        return tests_rc, "1 failed" if tests_rc else "ok"

    return {"root": str(root), "repo": str(repo_dir), "sh": devloop._sh, "claude": claude, "tests": tests}


def _status(repo_dir) -> set[str]:
    out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=str(repo_dir), capture_output=True, text=True).stdout
    return {line[3:] for line in out.splitlines()}


def _doc(root, id_="20261026-x") -> dict:
    return tomllib.loads((root / "config" / "ideas" / f"{id_}.toml").read_text(encoding="utf-8"))


FULL = {"ail/ideas/i20261026_x.py": "X = 1\n", "config/experiment/dev_x.toml": 'name = "dev_x"\n', "tests/test_ideas_20261026_x.py": "def test_x():\n    pass\n"}
TONIGHT = f"{FD}/config/ideas/20261026-tonight.toml"


def test_built_idea_keeps_its_files_and_becomes_in_progress(repo):
    repo_dir, root, cfg = repo
    calls: list = []
    out = devloop.build(cfg, _env(repo_dir, root, FULL, BUILT_OK, calls=calls), {}, "2026-10-26", lambda s: None)
    assert out["built"] == ["20261026-x"] and out["failed"] == [] and out["models"] == ["claude-fable-5-2"] and out["cost"] == 1.0
    d = _doc(root)
    assert d["status"] == "作成中" and d["experiments"] == ["dev_x"] and d["build_attempts"] == 1
    assert all((root / rel).exists() for rel in FULL)
    # ランナーが流すテスト ＝ 案のテスト ＋ 既定経路のフィンガープリント（共有の経路が 1 ビットも変わらないこと）
    t = [c for c in calls if c[0] == "tests"][0][1]
    assert t[0] == "tests/test_ideas_20261026_x.py" and {"tests/test_predict.py", "tests/test_trading_run.py"} <= set(t)


@pytest.mark.parametrize("writes, result, errors, tests_rc, why", [
    # 費用の上限に当たった回: 途中まで書いて、結果は 1 文字も返らない
    ({"ail/ideas/i20261026_x.py": "def half(:\n", "config/names.toml": "壊れた\n"}, "", ["Reached maximum budget ($5)"], 0, "experiments が無い"),
    ({"ail/ideas/i20261026_x.py": "X = 1\n"}, "作った（つもり）", [], 0, "experiments が無い"),
    ({k: v for k, v in FULL.items() if not k.startswith("tests/")}, BUILT_OK, [], 0, "test_ideas_"),
    (FULL, BUILT_OK, [], 1, "テストが落ちた"),
    ({**FULL, "cli/run.py": "# 書き換えた\n"}, BUILT_OK, [], 0, "allowlist の外"),
])
def test_failed_idea_leaves_nothing_behind(repo, writes, result, errors, tests_rc, why):
    """⚠ 通らなかった案が書いたものは、新しいファイルも・書き換えた追跡済みのファイルも、全部元に戻る。"""
    repo_dir, root, cfg = repo
    before = _status(repo_dir)
    assert before == {TONIGHT}
    logs: list[str] = []
    out = devloop.build(cfg, _env(repo_dir, root, writes, result, errors=errors, tests_rc=tests_rc), {}, "2026-10-26", logs.append)
    assert out["built"] == [] and len(out["failed"]) == 1 and why in out["failed"][0]["reason"]
    # 残るのは: 前からあった今夜のレジストリ ＋ その案のレジストリ（試した回数と理由を書き足した）だけ
    assert _status(repo_dir) == {TONIGHT, f"{FD}/config/ideas/20261026-x.toml"}
    assert not (root / "ail" / "ideas" / "i20261026_x.py").exists() and not (root / "tests" / "test_ideas_20261026_x.py").exists()
    assert (root / "config" / "names.toml").read_text(encoding="utf-8") == '[detector]\n"old" = "old"\n'
    assert (root / "cli" / "run.py").read_text(encoding="utf-8") == "# 共有の経路\n"
    d = _doc(root)
    assert d["status"] == "登録" and d["build_attempts"] == 1 and why in d["notes"]        # 1 回目は登録のまま（翌晩もう 1 度）
    assert _doc(root, "20261026-tonight")["status"] == "共有コード変更"


def test_second_failure_marks_the_idea_failed_and_budget_error_is_in_the_reason(repo):
    repo_dir, root, cfg = repo
    env = _env(repo_dir, root, {"ail/ideas/i20261026_x.py": "def half(:\n"}, "", errors=["Reached maximum budget ($5)"])
    devloop.build(cfg, env, {}, "2026-10-26", lambda s: None)
    out = devloop.build(cfg, env, {}, "2026-10-27", lambda s: None)
    d = _doc(root)
    assert d["status"] == "失敗" and d["build_attempts"] == 2 and out["failed"][0]["status"] == "失敗"
    assert "Reached maximum budget" in d["notes"]                                           # なぜ空だったかがレジストリに残る
    assert not (root / "ail" / "ideas" / "i20261026_x.py").exists()


# --- 2026-12-08 の晩の穴: 同じ晩の前の案が先に触っていたファイルを、通らなかった案が壊した ------------------------------------

NAMES_HEAD = '[detector]\n"old" = "old"\n'
NAMES_EARLIER = NAMES_HEAD + '"PP1 前の案が足した行" = "ppool"\n'          # 同じ晩の前の案（通った）が足した ＝ 未コミット
NAMES_BROKEN = '[detector]\n"old"= "old"\n"PP1 前の案が足した行" = "ppool"\n"HG1 この案の行" = "hedge"\n'   # 既存の行を書き損じた


def test_failed_idea_restores_a_file_an_earlier_idea_had_already_touched(repo):
    """⚠ `discard` は「その案で新しく変わったファイル」しか戻さない ＝ 前から未コミットだった names.toml は対象外だった。
    戻す先は HEAD ではなく、その案の前の中身（前の案が足した行は残す）。"""
    repo_dir, root, cfg = repo
    names = root / "config" / "names.toml"
    names.write_text(NAMES_EARLIER, encoding="utf-8")
    logs: list[str] = []
    out = devloop.build(cfg, _env(repo_dir, root, {**FULL, "config/names.toml": NAMES_BROKEN}, BUILT_OK, tests_rc=1), {}, "2026-10-26", logs.append)
    assert out["built"] == [] and "テストが落ちた" in out["failed"][0]["reason"]
    assert names.read_text(encoding="utf-8") == NAMES_EARLIER                 # ⚠ 壊れた行もこの案の行も残らない・前の案の行は残る
    assert not (root / "ail" / "ideas" / "i20261026_x.py").exists()
    assert any("案の前の中身に戻した" in s and "names.toml" in s for s in logs)
    assert _status(repo_dir) == {TONIGHT, f"{FD}/config/names.toml", f"{FD}/config/ideas/20261026-x.toml"}


def test_built_idea_keeps_what_it_added_to_an_already_touched_file(repo):
    repo_dir, root, cfg = repo
    names = root / "config" / "names.toml"
    names.write_text(NAMES_EARLIER, encoding="utf-8")
    mine = NAMES_EARLIER + '"HG1 この案の行" = "hedge"\n'
    out = devloop.build(cfg, _env(repo_dir, root, {**FULL, "config/names.toml": mine}, BUILT_OK), {}, "2026-10-26", lambda s: None)
    assert out["built"] == ["20261026-x"] and names.read_text(encoding="utf-8") == mine


def test_rewriting_an_already_dirty_file_outside_the_allowlist_is_caught(repo):
    """前から未コミットだった allowlist の外のファイル（人が触りかけた共有コードなど）を案が書き換えたら、見逃さずに元の中身へ戻す。"""
    repo_dir, root, cfg = repo
    shared = root / "cli" / "run.py"
    shared.write_text("# 人が触りかけ\n", encoding="utf-8")
    out = devloop.build(cfg, _env(repo_dir, root, {**FULL, "cli/run.py": "# 案が書き換えた\n"}, BUILT_OK), {}, "2026-10-26", lambda s: None)
    assert out["built"] == [] and "allowlist の外" in out["failed"][0]["reason"]
    assert shared.read_text(encoding="utf-8") == "# 人が触りかけ\n" and not (root / "ail" / "ideas" / "i20261026_x.py").exists()


# --- 2026-12-27 の晩: `claude -p` が利用上限で動かなかっただけの案を「失敗」にした --------------------------------------


def test_usage_limit_is_not_counted_as_an_attempt(repo):
    """1 文字も書かず費用も 0 ＝ 案のせいではない。レジストリは変えず、残りの案も呼ばない。"""
    repo_dir, root, cfg = repo
    _idea(root, "20261026-y")
    calls: list = []
    env = _env(repo_dir, root, {}, "You've reached your limit", errors=["You've reached your limit"], calls=calls)
    inner = env["claude"]
    env["claude"] = lambda *a, **k: {**inner(*a, **k), "cost": 0.0, "rc": 1}
    before = _doc(root)
    out = devloop.build(cfg, env, {}, "2026-10-26", lambda s: None)
    assert _doc(root) == before and out["built"] == [] and len(calls) == 1
    assert "動かなかった" in out["failed"][0]["reason"] and out["failed"][0]["status"] == "登録"


def test_claude_gets_the_configured_model_and_reports_the_limit_message(monkeypatch):
    seen: list = []

    def sh(cmd, cwd=None, timeout=None):
        seen.append(cmd)
        return 1, '{"is_error": true, "result": "You\'ve reached your limit", "total_cost_usd": 0}', ""

    monkeypatch.setattr(devloop, "_sh", sh)
    env = devloop.default_env({"claude": {"model": "claude-opus-5-6"}}, conn=object())
    res = env["claude"]("p", tools=(), max_turns=1, budget=1.0, cwd=".")
    assert seen[0][seen[0].index("--model") + 1] == "claude-opus-5-6" and res["errors"] == ["You've reached your limit"]
    devloop.default_env({}, conn=object())["claude"]("p", tools=(), max_turns=1, budget=1.0, cwd=".")
    assert "--model" not in seen[1]                 # 設定が無ければ今までと同じ
