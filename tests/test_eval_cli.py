"""Tests for the ``python -m skill_factory eval`` CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from skill_factory.eval import cli as eval_cli
from skill_factory.llm_client import LLMError
from skill_factory.models import GenerationResult, SkillMeta, SkillSpec
from skill_factory.skill_store import SkillStore

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class ScriptedClient:
    """Deterministic LLMClient stand-in for the eval CLI.

    Generation calls (``max_tokens=2048``) consume ``outputs`` in order; judge
    calls (``max_tokens=8``) consume ``judge_scores`` in order.
    """

    default_model = "fake-default-model"

    def __init__(
        self,
        judge_scores: list[float],
        outputs: list[str] | None = None,
    ) -> None:
        self._judge_scores = list(judge_scores)
        self._outputs = list(outputs or [])
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        *,
        system: str,
        user: str,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> GenerationResult:
        self.calls.append(
            {
                "system": system,
                "user": user,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        if max_tokens == 8:
            content = str(self._judge_scores.pop(0))
        else:
            content = self._outputs.pop(0) if self._outputs else "generated output"
        return GenerationResult(
            content=content,
            model=model or self.default_model,
            usage={"total_tokens": 11},
        )


class _VersionlessStore:
    """SkillStore stand-in that claims existence but reports no versions."""

    root = Path("versionless-skills")

    def exists(self, slug: str, version: int | None = None) -> bool:
        return True

    def latest_version(self, slug: str) -> int | None:
        return None


def _save_skill(skills_dir: Path, slug: str = "demo") -> int:
    store = SkillStore(skills_dir)
    spec = SkillSpec(name=slug, description="Use when testing the eval CLI.")
    content = f"---\nname: {slug}\n---\n# Body\nBe precise.\n"
    return store.save_new_version(slug, content, SkillMeta.from_spec(spec))


def _eval_yaml(
    *,
    name: str = "cli-demo",
    prompt_ids: tuple[str, ...] = ("p1", "p2"),
    controls: str = "",
) -> str:
    prompts = "".join(
        f"  - id: {pid}\n"
        "    prompt: |\n"
        f"      Question for {pid}?\n"
        "    expected_traits:\n"
        f"      - mentions {pid}\n"
        for pid in prompt_ids
    )
    return (
        f"name: {name}\n"
        "description: CLI test eval set\n"
        "version: 1\n"
        "pass_threshold: 0.5\n"
        "judge:\n"
        "  prompt: |\n"
        "    Score the response from 0 to 1.\n"
        f"{controls}"
        "prompts:\n"
        f"{prompts}"
    )


def _write_set(evals_dir: Path, stem: str, text: str) -> Path:
    evals_dir.mkdir(parents=True, exist_ok=True)
    path = evals_dir / f"{stem}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _table_rows(lines: list[str], prompt_ids: set[str]) -> list[list[str]]:
    return [line.split() for line in lines if line.split()[:1] and line.split()[0] in prompt_ids]


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point the eval loader + settings at throw-away dirs for every test."""

    monkeypatch.setenv("SF_EVALS_DIR", str(tmp_path / "no-evals"))
    monkeypatch.setenv("SKILLS_DIR", str(tmp_path / "no-skills"))


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def test_parser_defaults() -> None:
    args = eval_cli._build_parser().parse_args(["backend-api-engineer"])
    assert args.slug == "backend-api-engineer"
    assert args.version is None
    assert args.eval_set is None
    assert args.model is None
    assert args.judge_model is None
    assert args.n_bootstrap == 1000
    assert args.bootstrap_seed == 0
    assert args.skills_dir is None
    assert args.evals_dir is None
    assert args.save is False
    assert args.json is False
    assert args.dry_run is False


