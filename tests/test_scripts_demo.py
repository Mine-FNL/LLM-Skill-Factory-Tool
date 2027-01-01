"""In-process tests for ``scripts/demo.py`` and gaps in ``scripts/render_measured_skills.py``.

Existing subprocess tests exercise the CLIs end-to-end but do not record line
coverage in-process; these tests import both scripts and drive their functions
directly (with all demo writes redirected under ``tmp_path``).
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from skill_factory.eval import EvalReport, PromptResult, load_eval_set

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"


def _load_script(name: str):
    module_path = SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_script_{name}", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def demo_module():
    return _load_script("demo")


@pytest.fixture(scope="module")
def render_module():
    return _load_script("render_measured_skills")


@pytest.fixture(autouse=True)
def _clear_script_env(monkeypatch):
    for name in ("SF_MEASURED_SEARCH_DIRS", "SF_EVALS_DIR"):
        monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------------------
# scripts/demo.py
# ---------------------------------------------------------------------------
def test_demo_constants_align_with_shipped_assets(demo_module):
    eval_set = load_eval_set("demo")
    prompt_ids = {p.id for p in eval_set.prompts}
    assert set(demo_module.BASE_RESPONSES) == prompt_ids
    assert set(demo_module.SKILL_RESPONSES) == prompt_ids
    assert set(demo_module.JUDGE_SCORES) == prompt_ids
    assert demo_module.DEFAULT_EVAL_SET == "demo"
    assert (demo_module.DEFAULT_SKILL / "SKILL.md").exists()


def test_demo_main_runs_offline_and_writes_under_tmp_path(
    tmp_path, demo_module, monkeypatch, capsys
):
    demo_dir = tmp_path / "demo"
    demo_dir.mkdir()
    monkeypatch.setattr(demo_module.tempfile, "mkdtemp", lambda *a, **k: str(demo_dir))

    rc = demo_module.main([])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ""
    out = captured.out
    assert "OFFLINE DEMO (synthetic numbers)" in out
    assert "skill      : showcase-qnb-specialist" in out
    assert "eval set   : demo (n=2)" in out
    assert "model      : demo/scripted-model" in out
    assert "judge      : demo/scripted-model" in out
    assert "judge calibration (1 control):" in out
    assert "[✓] obviously-bad-response" in out
    assert "base pass" in out and "skill pass" in out
    assert "api-design-idempotency" in out
    assert "pagination-tradeoffs" in out
    assert "✓ lift > 0" in out
    assert "These numbers are SYNTHETIC" in out
    assert "python -m skill_factory eval" in out

    saved = demo_dir / "showcase-qnb-specialist" / "v1" / "SKILL.md"
    assert saved.exists()
    assert saved.read_text(encoding="utf-8") == (demo_module.DEFAULT_SKILL / "SKILL.md").read_text(
        encoding="utf-8"
    )


def test_demo_main_missing_eval_set_returns_2(tmp_path, demo_module, monkeypatch, capsys):
    demo_dir = tmp_path / "demo_missing"
    demo_dir.mkdir()
    monkeypatch.setattr(demo_module.tempfile, "mkdtemp", lambda *a, **k: str(demo_dir))

    rc = demo_module.main(["does-not-exist"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "error: eval set 'does-not-exist' not found at" in captured.err
    assert "does-not-exist.yaml" in captured.err
    assert captured.out == ""
    assert (demo_dir / "showcase-qnb-specialist" / "v1" / "SKILL.md").exists()


def test_print_human_summary_calibration_and_verdict_branches(demo_module, capsys):
    prompt = PromptResult(
        prompt_id="p1",
        prompt="question",
        expected_traits=[],
        base_output="weak",
        skill_output="strong",
        base_score=0.0,
        skill_score=1.0,
        base_passed=False,
        skill_passed=True,
    )
    miscalibrated = EvalReport(
        eval_set_name="demo",
        eval_model="m",
        judge_model="j",
        base_pass_rate=0.0,
        skill_pass_rate=1.0,
        lift_pp=100.0,
        lift_ci_low_pp=0.0,
        lift_ci_high_pp=100.0,
        n_prompts=1,
        n_bootstrap=100,
        prompt_results=[prompt],
        control_results=[
            {
                "id": "bad-control",
                "expected_score": 1.0,
                "judge_score": 0.0,
                "delta": -1.0,
                "within_tolerance": False,
            }
        ],
    )
    demo_module._print_human_summary(miscalibrated, "slug-a")
    out = capsys.readouterr().out
    assert "[✗] bad-control" in out
    assert "WARNING: judge is miscalibrated" in out
    assert "≈ no clear lift (CI overlaps 0)" in out
    assert "slug-a" in out

    negative = EvalReport(
        eval_set_name="demo",
        eval_model="m",
        judge_model="j",
        base_pass_rate=1.0,
        skill_pass_rate=0.0,
        lift_pp=-100.0,
        lift_ci_low_pp=-100.0,
        lift_ci_high_pp=-50.0,
        n_prompts=1,
        n_bootstrap=100,
        prompt_results=[prompt],
        control_results=[],
    )
    demo_module._print_human_summary(negative, "slug-b")
    out = capsys.readouterr().out
    assert "judge calibration" not in out
    assert "✗ lift < 0" in out
    assert "slug-b" in out


def test_scripted_client_generation_and_judge_responses(demo_module):
    client = demo_module.ScriptedClient("demo")
    known_prompt = "Please discuss API design idempotency for a transfers endpoint"
    first = client.complete(system="s", user=known_prompt, model="ignored")
    second = client.complete(system="s", user=known_prompt, model="ignored")
    assert first.content == demo_module.BASE_RESPONSES["api-design-idempotency"]
    assert second.content == demo_module.SKILL_RESPONSES["api-design-idempotency"]

    unknown = demo_module.ScriptedClient("demo")
    base_reply = unknown.complete(system="s", user="totally unknown prompt")
    skill_reply = unknown.complete(system="s", user="totally unknown prompt")
    assert base_reply.content == "(synthetic demo response for prompt ? on base arm)"
    assert skill_reply.content == "(synthetic demo response for prompt ? on skill arm)"

    judge_user = "## Expected traits\n- be specific\n\n## Response to score\nsome answer"
    client._judge_queue = [0.5, 1.0]
    assert client.complete(system="s", user=judge_user).content == "0.5"
    assert client.complete(system="s", user=judge_user).content == "1.0"
    assert client._judge_queue == []


def test_extract_prompt_id_matches_case_insensitively(demo_module):
    extract = demo_module.ScriptedClient._extract_prompt_id
    assert extract("Compare PAGINATION TRADEOFFS here") == "pagination-tradeoffs"
    assert extract("api design idempotency") == "api-design-idempotency"
    assert extract("nothing matches") == ""


def test_prime_judge_queue_orders_controls_and_prompts(demo_module):
    eval_set = SimpleNamespace(
        controls=[
            SimpleNamespace(expected_score=0.0),
            SimpleNamespace(expected_score=0.75),
        ],
        prompts=[
            SimpleNamespace(id="unknown-prompt"),
            SimpleNamespace(id="api-design-idempotency"),
        ],
    )
    client = demo_module.ScriptedClient("demo")
    client.prime_judge_queue(eval_set)
    assert client._judge_queue == [0.0, 0.75, 0.0, 0.0, 0.0, 1.0]

    real_set = load_eval_set("demo")
    real_client = demo_module.ScriptedClient("demo")
    real_client.prime_judge_queue(real_set)
    assert len(real_client._judge_queue) == 1 + 2 * 2
    assert real_client._judge_queue[0] == 0.0


# ---------------------------------------------------------------------------
# scripts/render_measured_skills.py
# ---------------------------------------------------------------------------
def _write_meta(root: Path, slug: str, payload: dict) -> Path:
    vdir = root / slug / "v1"
    vdir.mkdir(parents=True, exist_ok=True)
    meta_path = vdir / "metadata.json"
    meta_path.write_text(json.dumps(payload), encoding="utf-8")
    return meta_path


def test_resolve_search_dirs_precedence(tmp_path, render_module, monkeypatch):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()

    monkeypatch.setenv("SF_MEASURED_SEARCH_DIRS", str(dir_b))
    assert render_module._resolve_search_dirs([str(dir_a)]) == [dir_a.resolve()]

    monkeypatch.setenv("SF_MEASURED_SEARCH_DIRS", f"{dir_a}{os.pathsep}{dir_b}{os.pathsep}")
    assert render_module._resolve_search_dirs([]) == [dir_a.resolve(), dir_b.resolve()]

    monkeypatch.setenv("SF_MEASURED_SEARCH_DIRS", "   ")
    assert render_module._resolve_search_dirs([]) == render_module.DEFAULT_SEARCH_DIRS

    monkeypatch.delenv("SF_MEASURED_SEARCH_DIRS")
    assert render_module._resolve_search_dirs([]) == render_module.DEFAULT_SEARCH_DIRS
    assert render_module.DEFAULT_SEARCH_DIRS == [
        render_module.REPO_ROOT / "examples",
        render_module.REPO_ROOT / "skills",
    ]


def test_iter_metadata_skips_missing_and_malformed_rows(tmp_path, render_module):
    examples = tmp_path / "examples"
    good_path = _write_meta(examples, "good-skill", {"name": "good-skill", "version": 1})
    broken_dir = examples / "broken-skill" / "v1"
    broken_dir.mkdir(parents=True)
    (broken_dir / "metadata.json").write_text("{not valid json", encoding="utf-8")
    elsewhere = examples / "not-a-version" / "metadata.json"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_text(json.dumps({"name": "ignored"}), encoding="utf-8")

    rows = render_module._iter_metadata([tmp_path / "missing", examples])
    assert [row["name"] for row in rows] == ["good-skill"]
    assert rows[0]["_path"] == str(good_path)

    assert render_module._iter_metadata([tmp_path / "missing"]) == []

    repo_example = (
        render_module.REPO_ROOT / "examples" / "showcase-qnb-specialist" / "v1" / "metadata.json"
    )
    assert repo_example.exists()
    repo_rows = render_module._iter_metadata([render_module.REPO_ROOT / "examples"])
    matched = [
        row
        for row in repo_rows
        if row["_path"] == "examples/showcase-qnb-specialist/v1/metadata.json"
    ]
    assert len(matched) == 1
    assert matched[0]["name"] == "qnb-specialist"


def test_is_illustrative_checks_top_level_and_eval_results(render_module):
    assert render_module._is_illustrative({"notes": {"illustrative": True}}) is True
    assert render_module._is_illustrative({"notes": {}}) is False
    assert render_module._is_illustrative({}) is False
    assert (
        render_module._is_illustrative(
            {"eval_results": [{"notes": {}}, {"notes": {"illustrative": True}}]}
        )
        is True
    )
    assert (
        render_module._is_illustrative({"eval_results": [{"notes": {"illustrative": False}}]})
        is False
    )
    assert render_module._is_illustrative({"eval_results": None}) is False

    repo_rows = render_module._iter_metadata([render_module.REPO_ROOT / "examples"])
    assert repo_rows
    assert render_module._is_illustrative(repo_rows[0]) is True


def test_render_table_empty_and_missing_optional_fields(render_module):
    assert render_module._render_table([]) == (
        "_No skills have been measured yet. Run "
        "`python -m skill_factory eval <slug> --save` against a saved skill "
        "to populate this table._"
    )

    rows = [
        {
            "name": "bare-skill",
            "version": 2,
            "lift_pp": 12.5,
            "lift_ci_pp": None,
            "n_prompts": 0,
            "eval_results": [{"id": "e1"}, {"id": "e2"}],
            "base_pass_rate": 0.25,
            "skill_pass_rate": 0.75,
            "model": "fallback-model",
        },
        {
            "lift_pp": -5.0,
            "eval_results": [],
            "eval_model": "primary-model",
        },
        {
            "name": "no-model",
            "lift_pp": 1.0,
            "lift_ci_pp": [1.0, 2.0],
            "n_prompts": 4,
        },
    ]
    lines = render_module._render_table(rows).splitlines()
    assert lines[0] == "| Skill | Version | Eval set | Lift | 95% CI | n | Base / Skill | Model |"
    assert lines[2] == (
        "| `bare-skill` | v2 | `—` | **+12.5pp** | [+0.0, +0.0] | 2 | "
        "25% / 75% | `fallback-model` |"
    )
    assert lines[3] == (
        "| `?` | v1 | `—` | **-5.0pp** | [+0.0, +0.0] | 0 | 0% / 0% | `primary-model` |"
    )
    assert lines[4] == ("| `no-model` | v1 | `—` | **+1.0pp** | [+1.0, +2.0] | 4 | 0% / 0% | `—` |")


def test_main_outputs_markdown_json_and_applies_filters(
    tmp_path, render_module, capsys, monkeypatch
):
    examples = tmp_path / "examples"
    _write_meta(
        examples,
        "measured-skill",
        {
            "name": "measured-skill",
            "version": 1,
            "lift_pp": 20.0,
            "lift_ci_pp": [5.0, 35.0],
            "n_prompts": 3,
            "base_pass_rate": 0.4,
            "skill_pass_rate": 0.6,
            "last_eval_set": "demo",
            "eval_model": "m1",
            "notes": {},
        },
    )
    _write_meta(
        examples,
        "illustrative-skill",
        {
            "name": "illustrative-skill",
            "version": 1,
            "lift_pp": 35.0,
            "lift_ci_pp": [12.0, 59.0],
            "notes": {"illustrative": True},
        },
    )
    _write_meta(
        examples,
        "unmeasured-skill",
        {"name": "unmeasured-skill", "version": 1, "lift_pp": 0.0, "notes": {}},
    )
    broken = examples / "broken-skill" / "v1" / "metadata.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{", encoding="utf-8")

    rc = render_module.main(["--search-dir", str(examples)])
    out = capsys.readouterr().out
    assert rc == 0
    assert (
        "| `measured-skill` | v1 | `demo` | **+20.0pp** | [+5.0, +35.0] | 3 | 40% / 60% | `m1` |"
    ) in out
    assert "illustrative-skill" not in out
    assert "unmeasured-skill" not in out
    assert "No skills have been measured yet" not in out

    rc = render_module.main(["--json", "--illustrative", "--search-dir", str(examples)])
    out = capsys.readouterr().out
    assert rc == 0
    names = {row["name"] for row in json.loads(out)}
    assert names == {"measured-skill", "illustrative-skill"}

    monkeypatch.setenv("SF_MEASURED_SEARCH_DIRS", str(examples))
    rc = render_module.main(["--json"])
    out = capsys.readouterr().out
    assert rc == 0
    assert {row["name"] for row in json.loads(out)} == {"measured-skill"}

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    rc = render_module.main(["--search-dir", str(empty_dir)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "No skills have been measured yet" in out
