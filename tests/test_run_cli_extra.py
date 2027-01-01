"""Extra tests for the ``run`` CLI and runner paths."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

import skill_factory.run.cli as run_cli
import skill_factory.run.runner as run_runner
from skill_factory.llm_client import LLMError
from skill_factory.models import GenerationResult, SkillMeta
from skill_factory.run import run_skill
from skill_factory.skill_store import SkillStore

DEFAULT_USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


class FakeClient:
    """Minimal LLMClient stand-in that returns a canned response or error."""

    default_model = "fake-model"

    def __init__(
        self,
        content: str = "Hello back.",
        *,
        usage: dict[str, Any] | None = None,
        error: LLMError | None = None,
    ) -> None:
        self._content = content
        self._usage = dict(DEFAULT_USAGE) if usage is None else usage
        self._error = error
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
        if self._error is not None:
            raise self._error
        return GenerationResult(
            content=self._content,
            model=model or self.default_model,
            usage=self._usage,
        )


class _VersionlessStore:
    """SkillStore stand-in that claims existence but reports no versions."""

    def exists(self, slug: str, version: int | None = None) -> bool:
        return True

    def latest_version(self, slug: str) -> int | None:
        return None


def _skill_content(slug: str, body: str = "# System Prompt Body") -> str:
    return f"---\nname: {slug}\n---\n{body}\nYou are a precise, careful assistant.\n"


def _save_skill(
    skills_dir: Path,
    slug: str = "cli-skill",
    *,
    content: str | None = None,
    description: str = "Use when testing the run CLI end-to-end.",
) -> int:
    store = SkillStore(skills_dir)
    meta = SkillMeta(name=slug, description=description)
    text = content if content is not None else _skill_content(slug)
    return store.save_new_version(slug, text, meta)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep settings away from the repo's skills/ directory."""

    monkeypatch.setenv("SKILLS_DIR", str(tmp_path / "no-skills"))


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def test_parser_defaults() -> None:
    args = run_cli._build_parser().parse_args(["demo", "-p", "hello"])
    assert args.slug == "demo"
    assert args.prompt == "hello"
    assert args.version is None
    assert args.model is None
    assert args.temperature == 0.7
    assert args.max_tokens == 1024
    assert args.skills_dir is None
    assert args.json is False
    assert args.show_system is False
    assert args.quiet is False


def test_parser_accepts_all_flags() -> None:
    args = run_cli._build_parser().parse_args(
        [
            "slug",
            "--prompt",
            "p",
            "-v",
            "2",
            "-m",
            "model-x",
            "-t",
            "0.1",
            "--max-tokens",
            "64",
            "--skills-dir",
            "/skills",
            "--json",
            "--show-system",
            "-q",
        ]
    )
    assert args.slug == "slug"
    assert args.prompt == "p"
    assert args.version == 2
    assert args.model == "model-x"
    assert args.temperature == 0.1
    assert args.max_tokens == 64
    assert args.skills_dir == "/skills"
    assert args.json is True
    assert args.show_system is True
    assert args.quiet is True


# ---------------------------------------------------------------------------
# CLI paths
# ---------------------------------------------------------------------------


def test_cli_uses_settings_skills_dir_when_flag_omitted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "from-settings")
    monkeypatch.setenv("SKILLS_DIR", str(skills))
    fake = FakeClient(content="settings output")
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: fake)

    rc = run_cli.main(["from-settings", "-p", "hi", "--quiet"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "settings output"
    assert fake.calls[0]["system"].startswith("# System Prompt Body")


def test_cli_client_build_failure_exits_2(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _boom() -> FakeClient:
        raise LLMError("No API key configured for this provider.")

    monkeypatch.setattr(run_cli, "client_from_settings", _boom)
    rc = run_cli.main(["demo", "-p", "hi", "--skills-dir", str(tmp_path)])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "error: could not build LLM client: No API key configured for this provider.\n"
    )


def test_cli_json_for_missing_skill_returns_1_and_ok_false(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: FakeClient())
    rc = run_cli.main(["nope", "-p", "hi", "--json", "--skills-dir", str(tmp_path / "skills")])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    blob = json.loads(captured.out)
    assert blob["ok"] is False
    assert blob["error"] == "skill 'nope' (version=latest) not found"
    assert blob["skill_slug"] == "nope"
    assert blob["skill_version"] == 0
    assert blob["output"] == ""
    assert blob["model"] == "fake-model"
    assert blob["prompt"] == "hi"


def test_cli_human_output_lists_header_description_output_and_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "cli-skill")
    fake = FakeClient(content="The answer.")
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: fake)

    rc = run_cli.main(
        ["cli-skill", "-p", "Tell me", "--skills-dir", str(skills), "--model", "custom-model"]
    )
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(r"▶ skill: cli-skill v1 on custom-model \(\d+ms\)", lines[0])
    assert lines[1] == "  Use when testing the run CLI end-to-end."
    assert lines[2] == ""
    assert lines[3] == "The answer."
    assert lines[4] == ""
    assert lines[5] == "  usage: prompt_tokens=10 completion_tokens=5 total_tokens=15"
    assert lines[6] == ""
    assert len(lines) == 7

    call = fake.calls[0]
    assert call["model"] == "custom-model"
    assert call["user"] == "Tell me"
    assert call["temperature"] == 0.7
    assert call["max_tokens"] == 1024
    assert call["system"] == ("# System Prompt Body\nYou are a precise, careful assistant.")