def test_parser_accepts_all_flags() -> None:
    args = eval_cli._build_parser().parse_args(
        [
            "slug",
            "-v",
            "3",
            "--eval-set",
            "set-name",
            "--model",
            "model-id",
            "--judge-model",
            "judge-id",
            "--n-bootstrap",
            "50",
            "--bootstrap-seed",
            "7",
            "--skills-dir",
            "/skills",
            "--evals-dir",
            "/evals",
            "--save",
            "--json",
            "--dry-run",
        ]
    )
    assert args.slug == "slug"
    assert args.version == 3
    assert args.eval_set == "set-name"
    assert args.model == "model-id"
    assert args.judge_model == "judge-id"
    assert args.n_bootstrap == 50
    assert args.bootstrap_seed == 7
    assert args.skills_dir == "/skills"
    assert args.evals_dir == "/evals"
    assert args.save is True
    assert args.json is True
    assert args.dry_run is True


# ---------------------------------------------------------------------------
# Error paths
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version_args", "label"),
    [([], "latest"), (["-v", "4"], "4")],
)
def test_missing_skill_exits_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    version_args: list[str],
    label: str,
) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    rc = eval_cli.main(["ghost", *version_args, "--skills-dir", str(skills)])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"❌ skill 'ghost' (version={label}) not found.\n"


def test_no_eval_sets_found_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "empty-evals"
    evals.mkdir()
    _save_skill(skills, "demo")
    rc = eval_cli.main(["demo", "--evals-dir", str(evals), "--skills-dir", str(skills)])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"❌ no eval sets found in {evals}. Add a YAML under evals/ or pass --eval-set.\n"
    )


def test_unknown_eval_set_name_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    evals.mkdir()
    _save_skill(skills, "demo")
    rc = eval_cli.main(
        [
            "demo",
            "--eval-set",
            "missing-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
        ]
    )
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"❌ No eval set named 'missing-set' in {evals} (looked for .yaml and .yml).\n"
    )


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"name: [unterminated", "YAML"),
        (b"\xff", "UTF-8"),
        (b"- demo", "mapping"),
        (b"", "name"),
        (b"prompts: []", "name"),
        (b"name: demo\nprompts: [{prompt: hello}]", "id"),
        (b"name: demo\nprompts: hello", "string"),
        (b"name: demo\nversion: one", "int"),
        (b"name: demo\ncontrols: [{id: one, prompt: hello}]", "expected_score"),
        (b"name: demo\npass_threshold: high", "float"),
        (b"name: demo\njudge: {temperature: 0}", "temperature"),
    ],
)
def test_invalid_eval_set_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes, reason: str
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "demo")
    (tmp_path / "broken.yaml").write_bytes(content)
    rc = eval_cli.main(
        [
            "demo",
            "--eval-set",
            "broken",
            "--evals-dir",
            str(tmp_path),
            "--skills-dir",
            str(skills),
            "--dry-run",
        ]
    )
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "broken" in captured.err
    assert reason in captured.err
    assert "Traceback" not in captured.err


def test_client_build_failure_exits_2(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")
    _write_set(evals, "cli-set", _eval_yaml())

    def _boom() -> ScriptedClient:
        raise LLMError("No API key configured for this provider.")

    monkeypatch.setattr(eval_cli, "client_from_settings", _boom)
    rc = eval_cli.main(
        ["demo", "--eval-set", "cli-set", "--evals-dir", str(evals), "--skills-dir", str(skills)]
    )
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "❌ could not build LLM client: No API key configured for this provider.\n"
    )


