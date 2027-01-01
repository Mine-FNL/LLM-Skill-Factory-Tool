"""Tests for the Streamlit UI layer (``ui/``): shared helpers and page modules.

Pages are driven through Streamlit's AppTest harness with a tmp skills directory
and session-only API key, so no network or repository files are written.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import skill_factory.config as config_module
import ui.batch_page as batch_page
import ui.config_page as config_page
import ui.editor_page as editor_page
import ui.new_skill_page as new_skill_page
import ui.playground_page as playground_page
from skill_factory.frontmatter import split_frontmatter
from skill_factory.llm_client import LLMError
from skill_factory.models import (
    GenerationResult,
    SkillMeta,
    SkillSpec,
    TestResult,
)
from skill_factory.presets import entity_labels, load_preset
from skill_factory.providers import PROVIDERS
from skill_factory.references import PDF_AVAILABLE
from skill_factory.skill_store import SkillStore
from ui import (
    PAGE_EDITOR,
    PAGE_PLAYGROUND,
    token_badge,
)

APP_PATH = Path(__file__).resolve().parent.parent / "app.py"
PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"
OPENROUTER_DEFAULT_MODEL = PROVIDERS["openrouter"].default_model
REQUIRE_KEY_WARNING = "Set an API key for your selected provider on the **Config** page first."

_ENV_VARS = (
    "OPENROUTER_API_KEY",
    "MINIMAX_API_KEY",
    "MOONSHOT_API_KEY",
    "LLM_API_KEY",
    "LLM_PROVIDER",
    "SKILLS_DIR",
    "APP_TITLE",
    "APP_URL",
    "OPENROUTER_APP_TITLE",
    "OPENROUTER_APP_URL",
    "OPENROUTER_DEFAULT_MODEL",
    "MINIMAX_DEFAULT_MODEL",
    "KIMI_DEFAULT_MODEL",
    "CUSTOM_DEFAULT_MODEL",
    "LLM_TIMEOUT",
    "LLM_MAX_RETRIES",
    "SF_MAX_REF_TEXT_BYTES",
    "SF_MAX_UPLOAD_BYTES",
    "SF_MAX_NAME_LEN",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    # Never let get_settings() pick up a developer .env from the repo root.
    monkeypatch.setattr(config_module, "_ENV_LOADED", True)


def _skill_md(
    slug: str = "alpha-skill",
    *,
    description: str = ("Use when reviewing REST APIs for idempotency and pagination correctness."),
) -> str:
    return f"""---
name: {slug}
description: {description}
---

# {slug}

Always check idempotency keys in every request.

## Examples