def test_cli_show_system_prints_skill_body_before_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "cli-skill")
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: FakeClient(content="out"))

    rc = run_cli.main(["cli-skill", "-p", "x", "--show-system", "--skills-dir", str(skills)])
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[2] == ""
    assert lines[3] == "  --- system prompt (skill body) ---"
    assert lines[4] == "# System Prompt Body"
    assert lines[5] == "You are a precise, careful assistant."
    assert lines[6] == "  --- end system prompt ---"
    assert lines[7] == ""
    assert lines[8] == "out"


def test_cli_show_system_without_frontmatter_prints_whole_content(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "plain-skill", content="Plain body without frontmatter.\n")
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: FakeClient(content="out"))

    rc = run_cli.main(["plain-skill", "-p", "x", "--show-system", "--skills-dir", str(skills)])
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[3] == "  --- system prompt (skill body) ---"
    assert lines[4] == "Plain body without frontmatter."
    assert lines[5] == "  --- end system prompt ---"


def test_cli_omits_usage_block_when_client_reports_no_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "cli-skill")
    monkeypatch.setattr(
        run_cli, "client_from_settings", lambda: FakeClient(content="out", usage={})
    )

    rc = run_cli.main(["cli-skill", "-p", "x", "--skills-dir", str(skills)])
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[3] == "out"
    assert lines[4] == ""
    assert len(lines) == 5
    assert not any("usage" in line for line in lines)


def test_cli_usage_line_skips_none_and_missing_token_keys(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "cli-skill")
    partial = {"prompt_tokens": 4, "completion_tokens": None, "total_tokens": 9}
    monkeypatch.setattr(
        run_cli, "client_from_settings", lambda: FakeClient(content="out", usage=partial)
    )

    rc = run_cli.main(["cli-skill", "-p", "x", "--skills-dir", str(skills)])
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[5] == "  usage: prompt_tokens=4 total_tokens=9"

    # A usage dict with no recognised, non-null keys prints no usage block at all.
    monkeypatch.setattr(
        run_cli,
        "client_from_settings",
        lambda: FakeClient(content="out", usage={"prompt_tokens": None, "cache": 3}),
    )
    rc = run_cli.main(["cli-skill", "-p", "x", "--skills-dir", str(skills)])
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5
    assert not any("usage" in line for line in lines)


def test_cli_forwards_version_model_temperature_and_max_tokens(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "multi", content="---\nname: multi\n---\n# V1 body\n")
    _save_skill(skills, "multi", content="---\nname: multi\n---\n# V2 body\n")
    fake = FakeClient(content="ok")
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: fake)

    rc = run_cli.main(
        [
            "multi",
            "-p",
            "x",
            "-v",
            "1",
            "-m",
            "model-x",
            "-t",
            "0.2",
            "--max-tokens",
            "64",
            "--skills-dir",
            str(skills),
        ]
    )
    assert rc == 0
    call = fake.calls[0]
    assert call["system"] == "# V1 body"
    assert call["model"] == "model-x"
    assert call["temperature"] == 0.2
    assert call["max_tokens"] == 64
    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(r"▶ skill: multi v1 on model-x \(\d+ms\)", lines[0])


def test_cli_omits_description_line_when_meta_has_none(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skills = tmp_path / "skills"
    _save_skill(skills, "bare", description="")
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: FakeClient(content="out"))

    rc = run_cli.main(["bare", "-p", "x", "--skills-dir", str(skills)])
    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(r"▶ skill: bare v1 on fake-model \(\d+ms\)", lines[0])
    assert lines[1] == ""
    assert lines[2] == "out"