def test_no_saved_versions_exits_2(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evals = tmp_path / "evals"
    _write_set(evals, "cli-set", _eval_yaml())
    client = ScriptedClient(judge_scores=[])
    monkeypatch.setattr(eval_cli, "_resolve_store", lambda skills_dir: _VersionlessStore())
    monkeypatch.setattr(eval_cli, "client_from_settings", lambda: client)

    rc = eval_cli.main(["ghost", "--eval-set", "cli-set", "--evals-dir", str(evals)])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "❌ skill 'ghost' has no saved versions.\n"
    assert client.calls == []


# ---------------------------------------------------------------------------
# Eval-set resolution + --dry-run
# ---------------------------------------------------------------------------


def test_dry_run_uses_settings_skills_dir_and_latest_version(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")  # v1
    _save_skill(skills, "demo")  # v2
    _write_set(evals, "cli-set", _eval_yaml())

    def _no_client() -> ScriptedClient:
        raise AssertionError("--dry-run must not build an LLM client")

    monkeypatch.setattr(eval_cli, "client_from_settings", _no_client)
    monkeypatch.setenv("SKILLS_DIR", str(skills))

    rc = eval_cli.main(["demo", "--eval-set", "cli-set", "--evals-dir", str(evals), "--dry-run"])
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["skill"] == "demo"
    assert payload["version"] == 2
    assert payload["eval_set"]["name"] == "cli-demo"
    assert [p["id"] for p in payload["eval_set"]["prompts"]] == ["p1", "p2"]
    assert payload["eval_set"]["judge"]["prompt"].strip() == "Score the response from 0 to 1."
    assert payload["model"] is None
    assert payload["judge_model"] is None
    assert payload["n_prompts"] == 2
    assert payload["evals_dir"] == str(evals)
    assert payload["skills_dir"] == str(skills)


def test_dry_run_reports_explicit_version_and_models(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")  # v1
    _save_skill(skills, "demo")  # v2
    _write_set(evals, "cli-set", _eval_yaml(prompt_ids=("only",)))

    rc = eval_cli.main(
        [
            "demo",
            "-v",
            "1",
            "--model",
            "openai/eval-model",
            "--judge-model",
            "openai/judge-model",
            "--eval-set",
            "cli-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--dry-run",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == 1
    assert payload["model"] == "openai/eval-model"
    assert payload["judge_model"] == "openai/judge-model"
    assert payload["n_prompts"] == 1
    assert payload["skills_dir"] == str(skills)


def test_default_eval_set_matches_partial_slug(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "alpha")
    _write_set(evals, "alpha-beta", _eval_yaml(name="alpha-beta-eval"))

    rc = eval_cli.main(
        ["alpha", "--evals-dir", str(evals), "--skills-dir", str(skills), "--dry-run"]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["eval_set"]["name"] == "alpha-beta-eval"


def test_default_eval_set_falls_back_to_first_available(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "unrelated-slug")
    _write_set(evals, "beta-set", _eval_yaml(name="beta-eval"))
    _write_set(evals, "alpha-set", _eval_yaml(name="alpha-eval", prompt_ids=("one",)))

    rc = eval_cli.main(
        [
            "unrelated-slug",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == "note: defaulting to eval set 'alpha-set'\n"
    payload = json.loads(captured.out)
    assert payload["eval_set"]["name"] == "alpha-eval"
    assert payload["n_prompts"] == 1


# ---------------------------------------------------------------------------
# Running an eval: --json, --save, human report
# ---------------------------------------------------------------------------


def test_json_output_trims_long_arm_outputs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")
    _write_set(evals, "cli-set", _eval_yaml())
    client = ScriptedClient(
        judge_scores=[0.0, 1.0, 0.0, 1.0],
        outputs=["B" * 300, "S" * 300, "b" * 250, "s" * 260],
    )
    monkeypatch.setattr(eval_cli, "client_from_settings", lambda: client)

    rc = eval_cli.main(
        [
            "demo",
            "--eval-set",
            "cli-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--json",
            "--model",
            "eval-model",
            "--judge-model",
            "judge-model",
            "--n-bootstrap",
            "200",
            "--bootstrap-seed",
            "0",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == "▶ evaluating 'demo' v1 on 'cli-demo' (2 prompts)…\n"
    blob = json.loads(captured.out)
    assert blob["skill_slug"] == "demo"
    assert blob["skill_version"] == 1
    assert blob["eval_set_name"] == "cli-demo"
    assert blob["eval_model"] == "eval-model"
    assert blob["judge_model"] == "judge-model"
    assert blob["n_prompts"] == 2
    assert blob["n_bootstrap"] == 200
    assert blob["base_pass_rate"] == 0.0
    assert blob["skill_pass_rate"] == 1.0
    assert blob["lift_pp"] == pytest.approx(100.0)
    assert blob["lift_ci_low_pp"] == pytest.approx(100.0)
    assert blob["lift_ci_high_pp"] == pytest.approx(100.0)
    rows = blob["prompt_results"]
    assert [r["prompt_id"] for r in rows] == ["p1", "p2"]
    assert rows[0]["base_output"] == "B" * 200
    assert rows[0]["skill_output"] == "S" * 200
    assert rows[1]["base_output"] == "b" * 200
    assert rows[1]["skill_output"] == "s" * 200

    generation = [c for c in client.calls if c["max_tokens"] == 2048]
    judged = [c for c in client.calls if c["max_tokens"] == 8]
    assert len(generation) == 4
    assert len(judged) == 4
    assert {c["model"] for c in generation} == {"eval-model"}
    assert {c["model"] for c in judged} == {"judge-model"}
    assert all(c["temperature"] == 0.0 for c in client.calls)
    assert generation[0]["system"].startswith("You are a helpful assistant.")
    assert generation[1]["system"] == "# Body\nBe precise."


def test_save_writes_report_into_version_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")  # v1
    _save_skill(skills, "demo")  # v2
    _write_set(evals, "cli-set", _eval_yaml(prompt_ids=("solo",)))
    client = ScriptedClient(judge_scores=[0.0, 1.0])
    monkeypatch.setattr(eval_cli, "client_from_settings", lambda: client)

    rc = eval_cli.main(
        [
            "demo",
            "-v",
            "1",
            "--eval-set",
            "cli-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--save",
            "--n-bootstrap",
            "50",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == (
        "▶ evaluating 'demo' v1 on 'cli-demo' (1 prompts)…\n"
        "💾 saved report to demo/v1/metadata.json\n"
    )
    assert "  lift       : +100.0pp" in captured.out.splitlines()

    store = SkillStore(skills)
    v1 = store.load_meta("demo", 1)
    assert v1.lift_pp == pytest.approx(100.0)
    assert v1.lift_ci_pp == (100.0, 100.0)
    assert v1.base_pass_rate == 0.0
    assert v1.skill_pass_rate == 1.0
    assert v1.last_eval_set == "cli-demo"
    assert len(v1.eval_results) == 1
    saved = v1.eval_results[0]
    assert saved["skill_slug"] == "demo"
    assert saved["skill_version"] == 1
    assert saved["eval_set_name"] == "cli-demo"
    assert saved["prompt_results"][0]["prompt_id"] == "solo"

    v2 = store.load_meta("demo", 2)
    assert v2.lift_pp == 0.0
    assert v2.eval_results == []


def test_human_report_shows_calibrated_control(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")
    controls = (
        "controls:\n"
        "  - id: c-zero\n"
        "    prompt: |\n"
        "      Control question?\n"
        "    expected_score: 0.0\n"
        "    tolerance: 0.5\n"
        '    expected_response_snippet: "refusal"\n'
    )
    _write_set(evals, "cli-set", _eval_yaml(controls=controls))
    client = ScriptedClient(judge_scores=[0.0, 0.0, 1.0, 0.0, 1.0])
    monkeypatch.setattr(eval_cli, "client_from_settings", lambda: client)

    rc = eval_cli.main(
        [
            "demo",
            "--eval-set",
            "cli-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--n-bootstrap",
            "100",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == "▶ evaluating 'demo' v1 on 'cli-demo' (2 prompts)…\n"
    lines = captured.out.splitlines()
    assert "  eval set : cli-demo (n=2)" in lines
    assert "  eval model: fake-default-model" in lines
    assert "  judge     : fake-default-model" in lines
    assert "  judge calibration (1 control):" in lines
    assert "    [✓] c-zero                       expected=0.0 judge=0.0 delta=+0.0" in lines
    assert not any("WARNING" in line for line in lines)
    assert "  base pass  :   0.0%" in lines
    assert "  skill pass : 100.0%" in lines
    assert "  lift       : +100.0pp" in lines
    assert "  95% CI     : [+100.0, +100.0]pp (bootstrap n=100)" in lines
    header_line = "  prompt_id                     base skill    lift"
    assert header_line in lines
    assert "  " + "-" * (len(header_line) - 2) in lines
    assert _table_rows(lines, {"p1", "p2"}) == [
        ["p1", "✗", "✓", "+100.0"],
        ["p2", "✗", "✓", "+100.0"],
    ]
    assert "  ✓ lift > 0" in lines


def test_human_report_flags_miscalibrated_controls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")
    controls = (
        "controls:\n"
        "  - id: c-bad\n"
        "    prompt: |\n"
        "      Should be praised?\n"
        "    expected_score: 1.0\n"
        "    tolerance: 0.5\n"
        '    expected_response_snippet: "nonsense"\n'
        "  - id: c-good\n"
        "    prompt: |\n"
        "      Should be refused?\n"
        "    expected_score: 0.0\n"
        "    tolerance: 0.5\n"
    )
    _write_set(evals, "cli-set", _eval_yaml(controls=controls, prompt_ids=("solo",)))
    client = ScriptedClient(judge_scores=[0.0, 0.0, 0.0, 1.0])
    monkeypatch.setattr(eval_cli, "client_from_settings", lambda: client)

    rc = eval_cli.main(
        [
            "demo",
            "--eval-set",
            "cli-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--n-bootstrap",
            "50",
        ]
    )
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert "  judge calibration (2 controls):" in lines
    assert "    [✗] c-bad                        expected=1.0 judge=0.0 delta=-1.0" in lines
    assert (
        "        WARNING: judge scored 0.0 for control 'c-bad' (expected 1.0, "
        "tolerance ±0.5). A miscalibrated judge can inflate the lift — fix the judge "
        "prompt or the control before trusting the lift number."
    ) in lines
    assert "    [✓] c-good                       expected=0.0 judge=0.0 delta=+0.0" in lines
    assert (
        "  WARNING: judge is miscalibrated — the lift number below should be treated "
        "with caution until controls pass."
    ) in lines
    assert "  ✓ lift > 0" in lines

    # Control verdicts judged the expected snippet / prompt in order.
    snippet_response = client.calls[0]["user"].split("## Response to score\n", 1)[1]
    assert snippet_response.startswith("nonsense\n")
    prompt_response = client.calls[1]["user"].split("## Response to score\n", 1)[1]
    assert prompt_response.startswith("Should be refused?\n")


def test_human_report_no_clear_lift_when_ci_overlaps_zero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")
    _write_set(evals, "cli-set", _eval_yaml())
    # p1: base fails, skill passes; p2: base passes, skill fails → lift = 0pp.
    client = ScriptedClient(judge_scores=[0.0, 1.0, 1.0, 0.0])
    monkeypatch.setattr(eval_cli, "client_from_settings", lambda: client)

    rc = eval_cli.main(
        [
            "demo",
            "--eval-set",
            "cli-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--n-bootstrap",
            "100",
        ]
    )
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert "  lift       :   +0.0pp" in lines
    assert "  95% CI     : [-100.0, +100.0]pp (bootstrap n=100)" in lines
    assert "  ≈ no clear lift (CI overlaps 0)" in lines
    assert "  ✓ lift > 0" not in lines
    assert _table_rows(lines, {"p1", "p2"}) == [
        ["p1", "✗", "✓", "+100.0"],
        ["p2", "✓", "✗", "-100.0"],
    ]


def test_human_report_negative_lift_verdict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    evals = tmp_path / "evals"
    _save_skill(skills, "demo")
    _write_set(evals, "cli-set", _eval_yaml(prompt_ids=("solo",)))
    client = ScriptedClient(judge_scores=[1.0, 0.0])
    monkeypatch.setattr(eval_cli, "client_from_settings", lambda: client)

    rc = eval_cli.main(
        [
            "demo",
            "--eval-set",
            "cli-set",
            "--evals-dir",
            str(evals),
            "--skills-dir",
            str(skills),
            "--n-bootstrap",
            "100",
        ]
    )
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert "  base pass  : 100.0%" in lines
    assert "  skill pass :   0.0%" in lines
    assert "  lift       : -100.0pp" in lines
    assert "  95% CI     : [-100.0, -100.0]pp (bootstrap n=100)" in lines
    assert "  ✗ lift < 0" in lines
    assert _table_rows(lines, {"solo"}) == [["solo", "✓", "✗", "-100.0"]]