Example: a POST with an Idempotency-Key header returns the original response.
"""


def _seed_skill(
    root: Path,
    slug: str = "alpha-skill",
    *,
    content: str | None = None,
    description: str = "Use when reviewing REST APIs.",
    domain_focus: str = "",
    tags: tuple[str, ...] = ("api", "rest"),
    skill_type: str = "domain-expert",
    base_skill: str | None = None,
    version_notes: str = "",
    test_results: list[TestResult] | None = None,
) -> int:
    store = SkillStore(root)
    md = content if content is not None else _skill_md(slug)
    meta = SkillMeta(
        name=slug,
        description=description,
        skill_type=skill_type,
        domain_focus=domain_focus,
        tags=list(tags),
        base_skill=base_skill,
        version_notes=version_notes,
    )
    if test_results:
        meta.test_results = list(test_results)
    return store.save_new_version(slug, md, meta)


def _test_result(name: str = "run1", rating: str = "up") -> TestResult:
    return TestResult(
        test_name=name,
        user_prompt="prompt",
        output="output",
        model="model",
        rating=rating,
    )


def _app(root: Path, nav: str, *, key: str | None = "test-key", **session) -> AppTest:
    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    if key is not None:
        at.session_state["provider_keys"] = {"openrouter": key}
    at.session_state["skills_dir"] = str(root)
    at.session_state["nav"] = nav
    for session_key, value in session.items():
        at.session_state[session_key] = value
    at.run()
    return at


def _run_script(tmp_path: Path, source: str, *, name: str = "app_script.py", **state) -> AppTest:
    script_path = tmp_path / name
    script_path.write_text(textwrap.dedent(source), encoding="utf-8")
    at = AppTest.from_file(str(script_path), default_timeout=30)
    for key, value in state.items():
        at.session_state[key] = value
    at.run()
    assert not at.exception, at.exception
    return at


def _code_json(at: AppTest) -> dict:
    return json.loads(at.code[-1].value)


def _button(at: AppTest, text: str, *, exact: bool = True):
    matches = [b for b in at.button if (b.label == text if exact else text in b.label)]
    assert len(matches) == 1, (
        f"expected one button for {text!r}, got {[b.label for b in at.button]}"
    )
    return matches[0]


def _input(at: AppTest, *, key: str | None = None, label: str | None = None):
    matches = [
        t
        for t in at.text_input
        if (key is None or t.key == key) and (label is None or t.label == label)
    ]
    assert len(matches) == 1, f"expected one input for {key or label!r}"
    return matches[0]


def _selectbox(at: AppTest, label: str):
    matches = [s for s in at.selectbox if s.label == label]
    assert len(matches) == 1, (
        f"expected one selectbox {label!r}, got {[s.label for s in at.selectbox]}"
    )
    return matches[0]


def _multiselect(at: AppTest, label: str):
    matches = [m for m in at.multiselect if m.label == label]
    assert len(matches) == 1, f"expected one multiselect {label!r}"
    return matches[0]


def _radio(at: AppTest, label: str):
    matches = [r for r in at.radio if r.label == label]
    assert len(matches) == 1, f"expected one radio {label!r}"
    return matches[0]


def _textarea(at: AppTest, *, key: str | None = None, label: str | None = None):
    matches = [
        t
        for t in at.text_area
        if (key is None or t.key == key) and (label is None or t.label == label)
    ]
    assert len(matches) == 1, f"expected one text area for {key or label!r}"
    return matches[0]


class _FakeStreamClient:
    def __init__(
        self, chunks: tuple[str, ...] = ("Hello ", "world"), error: Exception | None = None
    ):
        self.chunks = chunks
        self.error = error
        self.calls: list[dict] = []

    def chat(self, messages, model=None, stream=False):
        self.calls.append({"messages": messages, "model": model, "stream": stream})
        if self.error is not None:
            raise self.error
        return iter(self.chunks)


class _FakeCompleteClient:
    def __init__(self, content: str = "", error: Exception | None = None):
        self.content = content
        self.error = error
        self.calls: list[dict] = []

    def complete(self, *, system, user, model=None, temperature=0.0, **_):
        self.calls.append(
            {"system": system, "user": user, "model": model, "temperature": temperature}
        )
        if self.error is not None:
            raise self.error
        return GenerationResult(content=self.content, model="fake-model")


# ---------------------------------------------------------------------------
# ui/__init__.py helpers
# ---------------------------------------------------------------------------
def test_token_badge_formats_tokens_and_lines():
    assert token_badge("") == "~0 tokens · 0 lines"
    assert token_badge("abcd") == "~1 tokens · 1 lines"
    assert token_badge("a" * 41 + "\nsecond") == "~12 tokens · 2 lines"


def test_ensure_state_initialises_defaults_and_preserves_existing_state(tmp_path):
    source = """
        import json
        import streamlit as st
        from ui import _STATE_DEFAULTS, ensure_state

        ensure_state()
        st.session_state["provider_keys"]["openrouter"] = "typed"
        st.session_state["skills_dir"] = "/custom/skills"
        ensure_state()
        st.session_state["app_title"] = "kept"
        ensure_state()
        st.code(json.dumps({
            "has_all": all(k in st.session_state for k in _STATE_DEFAULTS),
            "provider_keys": st.session_state["provider_keys"],
            "provider_models": st.session_state["provider_models"],
            "skills_dir": st.session_state["skills_dir"],
            "app_title": st.session_state["app_title"],
            "fresh_dict": st.session_state["provider_keys"] is not _STATE_DEFAULTS["provider_keys"],
            "nav": st.session_state["nav"],
            "wiz_stage": st.session_state["wiz_stage"],
            "editor_slug": st.session_state["editor_slug"],
        }))
    """
    at = _run_script(tmp_path, source)
    assert _code_json(at) == {
        "has_all": True,
        "provider_keys": {"openrouter": "typed"},
        "provider_models": {},
        "skills_dir": "/custom/skills",
        "app_title": "kept",
        "fresh_dict": True,
        "nav": "Config",
        "wiz_stage": "spec",
        "editor_slug": None,
    }


def test_settings_overrides_store_and_client_reflect_session_state(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    source = """
        import json
        import streamlit as st
        from ui import ensure_state, get_client, has_key, overrides, settings, store

        ensure_state()
        s = settings()
        c = get_client()
        st.code(json.dumps({
            "overrides": overrides(),
            "provider_id": s.provider_id,
            "provider_label": s.provider_label,
            "api_key": s.api_key,
            "base_url": s.base_url,
            "default_model": s.default_model,
            "settings_has_key": s.has_key,
            "skills_dir": str(s.skills_dir),
            "store_root": str(store().root),
            "has_key": has_key(),
            "client": {
                "api_key": c.api_key,
                "base_url": c.base_url,
                "default_model": c.default_model,
            },
        }))
    """
    at = _run_script(
        tmp_path,
        source,
        provider="minimax",
        provider_keys={"minimax": "mm-key", "openrouter": "or-key"},
        provider_models={"minimax": "MiniMax-M1"},
        provider_base_urls={"minimax": "https://alt.example/v1"},
        app_title="My Studio",
        app_url="https://studio.example",
        skills_dir=str(root),
    )
    result = _code_json(at)
    assert result["overrides"] == {
        "provider": "minimax",
        "api_key": "mm-key",
        "base_url": "https://alt.example/v1",
        "default_model": "MiniMax-M1",
        "app_title": "My Studio",
        "app_url": "https://studio.example",
        "skills_dir": str(root),
    }
    assert result["provider_id"] == "minimax"
    assert result["provider_label"] == "MiniMax"
    assert result["api_key"] == "mm-key"
    assert result["base_url"] == "https://alt.example/v1"
    assert result["default_model"] == "MiniMax-M1"
    assert result["settings_has_key"] is True
    assert result["skills_dir"] == str(root)
    assert result["store_root"] == str(root)
    assert result["has_key"] is True
    assert result["client"] == {
        "api_key": "mm-key",
        "base_url": "https://alt.example/v1",
        "default_model": "MiniMax-M1",
    }


def test_get_client_without_key_raises_llm_error(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    source = """
        import json
        import streamlit as st
        from skill_factory.llm_client import LLMError
        from ui import ensure_state, get_client, has_key, overrides, settings

        ensure_state()
        s = settings()
        try:
            get_client()
            err = None
        except LLMError as exc:
            err = [type(exc).__name__, str(exc)]
        st.code(json.dumps({
            "overrides": overrides(),
            "provider_id": s.provider_id,
            "default_model": s.default_model,
            "settings_has_key": s.has_key,
            "has_key": has_key(),
            "error": err,
        }))
    """
    at = _run_script(tmp_path, source, skills_dir=str(root))
    result = _code_json(at)
    assert result["overrides"] == {
        "provider": "openrouter",
        "api_key": "",
        "base_url": "",
        "default_model": "",
        "app_title": "",
        "app_url": "",
        "skills_dir": str(root),
    }
    assert result["provider_id"] == "openrouter"
    assert result["default_model"] == OPENROUTER_DEFAULT_MODEL
    assert result["settings_has_key"] is False
    assert result["has_key"] is False
    assert result["error"] == ["LLMError", "No API key configured for this provider."]


def test_require_key_and_render_validation(tmp_path):
    source = """
        import json
        import streamlit as st
        from skill_factory.models import ValidationReport
        from ui import ensure_state, render_validation, require_key

        ensure_state()
        allowed = require_key()
        render_validation(ValidationReport())
        render_validation(
            ValidationReport(errors=["E1", "E2"], warnings=["W1"], suggestions=["S1"])
        )
        render_validation(ValidationReport(warnings=["W2"], suggestions=["S2"]))
        st.code(json.dumps({"require": allowed}))
    """
    at = _run_script(tmp_path, source)
    assert _code_json(at) == {"require": False}
    assert [w.value for w in at.warning] == [REQUIRE_KEY_WARNING, "W1", "W2"]
    assert [e.value for e in at.error] == ["E1", "E2"]
    assert [i.value for i in at.info] == ["S1", "S2"]
    assert [s.value for s in at.success] == ["Looks great — no issues found. ✅"]

    at = _run_script(
        tmp_path,
        source,
        name="app_script_keyed.py",
        provider_keys={"openrouter": "test-key"},
    )
    assert _code_json(at) == {"require": True}
    assert [w.value for w in at.warning] == ["W1", "W2"]
    assert [s.value for s in at.success] == ["Looks great — no issues found. ✅"]


def test_goto_seeds_state_and_reruns(tmp_path):
    source = """
        import json
        import streamlit as st
        from ui import ensure_state, goto

        ensure_state()
        if st.button("jump"):
            goto("Library", editor_slug="chosen", custom_flag=True)
        st.code(json.dumps({
            "nav": st.session_state["nav"],
            "editor_slug": st.session_state.get("editor_slug"),
            "custom_flag": st.session_state.get("custom_flag"),
        }))
    """
    at = _run_script(tmp_path, source)
    assert _code_json(at) == {"nav": "Config", "editor_slug": None, "custom_flag": None}
    at.button[0].click().run()
    assert not at.exception, at.exception
    assert _code_json(at) == {"nav": "Library", "editor_slug": "chosen", "custom_flag": True}


def _model_script(*, keyed: bool) -> str:
    call = 'model_selectbox("Model", key="pick")' if keyed else 'model_selectbox("Model")'
    return f"""
        import json
        import streamlit as st
        from ui import ensure_state, model_selectbox

        ensure_state()
        value = {call}
        st.code(json.dumps({{"value": value}}))
    """


def test_model_selectbox_uses_cached_models_and_repairs_key(tmp_path):
    at = _run_script(
        tmp_path,
        _model_script(keyed=True),
        name="cached.py",
        available_models={"openrouter": ["m1", "m2"]},
        provider_models={"openrouter": "m2"},
    )
    assert _code_json(at) == {"value": "m2"}
    assert _selectbox(at, "Model").options == ["m1", "m2"]
    assert _selectbox(at, "Model").value == "m2"

    at = _run_script(
        tmp_path,
        _model_script(keyed=True),
        name="stale.py",
        available_models={"openrouter": ["a", "b"]},
        pick="stale",
    )
    assert _code_json(at) == {"value": OPENROUTER_DEFAULT_MODEL}
    assert _selectbox(at, "Model").options == [OPENROUTER_DEFAULT_MODEL, "a", "b"]
    assert at.session_state["pick"] == OPENROUTER_DEFAULT_MODEL

    at = _run_script(
        tmp_path,
        _model_script(keyed=True),
        name="valid.py",
        available_models={"openrouter": ["a", "b"]},
        provider_models={"openrouter": "a"},
        pick="b",
    )
    assert _code_json(at) == {"value": "b"}
    assert _selectbox(at, "Model").options == ["a", "b"]


def test_model_selectbox_unkeyed_selects_default_index(tmp_path):
    at = _run_script(
        tmp_path,
        _model_script(keyed=False),
        name="unkeyed.py",
        available_models={"openrouter": ["a", "b"]},
        provider_models={"openrouter": "b"},
    )
    assert _code_json(at) == {"value": "b"}
    assert _selectbox(at, "Model").options == ["a", "b"]
    assert _selectbox(at, "Model").value == "b"


def test_model_selectbox_falls_back_to_text_input_without_models(tmp_path):
    at = _run_script(
        tmp_path,
        _model_script(keyed=True),
        name="free_keyed.py",
        provider="custom",
        provider_keys={"custom": "k"},
    )
    assert _code_json(at) == {"value": ""}
    assert len(at.selectbox) == 0
    text_input = _input(at, key="pick")
    assert text_input.label == "Model"
    assert text_input.value == ""

    at = _run_script(
        tmp_path,
        _model_script(keyed=False),
        name="free_unkeyed.py",
        provider="custom",
    )
    assert _code_json(at) == {"value": ""}
    assert len(at.selectbox) == 0
    text_input = _input(at, label="Model")
    assert text_input.value == ""

    at = _run_script(
        tmp_path,
        _model_script(keyed=True),
        name="custom_default.py",
        provider="custom",
        provider_keys={"custom": "k"},
        provider_models={"custom": "custom-model"},
    )
    assert _code_json(at) == {"value": "custom-model"}
    assert _selectbox(at, "Model").options == ["custom-model"]


# ---------------------------------------------------------------------------
# ui/library_page.py
# ---------------------------------------------------------------------------
def test_library_empty_state(tmp_path):
    root = tmp_path / "skills"
    at = _app(root, "Library")
    assert not at.exception
    assert [h.value for h in at.header] == ["📚 Skill Library"]
    assert [i.value for i in at.info] == [
        "No skills yet. Head to **New Skill** to create your first one."
    ]
    assert len(at.button) == 0


def test_library_cards_filters_and_download(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    store = SkillStore(root)
    meta = store.load_meta("alpha-skill", 1)
    store.save_new_version("alpha-skill", _skill_md("alpha-skill"), meta)
    long_description = "Use when auditing operational runbooks " + "x" * 150
    _seed_skill(
        root,
        "beta-skill",
        description=long_description,
        tags=("ops",),
        skill_type="workflow",
        base_skill="alpha-skill",
    )

    at = _app(root, "Library")
    assert not at.exception
    captions = [c.value for c in at.caption]
    assert "2 of 2 skills" in captions
    markdowns = [m.value for m in at.markdown]
    assert "### alpha-skill" in markdowns
    assert "### beta-skill" in markdowns
    assert long_description[:160] + "…" in markdowns
    assert "`domain-expert` · v2 (2 versions)" in captions
    assert "`workflow` · v1 · ⤷ extends `alpha-skill`" in captions
    assert "🏷 ops" in captions
    assert {b.key for b in at.download_button} == {"zip_alpha-skill", "zip_beta-skill"}

    _input(at, label="Search").set_value("beta").run()
    assert not at.exception
    assert "1 of 2 skills" in [c.value for c in at.caption]
    assert "### beta-skill" in [m.value for m in at.markdown]
    assert "### alpha-skill" not in [m.value for m in at.markdown]

    _input(at, label="Search").set_value("nomatch").run()
    assert not at.exception
    assert "0 of 2 skills" in [c.value for c in at.caption]
    assert len(at.button) == 0
    assert len(at.download_button) == 0

    _input(at, label="Search").set_value("").run()
    _multiselect(at, "Type").set_value(["workflow"]).run()
    assert not at.exception
    assert "1 of 2 skills" in [c.value for c in at.caption]
    assert "### beta-skill" in [m.value for m in at.markdown]

    _multiselect(at, "Type").set_value([]).run()
    _multiselect(at, "Tags").set_value(["api"]).run()
    assert not at.exception
    assert "1 of 2 skills" in [c.value for c in at.caption]
    assert "### alpha-skill" in [m.value for m in at.markdown]


def test_library_edit_button_opens_editor(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "Library")
    at.button(key="edit_alpha-skill").click().run()
    assert not at.exception
    assert at.session_state["nav"] == PAGE_EDITOR
    assert [h.value for h in at.header] == ["📝 Editor"]
    assert at.session_state["editor_slug"] == "alpha-skill"
    assert at.session_state["editor_version"] == 1
    assert at.session_state["editor_loaded_key"] == "alpha-skill:1"


def test_library_test_button_opens_playground(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "Library")
    at.button(key="test_alpha-skill").click().run()
    assert not at.exception
    assert at.session_state["nav"] == PAGE_PLAYGROUND
    assert [h.value for h in at.header] == ["🧪 Testing Playground"]
    assert at.session_state["pg_slug"] == "alpha-skill"
    assert at.session_state["pg_version"] == 1


# ---------------------------------------------------------------------------
# ui/playground_page.py
# ---------------------------------------------------------------------------
def test_playground_empty_store_and_missing_key(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    at = _app(root, "Playground")
    assert not at.exception
    assert [h.value for h in at.header] == ["🧪 Testing Playground"]
    assert [i.value for i in at.info] == ["No skills to test yet. Create one in **New Skill**."]
    assert len(at.selectbox) == 0

    _seed_skill(root)
    at = _app(root, "Playground", key=None)
    assert not at.exception
    assert [w.value for w in at.warning] == [REQUIRE_KEY_WARNING]
    assert len(at.selectbox) == 0


def test_playground_preselects_skill_and_shows_system_prompt(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "Playground")
    assert not at.exception
    assert at.session_state["pg_slug"] == "alpha-skill"
    assert at.session_state["pg_version"] == 1
    assert _selectbox(at, "Skill").options == ["alpha-skill"]
    assert _selectbox(at, "Skill").value == "alpha-skill"
    assert _selectbox(at, "Version").value == 1
    assert len(at.code) == 1
    expected_body = split_frontmatter(_skill_md("alpha-skill"))[1]
    assert at.code[0].value == expected_body
    assert "name: alpha-skill" not in at.code[0].value
    assert _button(at, "▶️ Run").disabled is True

    at = _app(root, "Playground", pg_slug="unknown-skill", pg_version=99)
    assert not at.exception
    assert at.session_state["pg_slug"] == "alpha-skill"
    assert at.session_state["pg_version"] == 1


def test_playground_run_streams_and_records_ratings(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    _seed_skill(root)
    fake = _FakeStreamClient()
    monkeypatch.setattr(playground_page, "get_client", lambda: fake)
    at = _app(root, "Playground")
    _textarea(at, label="Test prompt (the user turn)").set_value("Review this API").run()
    assert not at.exception
    assert _button(at, "▶️ Run").disabled is False
    _button(at, "▶️ Run").click().run()
    assert not at.exception
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["stream"] is True
    assert call["model"] == OPENROUTER_DEFAULT_MODEL
    assert call["messages"] == [
        {
            "role": "system",
            "content": split_frontmatter(_skill_md("alpha-skill"))[1],
        },
        {"role": "user", "content": "Review this API"},
    ]
    assert at.session_state["pg_last"] == {
        "prompt": "Review this API",
        "output": "Hello world",
        "model": OPENROUTER_DEFAULT_MODEL,
    }
    assert any("Hello world" in m.value for m in at.markdown)

    _button(at, "👍 Save as good").click().run()
    assert not at.exception
    meta = SkillStore(root).load_meta("alpha-skill", 1)
    assert len(meta.test_results) == 1
    recorded = meta.test_results[0]
    assert recorded.test_name == "ad-hoc test"
    assert recorded.user_prompt == "Review this API"
    assert recorded.output == "Hello world"
    assert recorded.model == OPENROUTER_DEFAULT_MODEL
    assert recorded.rating == "up"
    assert recorded.notes == ""
    assert "Recorded (1 total for v1)." in [s.value for s in at.success]

    _button(at, "👎 Save as poor").click().run()
    assert not at.exception
    assert SkillStore(root).load_meta("alpha-skill", 1).test_results[-1].rating == "down"

    _button(at, "💾 Save (no rating)").click().run()
    assert not at.exception
    meta = SkillStore(root).load_meta("alpha-skill", 1)
    assert [t.rating for t in meta.test_results] == ["up", "down", ""]
    assert "Recorded (3 total for v1)." in [s.value for s in at.success]


def test_playground_shows_llm_error(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    _seed_skill(root)
    fake = _FakeStreamClient(error=LLMError("model rejected the request"))
    monkeypatch.setattr(playground_page, "get_client", lambda: fake)
    at = _app(root, "Playground")
    _textarea(at, label="Test prompt (the user turn)").set_value("hello").run()
    _button(at, "▶️ Run").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["model rejected the request"]
    assert "pg_last" not in at.session_state
    assert not any(b.label.startswith("👍") for b in at.button)


# ---------------------------------------------------------------------------
# ui/batch_page.py
# ---------------------------------------------------------------------------
def test_batch_empty_store_and_no_key_guards(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    at = _app(root, "Batch")
    assert not at.exception
    assert [h.value for h in at.header] == ["🏭 Batch Generator"]
    assert [i.value for i in at.info] == [
        "Create a base skill first in **New Skill**, then batch-generate overlays from it."
    ]

    _seed_skill(root)
    at = _app(root, "Batch", key=None)
    assert not at.exception
    assert [w.value for w in at.warning] == [REQUIRE_KEY_WARNING]
    assert [s.label for s in at.selectbox] == [
        "Base skill",
        "Version",
        "Load entities from preset (optional)",
        "Tone",
    ]
    assert [b.label for b in at.button] == ["Load preset"]

    at = _app(root, "Batch")
    assert not at.exception
    assert [s.label for s in at.selectbox] == [
        "Base skill",
        "Version",
        "Load entities from preset (optional)",
        "Tone",
        "Model",
    ]
    assert _button(at, "Load preset").disabled is True
    assert _textarea(at, label="Entities (one per line)").key == "batch_entities"
    assert _button(at, "⚙️ Generate 0 overlay(s)").disabled is True
    assert _input(at, label="Name pattern").value == "{slug}-specialist"
    assert _selectbox(at, "Tone").value == "balanced"
    assert at.slider[0].value == 1000


def test_batch_load_preset_populates_entities(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "Batch")
    preset_select = _selectbox(at, "Load entities from preset (optional)")
    assert preset_select.options == ["— none —", "qse-banks"]
    preset_select.set_value("qse-banks").run()
    assert not at.exception
    load_button = _button(at, "Load preset")
    assert load_button.disabled is False
    load_button.click().run()
    assert not at.exception
    expected = "\n".join(entity_labels(load_preset(PRESETS_DIR, "qse-banks")))
    assert at.session_state["batch_entities"] == expected
    assert _textarea(at, label="Entities (one per line)").value == expected
    count = len(expected.splitlines())
    assert _button(at, f"⚙️ Generate {count} overlay(s)").disabled is False


def test_batch_generates_overlays_and_records_failures(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    _seed_skill(root)
    calls: list[dict] = []

    def fake_overlay(client, base_md, entity, spec, model=None):
        calls.append({"base_md": base_md, "entity": entity, "spec": spec, "model": model})
        if entity == "Bad Co":
            raise LLMError("overlay exploded")
        content = f"""---