# ---------------------------------------------------------------------------
# Runner paths
# ---------------------------------------------------------------------------


def test_run_skill_reports_no_versions_for_versionless_store() -> None:
    fake = FakeClient()
    result = run_skill(_VersionlessStore(), fake, slug="ghost", prompt="q")
    assert result.ok is False
    assert result.error == "skill 'ghost' has no versions"
    assert result.skill_version == 0
    assert result.model == "fake-model"
    assert result.output == ""
    assert fake.calls == []


def test_run_skill_empty_skill_md_returns_empty_body_error(tmp_path: Path) -> None:
    store = SkillStore(tmp_path)
    meta = SkillMeta(name="empty", description="Empty body skill.")
    store.save_new_version("empty", "", meta)
    fake = FakeClient()

    result = run_skill(store, fake, slug="empty", prompt="q")
    assert result.ok is False
    assert result.error == "skill 'empty' v1 has empty body"
    assert result.skill_version == 1
    assert result.skill_description == "Empty body skill."
    assert result.model == "fake-model"
    assert result.output == ""
    assert fake.calls == []


def test_run_skill_model_call_failure_returns_error_result(tmp_path: Path) -> None:
    store = SkillStore(tmp_path)
    meta = SkillMeta(name="fails", description="Will fail.")
    store.save_new_version("fails", "---\nname: fails\n---\nBody.", meta)
    fake = FakeClient(error=LLMError("upstream exploded"))

    result = run_skill(store, fake, slug="fails", prompt="q", model="m-x")
    assert result.ok is False
    assert result.error == "model call failed: upstream exploded"
    assert result.output == ""
    assert result.usage == {}
    assert result.elapsed_ms == 0
    assert result.model == "m-x"
    assert result.skill_version == 1
    assert result.skill_description == "Will fail."
    assert fake.calls[0]["model"] == "m-x"


def test_run_skill_missing_skill_keeps_requested_version(tmp_path: Path) -> None:
    store = SkillStore(tmp_path)
    fake = FakeClient()

    result = run_skill(store, fake, slug="nope", prompt="q", version=7)
    assert result.ok is False
    assert result.error == "skill 'nope' (version=7) not found"
    assert result.skill_version == 7
    assert result.skill_description == ""
    assert result.model == "fake-model"
    assert fake.calls == []


def test_run_skill_without_metadata_uses_empty_description(tmp_path: Path) -> None:
    vdir = tmp_path / "nometa" / "v1"
    vdir.mkdir(parents=True)
    (vdir / "SKILL.md").write_text("---\nname: nometa\n---\nBody only.\n", encoding="utf-8")
    store = SkillStore(tmp_path)
    fake = FakeClient(content="hi")

    result = run_skill(store, fake, slug="nometa", prompt="q")
    assert result.ok is True
    assert result.skill_version == 1
    assert result.skill_description == ""
    assert result.output == "hi"
    assert fake.calls[0]["system"] == "Body only."


def test_resolve_meta_falls_back_to_stub_when_lookup_fails(tmp_path: Path) -> None:
    store = SkillStore(tmp_path)
    meta = run_runner._resolve_meta(store, "ghost", None)
    assert meta.name == "ghost"
    assert meta.description == ""
    assert meta.version == 1


def test_resolve_skill_md_strips_frontmatter_and_handles_empty() -> None:
    assert run_runner._resolve_skill_md("---\nname: x\n---\n\nBody text\n") == (
        "",
        "Body text",
    )
    assert run_runner._resolve_skill_md("No frontmatter here") == (
        "",
        "No frontmatter here",
    )
    assert run_runner._resolve_skill_md("") == ("", "")


def test_cli_show_system_survives_unterminated_frontmatter(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression: an unclosed frontmatter block used to crash --show-system."""

    skills = tmp_path / "skills"
    _save_skill(
        skills,
        "unterminated",
        content="---\nname: unterminated\nBody after an unclosed block.\n",
    )
    monkeypatch.setattr(run_cli, "client_from_settings", lambda: FakeClient(content="out"))

    rc = run_cli.main(["unterminated", "-p", "x", "--show-system", "--skills-dir", str(skills)])

    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    start = lines.index("  --- system prompt (skill body) ---")
    end = lines.index("  --- end system prompt ---")
    # With no closing delimiter the whole document is the body, as the runner sees it.
    assert lines[start + 1 : end] == ["---", "name: unterminated", "Body after an unclosed block."]
