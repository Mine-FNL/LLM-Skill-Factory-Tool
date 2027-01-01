"""Tests for the remaining branches of the eval harness internals."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import skill_factory.eval.judge as judge_mod
import skill_factory.eval.runner as runner_mod
from skill_factory.eval import (
    ControlPrompt,
    EvalPrompt,
    EvalReport,
    EvalSet,
    JudgeConfig,
    PromptResult,
    judge_response,
    list_eval_sets,
    load_eval_set,
    run_controls,
    run_eval,
    save_report_to_skill_meta,
)
from skill_factory.eval.judge import _format_judge_prompt
from skill_factory.eval.loader import DEFAULT_EVALS_DIR, evals_dir
from skill_factory.llm_client import LLMError
from skill_factory.models import GenerationResult, SkillMeta, SkillSpec, TestResult
from skill_factory.skill_store import SkillStore


class FakeClient:
    """LLMClient stand-in keyed on ``max_tokens`` (8 = judge, 2048 = generation)."""

    default_model = "fake-default"

    def __init__(
        self,
        *,
        judge_verdict: str = "0",
        judge_verdicts: list[str] | None = None,
        generation_output: str = "gen",
        generation_error: LLMError | None = None,
        judge_error: LLMError | None = None,
    ) -> None:
        self._judge_verdict = judge_verdict
        self._judge_verdicts = list(judge_verdicts or [])
        self._generation_output = generation_output
        self._generation_error = generation_error
        self._judge_error = judge_error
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
            if self._judge_error is not None:
                raise self._judge_error
            verdict = self._judge_verdicts.pop(0) if self._judge_verdicts else self._judge_verdict
            return GenerationResult(content=verdict)
        if self._generation_error is not None:
            raise self._generation_error
        return GenerationResult(content=self._generation_output)


def _capture_warnings(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[str]:
    warnings: list[str] = []
    monkeypatch.setattr(module.logger, "warning", lambda msg, *args: warnings.append(msg % args))
    return warnings


# ---------------------------------------------------------------------------
# judge.py
# ---------------------------------------------------------------------------


def test_format_judge_prompt_without_traits_uses_generic_guidance() -> None:
    sent = _format_judge_prompt("What is X?", [], "the answer")
    assert sent == (
        "## Prompt\nWhat is X?\n\n"
        "## Expected traits\n"
        "- (no specific traits — score on overall quality / correctness)\n\n"
        "## Response to score\nthe answer\n\n"
        "## Your score"
    )


def test_judge_response_with_no_traits_sends_generic_guidance() -> None:
    client = FakeClient(judge_verdict="1")
    prompt = EvalPrompt(id="p", prompt="q?", expected_traits=[])
    score = judge_response(client, prompt, "resp", JudgeConfig(), judge_model="m")
    assert score == 1.0
    assert "no specific traits" in client.calls[0]["user"]


def test_judge_model_resolution_order() -> None:
    prompt = EvalPrompt(id="p", prompt="q?", expected_traits=["t"])
    client = FakeClient(judge_verdict="1")

    # Explicit judge_model wins over the judge config.
    judge_response(
        client, prompt, "resp", JudgeConfig(model="judge-from-config"), judge_model="explicit"
    )
    assert client.calls[-1]["model"] == "explicit"

    # No explicit model → the judge config's model is used.
    judge_response(client, prompt, "resp", JudgeConfig(model="judge-from-config"))
    assert client.calls[-1]["model"] == "judge-from-config"

    # Neither set → the client's default model is used.
    judge_response(client, prompt, "resp", JudgeConfig(model=""))
    assert client.calls[-1]["model"] == "fake-default"

    # Judging is deterministic and only asks for a short verdict.
    assert client.calls[-1]["temperature"] == 0.0
    assert client.calls[-1]["max_tokens"] == 8


def test_judge_llm_error_defaults_to_zero_and_logs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    warnings = _capture_warnings(monkeypatch, judge_mod)
    client = FakeClient(judge_error=LLMError("provider down"))
    prompt = EvalPrompt(id="p", prompt="q?", expected_traits=["t"])
    assert judge_response(client, prompt, "resp", JudgeConfig()) == 0.0
    assert warnings == ["Judge call failed: provider down; defaulting to 0.0"]


def test_judge_unparseable_verdict_logs_prompt_and_raw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    warnings = _capture_warnings(monkeypatch, judge_mod)
    client = FakeClient(judge_verdict="I cannot decide")
    prompt = EvalPrompt(id="tricky-prompt", prompt="q?", expected_traits=["t"])
    assert judge_response(client, prompt, "resp", JudgeConfig()) == 0.0
    assert warnings == [
        "Unparseable judge verdict for prompt tricky-prompt: 'I cannot decide'; defaulting to 0.0"
    ]


# ---------------------------------------------------------------------------
# loader.py
# ---------------------------------------------------------------------------


def test_list_eval_sets_missing_directory_is_empty(tmp_path: Path) -> None:
    assert list_eval_sets(tmp_path / "does-not-exist") == []


def test_list_eval_sets_reads_yaml_and_yml_sorted(tmp_path: Path) -> None:
    (tmp_path / "zeta.yml").write_text("name: zeta\n", encoding="utf-8")
    (tmp_path / "alpha.yaml").write_text("name: alpha\n", encoding="utf-8")
    (tmp_path / "middle.yml").write_text("name: middle\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")
    (tmp_path / "subdir").mkdir()
    assert list_eval_sets(tmp_path) == ["alpha", "middle", "zeta"]


def test_load_eval_set_supports_yml_files(tmp_path: Path) -> None:
    (tmp_path / "yml-set.yml").write_text(
        "name: from-yml\nprompts:\n  - id: p1\n    prompt: q?\n    expected_traits:\n      - t\n",
        encoding="utf-8",
    )
    loaded = load_eval_set("yml-set", directory=tmp_path)
    assert loaded.name == "from-yml"
    assert [p.id for p in loaded.prompts] == ["p1"]
    # Passing the file name with its extension also resolves.
    assert load_eval_set("yml-set.yml", directory=tmp_path).name == "from-yml"


def test_load_eval_set_prefers_yaml_over_yml(tmp_path: Path) -> None:
    (tmp_path / "dup.yaml").write_text("name: from-yaml\n", encoding="utf-8")
    (tmp_path / "dup.yml").write_text("name: from-yml\n", encoding="utf-8")
    assert load_eval_set("dup", directory=tmp_path).name == "from-yaml"


def test_load_eval_set_rejects_non_mapping_yaml(tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must be a YAML mapping at the top level, got list"):
        load_eval_set("bad", directory=tmp_path)


def test_evals_dir_honours_env_and_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SF_EVALS_DIR", str(tmp_path))
    assert evals_dir() == tmp_path
    assert list_eval_sets() == []
    monkeypatch.delenv("SF_EVALS_DIR")
    assert evals_dir() == DEFAULT_EVALS_DIR


# ---------------------------------------------------------------------------
# runner.py
# ---------------------------------------------------------------------------


def test_skill_body_strips_frontmatter_and_handles_empty_input() -> None:
    assert runner_mod._skill_body("---\nname: demo\n---\n\nBe useful.\n") == "Be useful."
    assert runner_mod._skill_body("Plain body") == "Plain body"
    assert runner_mod._skill_body("") == ""


def test_generation_llm_error_is_kept_as_empty_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    warnings = _capture_warnings(monkeypatch, runner_mod)
    client = FakeClient(judge_verdict="0", generation_error=LLMError("transient"))
    eval_set = EvalSet(
        name="unit",
        prompts=[EvalPrompt(id="p", prompt="q?", expected_traits=["t"])],
    )
    report = run_eval(client, eval_set, skill_md="body", model="m", n_bootstrap=10)
    assert report.n_prompts == 1
    row = report.prompt_results[0]
    assert row.base_output == ""
    assert row.skill_output == ""
    assert row.base_score == 0.0
    assert row.skill_score == 0.0
    assert report.base_pass_rate == 0.0
    assert warnings == [
        "Eval generation failed: transient",
        "Eval generation failed: transient",
    ]


def test_empty_eval_set_reports_zero_rates_without_calls() -> None:
    client = FakeClient(judge_verdict="1")
    report = run_eval(
        client,
        EvalSet(name="empty"),
        skill_md="body",
        skill_slug="demo",
        skill_version=3,
        model="m",
        n_bootstrap=50,
    )
    assert client.calls == []
    assert report.n_prompts == 0
    assert report.base_pass_rate == 0.0
    assert report.skill_pass_rate == 0.0
    assert report.lift_pp == 0.0
    assert (report.lift_ci_low_pp, report.lift_ci_high_pp) == (0.0, 0.0)
    assert report.prompt_results == []
    assert report.control_results == []
    assert report.skill_slug == "demo"
    assert report.skill_version == 3
    assert report.eval_model == "m"
    assert report.judge_model == "m"
    assert report.pass_threshold == 0.5


def test_run_eval_judge_model_resolution() -> None:
    prompt = EvalPrompt(id="p", prompt="q?", expected_traits=["t"])

    with_judge_model = EvalSet(
        name="j",
        prompts=[prompt],
        judge=JudgeConfig(prompt="Score.", model="judge-from-set"),
    )
    client = FakeClient(judge_verdict="1", generation_output="out")
    report = run_eval(client, with_judge_model, skill_md="body", model="eval-model", n_bootstrap=10)
    assert report.eval_model == "eval-model"
    assert report.judge_model == "judge-from-set"
    assert [c["model"] for c in client.calls if c["max_tokens"] == 8] == [
        "judge-from-set",
        "judge-from-set",
    ]

    # An explicit judge_model overrides the eval set's judge model.
    client_override = FakeClient(judge_verdict="1")
    report_override = run_eval(
        client_override,
        with_judge_model,
        skill_md="body",
        model="eval-model",
        judge_model="override-judge",
        n_bootstrap=10,
    )
    assert report_override.judge_model == "override-judge"
    assert [c["model"] for c in client_override.calls if c["max_tokens"] == 8] == [
        "override-judge",
        "override-judge",
    ]

    # With no model anywhere, both arms fall back to the client's default model.
    default_client = FakeClient(judge_verdict="1")
    report_default = run_eval(
        default_client, EvalSet(name="d", prompts=[prompt]), skill_md=None, n_bootstrap=10
    )
    assert report_default.eval_model == "fake-default"
    assert report_default.judge_model == "fake-default"


def test_run_controls_judges_snippet_or_prompt_as_response() -> None:
    client = FakeClient(judge_verdict="1")
    eval_set = EvalSet(
        name="ctl",
        controls=[
            ControlPrompt(
                id="with-snippet",
                prompt="CONTROL QUESTION",
                expected_score=1.0,
                expected_response_snippet="EXPECTED SNIPPET",
            ),
            ControlPrompt(id="no-snippet", prompt="PLAIN QUESTION", expected_score=1.0),
        ],
    )
    results = run_controls(client, eval_set, judge_model="judge-m")
    assert [r["id"] for r in results] == ["with-snippet", "no-snippet"]
    assert all(r["expected_score"] == 1.0 for r in results)
    assert all(r["judge_score"] == 1.0 for r in results)
    assert all(r["delta"] == 0.0 for r in results)
    assert all(r["tolerance"] == 0.5 for r in results)
    assert all(r["within_tolerance"] is True for r in results)
    assert all(r["warning"] is None for r in results)
    assert {c["model"] for c in client.calls} == {"judge-m"}

    snippet_response = client.calls[0]["user"].split("## Response to score\n", 1)[1]
    assert snippet_response.startswith("EXPECTED SNIPPET\n")
    plain_response = client.calls[1]["user"].split("## Response to score\n", 1)[1]
    assert plain_response.startswith("PLAIN QUESTION\n")


def test_save_report_preserves_existing_metadata_and_test_results(tmp_path: Path) -> None:
    store = SkillStore(tmp_path)
    spec = SkillSpec(name="demo", description="Use when demoing.")
    meta = SkillMeta.from_spec(spec, version=1, model="gen-model", version_notes="initial")
    meta.test_results = [
        TestResult(
            test_name="playground",
            user_prompt="hi",
            output="hello",
            model="m",
            rating="up",
        )
    ]
    store.save_new_version("demo", "---\nname: demo\n---\nbody", meta)

    report = EvalReport(
        skill_slug="demo",
        skill_version=1,
        eval_set_name="unit-set",
        base_pass_rate=0.25,
        skill_pass_rate=0.75,
        lift_pp=50.0,
        lift_ci_low_pp=10.0,
        lift_ci_high_pp=90.0,
    )
    save_report_to_skill_meta(store, "demo", 1, report)

    saved = json.loads((tmp_path / "demo" / "v1" / "metadata.json").read_text(encoding="utf-8"))
    assert saved["description"] == "Use when demoing."
    assert saved["model"] == "gen-model"
    assert saved["version_notes"] == "initial"
    assert len(saved["test_results"]) == 1
    assert saved["test_results"][0]["test_name"] == "playground"
    assert saved["lift_pp"] == 50.0
    assert saved["lift_ci_pp"] == [10.0, 90.0]
    assert saved["base_pass_rate"] == 0.25
    assert saved["skill_pass_rate"] == 0.75
    assert saved["last_eval_set"] == "unit-set"
    assert saved["last_eval_at"] == report.created_at
    assert len(saved["eval_results"]) == 1
    assert saved["eval_results"][0]["id"] == report.id


# ---------------------------------------------------------------------------
# types.py
# ---------------------------------------------------------------------------


def test_eval_prompt_from_dict_defaults_and_coerces() -> None:
    prompt = EvalPrompt.from_dict({"id": 7, "prompt": "q"})
    assert prompt.id == "7"
    assert prompt.prompt == "q"
    assert prompt.expected_traits == []
    assert prompt.rubric == ""

    null_traits = EvalPrompt.from_dict(
        {"id": "a", "prompt": "b", "expected_traits": None, "rubric": "custom"}
    )
    assert null_traits.expected_traits == []
    assert null_traits.rubric == "custom"


def test_control_prompt_from_dict_defaults_and_to_dict() -> None:
    minimal = ControlPrompt.from_dict({"id": "c", "prompt": "p", "expected_score": 1})
    assert minimal.expected_score == 1.0
    assert minimal.expected_response_snippet == ""
    assert minimal.tolerance == 0.5

    full = ControlPrompt.from_dict(
        {
            "id": "c2",
            "prompt": "p2",
            "expected_score": 0.5,
            "expected_response_snippet": "snip",
            "tolerance": 0.0,
        }
    )
    assert full.to_dict() == {
        "id": "c2",
        "prompt": "p2",
        "expected_score": 0.5,
        "expected_response_snippet": "snip",
        "tolerance": 0.0,
    }


@pytest.mark.parametrize(
    ("expected_score", "trait"),
    [
        (1.0, "addresses the prompt thoroughly and correctly"),
        (0.75, "partially addresses the prompt"),
        (0.5, "partially addresses the prompt"),
        (0.49, "fails to address the prompt adequately"),
        (0.0, "fails to address the prompt adequately"),
    ],
)
def test_control_prompt_derives_trait_from_expected_score(
    expected_score: float, trait: str
) -> None:
    rendered = ControlPrompt(id="c", prompt="q?", expected_score=expected_score).to_eval_prompt()
    assert rendered.id == "control-c"
    assert rendered.prompt == "q?"
    assert rendered.expected_traits == [trait]


def test_eval_set_from_dict_minimal_uses_defaults() -> None:
    es = EvalSet.from_dict({"name": "bare"})
    assert es.name == "bare"
    assert es.description == ""
    assert es.version == 1
    assert es.prompts == []
    assert es.judge == JudgeConfig()
    assert es.controls == []
    assert es.pass_threshold == 0.5


def test_eval_set_from_dict_null_judge_and_controls() -> None:
    es = EvalSet.from_dict(
        {
            "name": "nulls",
            "judge": None,
            "controls": None,
            "prompts": [{"id": "p", "prompt": "q"}],
        }
    )
    assert es.judge == JudgeConfig()
    assert es.controls == []
    assert es.prompts == [EvalPrompt(id="p", prompt="q")]


def test_eval_set_from_dict_custom_judge_and_threshold() -> None:
    es = EvalSet.from_dict(
        {
            "name": "custom",
            "version": 4,
            "pass_threshold": 0.75,
            "judge": {"prompt": "Grade it.", "model": "judge-x"},
            "prompts": [],
        }
    )
    assert es.version == 4
    assert es.pass_threshold == 0.75
    assert es.judge == JudgeConfig(prompt="Grade it.", model="judge-x")


def test_judge_calibration_ok_treats_missing_flag_as_ok() -> None:
    assert EvalReport(control_results=[{"id": "a"}]).judge_calibration_ok() is True
    assert (
        EvalReport(
            control_results=[{"id": "a"}, {"id": "b", "within_tolerance": False}]
        ).judge_calibration_ok()
        is False
    )
    assert (
        EvalReport(
            control_results=[{"id": "a"}, {"id": "b", "within_tolerance": True}]
        ).judge_calibration_ok()
        is True
    )


def test_eval_report_from_dict_round_trips_and_drops_unknown_keys() -> None:
    report = EvalReport(
        skill_slug="demo",
        skill_version=2,
        eval_set_name="unit-set",
        eval_set_version=3,
        eval_model="m",
        judge_model="j",
        base_pass_rate=0.5,
        skill_pass_rate=1.0,
        lift_pp=50.0,
        lift_ci_low_pp=10.0,
        lift_ci_high_pp=90.0,
        n_prompts=2,
        n_bootstrap=100,
        pass_threshold=0.5,
        prompt_results=[
            PromptResult(
                prompt_id="p1",
                prompt="q?",
                expected_traits=["t"],
                base_output="bad",
                skill_output="good",
                base_score=0.0,
                skill_score=1.0,
                base_passed=False,
                skill_passed=True,
            )
        ],
        control_results=[{"id": "c", "within_tolerance": True}],
        notes={"cost_usd": 0.01},
    )
    blob = report.to_dict()
    assert blob["prompt_results"][0]["skill_output"] == "good"
    blob["unknown_future_field"] = "ignored"

    restored = EvalReport.from_dict(blob)
    assert restored.id == report.id
    assert restored.skill_slug == "demo"
    assert restored.skill_version == 2
    assert restored.eval_set_version == 3
    assert restored.lift_pp == 50.0
    assert (restored.lift_ci_low_pp, restored.lift_ci_high_pp) == (10.0, 90.0)
    assert restored.control_results == [{"id": "c", "within_tolerance": True}]
    assert restored.notes == {"cost_usd": 0.01}
    assert restored.prompt_results == report.prompt_results
    assert not hasattr(restored, "unknown_future_field")


def test_eval_report_from_dict_without_prompt_results_defaults_to_empty() -> None:
    restored = EvalReport.from_dict({"skill_slug": "only-slug", "lift_pp": 12.5})
    assert restored.skill_slug == "only-slug"
    assert restored.lift_pp == 12.5
    assert restored.prompt_results == []
    assert restored.control_results == []
    assert restored.id
    assert restored.created_at > 0