name: {spec.name}
description: Use when handling {entity} payments and compliance requirements.
---

# {entity}

Always follow {entity} rules.

## Examples

Example: a {entity} workflow.
"""
        return GenerationResult(content=content, model="fake-model")

    monkeypatch.setattr(batch_page.pipeline, "generate_overlay", fake_overlay)
    monkeypatch.setattr(batch_page, "get_client", lambda: object())
    at = _app(root, "Batch")
    _textarea(at, label="Entities (one per line)").set_value("Good Co\nBad Co").run()
    assert not at.exception
    generate_button = _button(at, "⚙️ Generate 2 overlay(s)")
    assert generate_button.disabled is False
    generate_button.click().run()
    assert not at.exception

    assert [c["entity"] for c in calls] == ["Good Co", "Bad Co"]
    assert calls[0]["base_md"] == _skill_md("alpha-skill")
    assert calls[0]["model"] == OPENROUTER_DEFAULT_MODEL
    spec = calls[0]["spec"]
    assert spec.name == "good-co-specialist"
    assert spec.description.startswith("Use when the work specifically concerns Good Co.")
    assert spec.base_skill == "alpha-skill"
    assert at.session_state["batch_results"] == [
        {
            "entity": "Good Co",
            "slug": "good-co-specialist",
            "version": 1,
            "status": "ok",
            "issues": "0 error(s), 0 warning(s), 0 suggestion(s)",
        },
        {
            "entity": "Bad Co",
            "slug": "bad-co-specialist",
            "version": None,
            "status": "failed",
            "issues": "overlay exploded",
        },
    ]
    assert [s.value for s in at.subheader] == ["Results: 1/2 generated"]
    assert len(at.dataframe) == 1

    store = SkillStore(root)
    assert store.versions("good-co-specialist") == [1]
    meta = store.load_meta("good-co-specialist", 1)
    assert meta.base_skill == "alpha-skill"
    assert meta.entities == ["Good Co"]
    assert meta.skill_type == "specialist"
    assert meta.version_notes == "Batch overlay from alpha-skill"
    assert meta.model == "fake-model"
    assert meta.tags == []
    assert "bad-co-specialist" not in store.list_skills()


@pytest.mark.parametrize(
    ("entity", "pattern", "expected"),
    [
        ("Qatar National Bank (QNBK)", "{slug}-specialist", "qatar-national-bank-qnbk-specialist"),
        ("Acme Bank", "{missing}", "acme-bank"),
        ("My Bank", "   ", "my-bank"),
        ("Acme Bank", "con", "acme-bank"),
        ("con", "{slug}-specialist", "con-specialist"),
    ],
)
def test_final_slug_patterns_and_reserved_names(entity, pattern, expected):
    assert batch_page._final_slug(entity, pattern) == expected


# ---------------------------------------------------------------------------
# ui/editor_page.py
# ---------------------------------------------------------------------------
def test_editor_empty_store_info(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    at = _app(root, "Editor")
    assert not at.exception
    assert [h.value for h in at.header] == ["📝 Editor"]
    assert [i.value for i in at.info] == ["No skills to edit yet. Create one in **New Skill**."]
    assert len(at.button) == 0


def test_editor_loads_latest_version_and_metadata(tmp_path):
    root = tmp_path / "skills"
    store = SkillStore(root)
    first_md = _skill_md("alpha-skill")
    store.save_new_version(
        "alpha-skill",
        first_md,
        SkillMeta(name="alpha-skill", description="First version.", version_notes="first notes"),
    )
    second_md = _skill_md(
        "alpha-skill",
        description="Use when reviewing REST APIs for idempotency and version two.",
    )
    second_meta = SkillMeta(
        name="alpha-skill",
        description="Version two skill.",
        skill_type="workflow",
        domain_focus="API design",
        tags=["api", "rest"],
        entities=["Payments"],
        base_skill="base-skill",
        version_notes="second notes",
        model="gen-model",
        test_results=[_test_result()],
    )
    store.save_new_version("alpha-skill", second_md, second_meta)

    at = _app(root, "Editor")
    assert not at.exception
    assert [h.value for h in at.header] == ["📝 Editor"]
    textarea = _textarea(at, label="SKILL.md")
    assert textarea.key == "editor_content"
    assert textarea.value == second_md
    assert at.session_state["editor_slug"] == "alpha-skill"
    assert at.session_state["editor_version"] == 2
    assert at.session_state["editor_loaded_key"] == "alpha-skill:2"
    assert _selectbox(at, "Skill").options == ["alpha-skill"]
    assert _selectbox(at, "Version").value == 2
    assert [t.label for t in at.tabs] == ["Preview", "Validation", "Metadata"]
    captions = [c.value for c in at.caption]
    assert token_badge(second_md) in captions
    assert "0 error(s), 0 warning(s), 0 suggestion(s)" in captions
    assert [s.value for s in at.success] == ["Looks great — no issues found. ✅"]
    assert [b.key for b in at.download_button] == ["editor_zip"]
    metadata = json.loads(at.json[0].value)
    created = metadata.pop("created")
    assert len(created) == 16
    assert created[4] == "-" and created[13] == ":"
    assert metadata == {
        "name": "alpha-skill",
        "type": "workflow",
        "domain": "API design",
        "tags": ["api", "rest"],
        "entities": ["Payments"],
        "base_skill": "base-skill",
        "version": 2,
        "version_notes": "second notes",
        "model": "gen-model",
        "test_runs": 1,
    }

    at = _app(root, "Editor", editor_slug="ghost", editor_version=99)
    assert not at.exception
    assert at.session_state["editor_slug"] == "alpha-skill"
    assert at.session_state["editor_version"] == 2
    assert at.session_state["editor_loaded_key"] == "alpha-skill:2"


def test_editor_refine_panel_requires_key(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "Editor", key=None)
    assert not at.exception
    assert [w.value for w in at.warning] == [REQUIRE_KEY_WARNING]
    assert not any(t.label == "Instruction" for t in at.text_input)
    assert not any(b.label == "🪄 Refine" for b in at.button)
    assert [b.label for b in at.button] == ["Save as NEW version", "Overwrite v1"]


REFINED_MD = """---
name: alpha-skill
description: Use when refining REST API review content for idempotency.
---

# Refined Alpha

Always verify idempotency keys.

## Examples

Example: retry with the same key returns the original response.
"""


def test_editor_refine_applies_generated_content(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    _seed_skill(root)
    fake = _FakeCompleteClient(content=REFINED_MD)
    monkeypatch.setattr(editor_page, "get_client", lambda: fake)
    at = _app(root, "Editor")
    _input(at, label="Instruction").set_value("Tighten the examples").run()
    assert _button(at, "🪄 Refine").disabled is False
    _input(at, label="Target section (optional)").set_value("Examples").run()
    _button(at, "🪄 Refine").click().run()
    assert not at.exception
    assert len(fake.calls) == 1
    assert fake.calls[0]["model"] == OPENROUTER_DEFAULT_MODEL
    assert "Tighten the examples" in fake.calls[0]["user"]
    assert "Examples" in fake.calls[0]["user"]
    assert at.session_state["editor_content"] == REFINED_MD
    assert "_pending_editor_content" not in at.session_state
    assert at.session_state["editor_loaded_key"] == "alpha-skill:1"
    assert _textarea(at, label="SKILL.md").value == REFINED_MD
    assert "0 error(s), 0 warning(s), 0 suggestion(s)" in [c.value for c in at.caption]


def test_editor_refine_shows_llm_error(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    _seed_skill(root)
    fake = _FakeCompleteClient(error=LLMError("refine failed"))
    monkeypatch.setattr(editor_page, "get_client", lambda: fake)
    at = _app(root, "Editor")
    _input(at, label="Instruction").set_value("Do something").run()
    _button(at, "🪄 Refine").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["refine failed"]
    assert at.session_state["editor_content"] == _skill_md("alpha-skill")


def test_editor_save_new_version_and_overwrite(tmp_path):
    root = tmp_path / "skills"
    store = SkillStore(root)
    original_md = _skill_md("alpha-skill")
    original_meta = SkillMeta(
        name="alpha-skill",
        description="Use when reviewing REST APIs.",
        skill_type="workflow",
        domain_focus="API design",
        tags=["api"],
        entities=["Payments"],
        base_skill="base-skill",
        version_notes="original notes",
        model="seed-model",
        test_results=[_test_result("orig")],
    )
    store.save_new_version("alpha-skill", original_md, original_meta)

    at = _app(root, "Editor")
    new_md = _skill_md(
        "alpha-skill",
        description="Use when saving a brand new version of the skill.",
    )
    _textarea(at, label="SKILL.md").set_value(new_md)
    _input(at, label="Version notes").set_value("notes for v2")
    _button(at, "Save as NEW version").click().run()
    assert not at.exception
    assert store.versions("alpha-skill") == [1, 2]
    assert at.session_state["editor_version"] == 2
    assert at.session_state["editor_loaded_key"] == "alpha-skill:2"
    assert _textarea(at, label="SKILL.md").value == new_md
    v2_meta = store.load_meta("alpha-skill", 2)
    assert v2_meta.version == 2
    assert v2_meta.description == "Use when saving a brand new version of the skill."
    assert v2_meta.version_notes == "notes for v2"
    assert v2_meta.skill_type == "workflow"
    assert v2_meta.domain_focus == "API design"
    assert v2_meta.tags == ["api"]
    assert v2_meta.entities == ["Payments"]
    assert v2_meta.base_skill == "base-skill"
    assert v2_meta.model == "seed-model"
    assert v2_meta.test_results == []
    v1_meta = store.load_meta("alpha-skill", 1)
    assert [t.test_name for t in v1_meta.test_results] == ["orig"]
    assert store.load_content("alpha-skill", 1) == original_md

    v2_meta.test_results.append(_test_result("v2-run"))
    store.update_meta("alpha-skill", 2, v2_meta)
    overwritten_md = _skill_md(
        "alpha-skill",
        description="Use when overwriting the existing version in place.",
    )
    _textarea(at, label="SKILL.md").set_value(overwritten_md)
    _input(at, label="Version notes").set_value("")
    _button(at, "Overwrite v2").click().run()
    assert not at.exception
    assert store.versions("alpha-skill") == [1, 2]
    assert store.load_content("alpha-skill", 2) == overwritten_md
    v2_meta = store.load_meta("alpha-skill", 2)
    assert v2_meta.description == "Use when overwriting the existing version in place."
    assert v2_meta.version_notes == "notes for v2"
    assert [t.test_name for t in v2_meta.test_results] == ["v2-run"]
    assert "Overwrote v2." in [s.value for s in at.success]


def test_meta_for_save_updates_description_and_test_history(tmp_path):
    root = tmp_path / "skills"
    store = SkillStore(root)
    base_meta = SkillMeta(
        name="alpha-skill",
        description="Base description trigger.",
        version_notes="base notes",
        test_results=[_test_result("kept")],
    )
    store.save_new_version("alpha-skill", _skill_md("alpha-skill"), base_meta)
    no_description = "---\nname: alpha-skill\n---\n\n# Body\n"
    carried = editor_page._meta_for_save(
        store, "alpha-skill", 1, no_description, "", new_version=False
    )
    assert carried.description == "Base description trigger."
    assert carried.version_notes == "base notes"
    assert [t.test_name for t in carried.test_results] == ["kept"]
    assert carried.version == 1

    updated = editor_page._meta_for_save(
        store,
        "alpha-skill",
        1,
        _skill_md("alpha-skill", description="Use when a new description is supplied."),
        "fresh notes",
        new_version=True,
    )
    assert updated.description == "Use when a new description is supplied."
    assert updated.version_notes == "fresh notes"
    assert updated.test_results == []


# ---------------------------------------------------------------------------
# ui/new_skill_page.py
# ---------------------------------------------------------------------------
DRAFT_MD = """---
name: draft-skill
description: Use when testing the draft preview and save flow.
---

# Draft Skill

Always validate the draft before saving it.

## Examples

Example: a short draft example.
"""


def test_parse_list_helper():
    assert new_skill_page._parse_list("a, b\nc\n\n, d , e, ") == ["a", "b", "c", "d", "e"]
    assert new_skill_page._parse_list("") == []
    assert new_skill_page._parse_list("single") == ["single"]


def test_new_skill_spec_validation_errors(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    root.mkdir()
    at = _app(root, "New Skill")
    assert not at.exception
    assert [h.value for h in at.header] == ["✨ New Skill"]
    _button(at, "Continue to outline →").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["Please provide a skill name."]
    assert at.session_state["wiz_stage"] == "spec"

    _input(at, label="Skill name").set_value("con")
    _button(at, "Continue to outline →").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["'con' is a reserved name; pick a different skill name."]
    assert at.session_state["wiz_stage"] == "spec"

    _input(at, label="Skill name").set_value("!!!")
    _button(at, "Continue to outline →").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["'!!!' is a reserved name; pick a different skill name."]

    monkeypatch.setenv("SF_MAX_NAME_LEN", "3")
    _input(at, label="Skill name").set_value("long-name")
    _button(at, "Continue to outline →").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["Skill slug 'long-name' is 9 chars; limit is 3."]
    monkeypatch.delenv("SF_MAX_NAME_LEN")

    monkeypatch.setenv("SF_MAX_REF_TEXT_BYTES", "10")
    _input(at, label="Skill name").set_value("ref-skill")
    _textarea(at, label="Paste reference text").set_value("x" * 50)
    _button(at, "Continue to outline →").click().run()
    assert not at.exception
    errors = [e.value for e in at.error]
    assert len(errors) == 1
    assert "Reference text is 50 bytes; limit is 10." in errors[0]
    assert at.session_state["wiz_stage"] == "spec"
    assert at.session_state["wiz_spec"] is None


def test_new_skill_spec_submit_builds_spec_and_moves_to_outline(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "New Skill")
    _input(at, label="Skill name").set_value("My New Skill")
    _selectbox(at, "Type").set_value("specialist")
    _selectbox(at, "Tone").set_value("concise")
    at.slider[0].set_value(2000)
    _selectbox(at, "Extend base skill (optional)").set_value("alpha-skill")
    _input(at, label="Domain / focus").set_value("REST API design in Python")
    _input(at, label="Tags (comma-separated)").set_value("one, two")
    _textarea(at, label="Trigger description (frontmatter `description`)").set_value(
        "Use when testing new skill flows in the wizard."
    )
    _textarea(
        at,
        label="Specific subjects/entities (optional, one per line or comma-separated)",
    ).set_value("A, B\nC")
    _textarea(at, label="Key requirements / must-haves (one per line)").set_value(
        "Req one\nReq two"
    )
    _textarea(at, label="Paste reference text").set_value("Some reference facts")
    _button(at, "Continue to outline →").click().run()
    assert not at.exception
    assert at.session_state["wiz_stage"] == "outline"
    spec = at.session_state["wiz_spec"]
    assert spec.name == "my-new-skill"
    assert spec.description == "Use when testing new skill flows in the wizard."
    assert spec.skill_type == "specialist"
    assert spec.domain_focus == "REST API design in Python"
    assert spec.tags == ["one", "two"]
    assert spec.entities == ["A", "B", "C"]
    assert spec.requirements == ["Req one", "Req two"]
    assert spec.base_skill == "alpha-skill"
    assert spec.token_budget == 2000
    assert spec.tone == "concise"
    assert spec.reference_text == "Some reference facts"
    assert at.session_state["wiz_outline"] == ""
    assert at.session_state["wiz_draft"] == ""
    captions = [c.value for c in at.caption]
    assert "1 · Specify → **2 · Outline** → 3 · Draft" in captions
    assert (
        "`my-new-skill` · type: specialist · tone: concise · extends: `alpha-skill` · "
        "~5 tokens · 1 lines of references"
    ) in captions


def test_new_skill_outline_stage_generate_and_navigation(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    _seed_skill(root)
    spec = SkillSpec(
        name="outline-skill",
        description="Use when planning an outline for a new skill.",
        tone="concise",
        base_skill="alpha-skill",
        reference_text="Reference body",
    )
    outline = "## Outline\n\n- Step one\n- Step two\n"
    fake = _FakeCompleteClient(content=outline)
    monkeypatch.setattr(new_skill_page, "_client", lambda: fake)
    at = _app(root, "New Skill", wiz_stage="outline", wiz_spec=spec)
    assert not at.exception
    assert at.session_state["wiz_stage"] == "outline"
    captions = [c.value for c in at.caption]
    assert "1 · Specify → **2 · Outline** → 3 · Draft" in captions
    assert (
        "`outline-skill` · type: domain-expert · tone: concise · extends: `alpha-skill` · "
        "~3 tokens · 1 lines of references"
    ) in captions
    assert [b.label for b in at.button] == [
        "✨ Generate / regenerate outline",
        "← Back",
        "Generate draft →",
    ]
    _button(at, "✨ Generate / regenerate outline").click().run()
    assert not at.exception
    assert len(fake.calls) == 1
    assert fake.calls[0]["model"] == OPENROUTER_DEFAULT_MODEL
    assert at.session_state["wiz_outline"] == outline
    assert _textarea(at, key="wiz_outline").value == outline

    _button(at, "← Back").click().run()
    assert not at.exception
    assert at.session_state["wiz_stage"] == "spec"
    assert _button(at, "Continue to outline →").label == "Continue to outline →"

    at = _app(root, "New Skill", wiz_stage="outline", wiz_spec=spec)
    _button(at, "Generate draft →").click().run()
    assert not at.exception
    assert at.session_state["wiz_stage"] == "draft"
    assert at.session_state["wiz_draft"] == ""
    assert [i.value for i in at.info] == ["Generate a draft to preview, validate and save it."]
    assert [b.label for b in at.button] == [
        "✨ Generate / regenerate draft",
        "← Back to outline",
    ]


def test_new_skill_outline_without_key_hides_generation_controls(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    spec = SkillSpec(name="outline-skill", description="Use when planning an outline.")
    at = _app(root, "New Skill", key=None, wiz_stage="outline", wiz_spec=spec)
    assert not at.exception
    assert [w.value for w in at.warning] == [REQUIRE_KEY_WARNING]
    assert len(at.selectbox) == 0
    assert [b.label for b in at.button] == ["← Back", "Generate draft →"]
    assert _textarea(at, key="wiz_outline").value == ""
    assert "`outline-skill` · type: domain-expert · tone: balanced" in [c.value for c in at.caption]


def test_new_skill_outline_llm_error_is_shown(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    root.mkdir()
    spec = SkillSpec(name="outline-skill", description="Use when planning an outline.")
    fake = _FakeCompleteClient(error=LLMError("outline failed"))
    monkeypatch.setattr(new_skill_page, "_client", lambda: fake)
    at = _app(root, "New Skill", wiz_stage="outline", wiz_spec=spec)
    _button(at, "✨ Generate / regenerate outline").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["outline failed"]
    assert at.session_state["wiz_outline"] == ""


@pytest.mark.parametrize("stage", ["outline", "draft"])
def test_new_skill_missing_spec_redirects_to_spec_stage(tmp_path, stage):
    root = tmp_path / "skills"
    root.mkdir()
    at = _app(root, "New Skill", wiz_stage=stage, wiz_spec=None)
    assert not at.exception
    assert at.session_state["wiz_stage"] == "spec"
    assert _button(at, "Continue to outline →").label == "Continue to outline →"


def test_new_skill_draft_preview_save_and_open_editor(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    spec = SkillSpec(name="draft-skill", description="Use when drafting new skill content.")
    at = _app(
        root,
        "New Skill",
        wiz_stage="draft",
        wiz_spec=spec,
        wiz_outline="outline",
        wiz_draft=DRAFT_MD,
        wiz_draft_model="seeded-model",
    )
    assert not at.exception
    assert at.session_state["wiz_draft_model"] == OPENROUTER_DEFAULT_MODEL
    assert [t.label for t in at.tabs] == ["Preview", "Validation"]
    captions = [c.value for c in at.caption]
    assert token_badge(DRAFT_MD) in captions
    assert "0 error(s), 0 warning(s), 0 suggestion(s)" in captions
    assert "`draft-skill` · type: domain-expert · tone: balanced" in captions
    assert _textarea(at, label="Draft SKILL.md").key == "wiz_draft"
    assert _textarea(at, label="Draft SKILL.md").value == DRAFT_MD
    assert any(
        "# Draft Skill" in m.value and "Always validate the draft" in m.value for m in at.markdown
    )
    assert [b.label for b in at.button] == [
        "✨ Generate / regenerate draft",
        "← Back to outline",
        "💾 Save version",
        "📝 Open in Editor",
    ]

    _input(at, label="Version notes").set_value("first draft")
    _button(at, "💾 Save version").click().run()
    assert not at.exception
    assert "Saved `draft-skill` v1." in [s.value for s in at.success]
    assert at.session_state["editor_slug"] == "draft-skill"
    assert at.session_state["editor_version"] == 1
    store = SkillStore(root)
    assert store.versions("draft-skill") == [1]
    meta = store.load_meta("draft-skill", 1)
    assert meta.description == "Use when drafting new skill content."
    assert meta.model == OPENROUTER_DEFAULT_MODEL
    assert meta.version_notes == "first draft"
    assert store.load_content("draft-skill", 1) == DRAFT_MD

    _button(at, "📝 Open in Editor").click().run()
    assert not at.exception
    assert at.session_state["nav"] == PAGE_EDITOR
    assert [h.value for h in at.header] == ["📝 Editor"]
    assert store.versions("draft-skill") == [1, 2]
    assert at.session_state["editor_slug"] == "draft-skill"
    assert at.session_state["editor_version"] == 2


def test_new_skill_draft_without_key_still_previews(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    spec = SkillSpec(name="draft-skill", description="Use when drafting.")
    at = _app(
        root,
        "New Skill",
        key=None,
        wiz_stage="draft",
        wiz_spec=spec,
        wiz_draft=DRAFT_MD,
        wiz_draft_model="seed",
    )
    assert not at.exception
    assert [w.value for w in at.warning] == [REQUIRE_KEY_WARNING]
    assert len(at.selectbox) == 0
    assert [b.label for b in at.button] == [
        "← Back to outline",
        "💾 Save version",
        "📝 Open in Editor",
    ]
    assert _textarea(at, key="wiz_draft").value == DRAFT_MD


def test_new_skill_draft_generate_error_and_back_to_outline(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    root.mkdir()
    spec = SkillSpec(name="draft-skill", description="Use when drafting.")
    fake = _FakeCompleteClient(error=LLMError("draft failed"))
    monkeypatch.setattr(new_skill_page, "_client", lambda: fake)
    at = _app(root, "New Skill", wiz_stage="draft", wiz_spec=spec, wiz_draft="")
    assert [i.value for i in at.info] == ["Generate a draft to preview, validate and save it."]
    _button(at, "✨ Generate / regenerate draft").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["draft failed"]
    assert at.session_state["wiz_draft"] == ""
    assert [i.value for i in at.info] == ["Generate a draft to preview, validate and save it."]

    _button(at, "← Back to outline").click().run()
    assert not at.exception
    assert at.session_state["wiz_stage"] == "outline"
    assert _button(at, "Generate draft →").label == "Generate draft →"


# ---------------------------------------------------------------------------
# ui/config_page.py
# ---------------------------------------------------------------------------
def test_config_page_status_and_advanced_settings(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "Config")
    assert not at.exception
    assert [h.value for h in at.header] == ["⚙️ Configuration"]
    provider_radio = _radio(at, "Provider")
    assert provider_radio.value == "openrouter"
    assert provider_radio.options == [PROVIDERS[i].label for i in PROVIDERS]
    assert _input(at, key="cfg_key_openrouter").label == "OpenRouter API key"
    assert _input(at, key="cfg_key_openrouter").value == "test-key"
    assert _input(at, key="cfg_key_openrouter").proto.placeholder == "sk-..."
    assert _input(at, key="cfg_model_openrouter").value == ""
    assert _input(at, key="cfg_model_openrouter").proto.placeholder == OPENROUTER_DEFAULT_MODEL
    assert _input(at, key="cfg_base_openrouter").value == ""
    assert _input(at, key="app_title").value == ""
    assert _input(at, key="app_url").value == ""
    assert _input(at, key="skills_dir").value == str(root)
    prov = PROVIDERS["openrouter"]
    captions = [c.value for c in at.caption]
    assert f"{prov.note}  ·  [Get an API key]({prov.keys_url})" in captions
    assert (
        f"Model: `{OPENROUTER_DEFAULT_MODEL}` · Base URL: `{prov.base_url}` · "
        f"0 models cached · Skills dir: `{root}`"
    ) in captions
    assert not any("No live model listing" in c for c in captions)
    assert any(
        "Keys are kept in this session only and never written to disk." in m.value
        for m in at.markdown
    )
    assert [(m.label, m.value) for m in at.metric] == [
        ("Provider", "OpenRouter"),
        ("API key", "set ✅"),
        ("Skills", "1"),
        ("PDF extraction", "on" if PDF_AVAILABLE else "off"),
    ]
    assert _button(at, "🔄 Fetch models").disabled is False

    new_root = tmp_path / "other-skills"
    new_root.mkdir()
    _input(at, key="cfg_model_openrouter").set_value("openai/gpt-4o")
    _input(at, key="cfg_base_openrouter").set_value("https://alt.example/v1")
    _input(at, key="app_title").set_value("My Studio")
    _input(at, key="app_url").set_value("https://studio.example")
    _input(at, key="skills_dir").set_value(str(new_root))
    at.run()
    assert not at.exception
    assert at.session_state["provider_models"] == {"openrouter": "openai/gpt-4o"}
    assert at.session_state["provider_base_urls"] == {"openrouter": "https://alt.example/v1"}
    assert at.session_state["app_title"] == "My Studio"
    assert at.session_state["app_url"] == "https://studio.example"
    assert at.session_state["skills_dir"] == str(new_root)
    assert (
        "Model: `openai/gpt-4o` · Base URL: `https://alt.example/v1` · "
        f"0 models cached · Skills dir: `{new_root}`"
    ) in [c.value for c in at.caption]
    assert [(m.label, m.value) for m in at.metric if m.label == "Skills"] == [("Skills", "0")]


def test_config_missing_key_disables_fetch_and_env_key_enables_it(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    root.mkdir()
    at = _app(root, "Config", key=None)
    assert not at.exception
    assert [(m.label, m.value) for m in at.metric] == [
        ("Provider", "OpenRouter"),
        ("API key", "missing ❌"),
        ("Skills", "0"),
        ("PDF extraction", "on" if PDF_AVAILABLE else "off"),
    ]
    assert _button(at, "🔄 Fetch models").disabled is True
    key_input = _input(at, key="cfg_key_openrouter")
    assert key_input.value == ""
    assert key_input.proto.placeholder == "sk-..."
    assert "🔴 **OpenRouter**" in [c.value for c in at.caption]

    monkeypatch.setenv("OPENROUTER_API_KEY", "env-key")
    at = _app(root, "Config", key=None)
    assert not at.exception
    assert [(m.label, m.value) for m in at.metric if m.label == "API key"] == [
        ("API key", "set ✅")
    ]
    assert _button(at, "🔄 Fetch models").disabled is False
    key_input = _input(at, key="cfg_key_openrouter")
    assert key_input.value == ""
    assert key_input.proto.placeholder == "(loaded from environment)"
    assert "🟢 **OpenRouter**" in [c.value for c in at.caption]


def test_config_fetch_models_caches_and_reports_errors(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    root.mkdir()

    class _FakeModelsClient:
        def __init__(self, models=None, error=None):
            self.models = models or []
            self.error = error

        def list_models(self):
            if self.error is not None:
                raise self.error
            return list(self.models)

    calls: list[dict] = []

    def fake_client_from_settings(overrides):
        calls.append(overrides)
        return _FakeModelsClient(models=["z-model", "a-model"])

    monkeypatch.setattr(config_page, "client_from_settings", fake_client_from_settings)
    at = _app(root, "Config")
    _button(at, "🔄 Fetch models").click().run()
    assert not at.exception
    assert [s.value for s in at.success] == ["Loaded 2 models."]
    assert at.session_state["available_models"] == {"openrouter": ["z-model", "a-model"]}
    assert calls == [
        {
            "provider": "openrouter",
            "api_key": "test-key",
            "base_url": "",
            "default_model": "",
            "app_title": "",
            "app_url": "",
            "skills_dir": str(root),
        }
    ]
    assert any("2 models cached" in c.value for c in at.caption)

    monkeypatch.setattr(
        config_page,
        "client_from_settings",
        lambda overrides: _FakeModelsClient(error=LLMError("fetch failed")),
    )
    _button(at, "🔄 Fetch models").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["fetch failed"]
    assert at.session_state["available_models"] == {"openrouter": ["z-model", "a-model"]}


def test_config_provider_switch_persists_values_per_provider(tmp_path):
    root = tmp_path / "skills"
    _seed_skill(root)
    at = _app(root, "Config")
    provider_radio = _radio(at, "Provider")
    provider_radio.set_value("minimax").run()
    assert not at.exception
    assert at.session_state["provider"] == "minimax"
    assert _input(at, key="cfg_key_minimax").value == ""
    assert _input(at, key="cfg_model_minimax").value == ""
    captions = [c.value for c in at.caption]
    assert any("MiniMax's OpenAI-compatible endpoint" in c for c in captions)
    assert (
        "No live model listing for this provider — a curated list is used. "
        "Type any model id in the field above."
    ) in captions
    assert _button(at, "🔄 Fetch models").disabled is True
    assert [(m.label, m.value) for m in at.metric if m.label == "Provider"] == [
        ("Provider", "MiniMax")
    ]

    _input(at, key="cfg_key_minimax").set_value("mm-key")
    _input(at, key="cfg_model_minimax").set_value("MiniMax-M1")
    _input(at, key="cfg_base_minimax").set_value("https://api.minimax.chat/v1")
    at.run()
    assert not at.exception
    assert at.session_state["provider_keys"] == {
        "openrouter": "test-key",
        "minimax": "mm-key",
    }
    assert at.session_state["provider_models"] == {
        "openrouter": "",
        "minimax": "MiniMax-M1",
    }
    assert at.session_state["provider_base_urls"] == {
        "openrouter": "",
        "minimax": "https://api.minimax.chat/v1",
    }
    assert [c.value for c in at.caption if "models cached" in c.value] == [
        "Model: `MiniMax-M1` · Base URL: `https://api.minimax.chat/v1` · "
        f"0 models cached · Skills dir: `{root}`"
    ]
    assert [(m.label, m.value) for m in at.metric if m.label == "API key"] == [
        ("API key", "set ✅")
    ]
    assert _button(at, "🔄 Fetch models").disabled is True

    provider_radio = _radio(at, "Provider")
    provider_radio.set_value("openrouter").run()
    assert not at.exception
    assert at.session_state["provider"] == "openrouter"
    assert _input(at, key="cfg_key_openrouter").value == "test-key"
    assert _input(at, key="cfg_model_openrouter").value == ""
    assert at.session_state["provider_keys"] == {
        "openrouter": "test-key",
        "minimax": "mm-key",
    }

    # Refresh once: the radio's auto-id includes its default index, which
    # tracks the selected provider, so the old element id is stale after a switch.
    at.run()
    assert not at.exception
    provider_radio = _radio(at, "Provider")
    provider_radio.set_value("custom").run()
    assert not at.exception
    assert at.session_state["provider"] == "custom"
    assert [(m.label, m.value) for m in at.metric if m.label == "Provider"] == [
        ("Provider", "Custom (OpenAI-compatible)")
    ]
    assert PROVIDERS["custom"].note in [c.value for c in at.caption]
    assert [c.value for c in at.caption if "models cached" in c.value] == [
        f"Model: `` · Base URL: `—` · 0 models cached · Skills dir: `{root}`"
    ]


def test_config_invalid_provider_falls_back_to_openrouter(tmp_path):
    root = tmp_path / "skills"
    root.mkdir()
    at = _app(root, "Config", provider="bogus")
    assert not at.exception
    assert at.session_state["provider"] == "openrouter"
    provider_radio = _radio(at, "Provider")
    assert provider_radio.value == "openrouter"
    assert [(m.label, m.value) for m in at.metric if m.label == "Provider"] == [
        ("Provider", "OpenRouter")
    ]
