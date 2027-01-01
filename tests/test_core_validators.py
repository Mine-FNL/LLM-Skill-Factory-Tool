"""Extra tests for the core library helpers: references, validator, safety,
frontmatter, exporter, models, skill_store and logging_setup.
"""

from __future__ import annotations

import io
import json
import logging
import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import skill_factory.logging_setup as logging_setup
import skill_factory.references as references
import skill_factory.safety as safety
from skill_factory.exporter import copy_skill_to, usage_guide, zip_skill
from skill_factory.frontmatter import build_skill_md, has_frontmatter, split_frontmatter
from skill_factory.logging_setup import configure_logging, get_logger
from skill_factory.models import (
    SKILL_TYPE_HELP,
    SKILL_TYPES,
    TONES,
    GenerationResult,
    SkillMeta,
    SkillSpec,
    TestCase,
    TestResult,
    ValidationReport,
)
from skill_factory.references import combine_references, extract_text_from_upload
from skill_factory.safety import (
    DEFAULT_NAME_LEN,
    DEFAULT_REF_TEXT_BYTES,
    DEFAULT_UPLOAD_BYTES,
    RESERVED_SLUGS,
    InputLimitError,
    ReservedSlugError,
    safe_path_within,
    validate_reference_text,
    validate_skill_name,
    validate_upload,
)
from skill_factory.skill_store import SkillStore, slugify
from skill_factory.validator import estimate_tokens, validate_skill_md

# ===========================================================================
# references.py
# ===========================================================================


def test_extract_text_supports_all_text_extensions_case_insensitively():
    for filename in ("a.txt", "b.md", "c.markdown", "d.rst", "e.csv", "f.json"):
        assert extract_text_from_upload(filename.upper(), b"payload") == "payload"


def test_extract_text_replaces_invalid_utf8_bytes():
    assert extract_text_from_upload("notes.txt", b"ok\xffbad") == "ok\ufffdbad"


def test_extract_pdf_rejects_when_pypdf_missing(monkeypatch):
    monkeypatch.setattr(references, "PDF_AVAILABLE", False)
    with pytest.raises(ValueError, match="PDF support requires the 'pypdf' package"):
        extract_text_from_upload("doc.pdf", b"%PDF-1.4")


def test_extract_pdf_joins_pages_and_strips(monkeypatch):
    captured: list[bytes] = []

    class FakePdfReader:
        def __init__(self, stream) -> None:
            captured.append(stream.getvalue())
            self.pages = [
                SimpleNamespace(extract_text=lambda: "first page"),
                SimpleNamespace(extract_text=lambda: "second page"),
                SimpleNamespace(extract_text=lambda: None),
            ]

    fake_module = types.ModuleType("pypdf")
    fake_module.PdfReader = FakePdfReader
    monkeypatch.setitem(sys.modules, "pypdf", fake_module)
    monkeypatch.setattr(references, "PDF_AVAILABLE", True)

    result = extract_text_from_upload("Report.PDF", b"%PDF-1.7 body")

    assert result == "first page\n\nsecond page"
    assert captured == [b"%PDF-1.7 body"]


def test_extract_pdf_returns_empty_when_no_page_text(monkeypatch):
    class FakePdfReader:
        def __init__(self, stream) -> None:
            self.pages = [SimpleNamespace(extract_text=lambda: None)]

    fake_module = types.ModuleType("pypdf")
    fake_module.PdfReader = FakePdfReader
    monkeypatch.setitem(sys.modules, "pypdf", fake_module)
    monkeypatch.setattr(references, "PDF_AVAILABLE", True)

    assert extract_text_from_upload("scan.pdf", b"%PDF") == ""


def test_extract_pdf_wraps_import_failure(monkeypatch):
    monkeypatch.setattr(references, "PDF_AVAILABLE", True)
    monkeypatch.setitem(sys.modules, "pypdf", None)

    with pytest.raises(ValueError, match="PDF support is unavailable") as excinfo:
        extract_text_from_upload("broken.pdf", b"%PDF")

    assert isinstance(excinfo.value.__cause__, ImportError)


def test_pdf_upload_is_size_checked_before_extraction(monkeypatch):
    monkeypatch.setattr(references, "PDF_AVAILABLE", False)
    monkeypatch.setenv("SF_MAX_UPLOAD_BYTES", "4")

    with pytest.raises(InputLimitError, match=r"Upload 'big\.pdf' is 8 bytes; limit is 4"):
        extract_text_from_upload("big.pdf", b"%PDF-1.4")


def test_unsupported_extension_message_lists_supported_types(monkeypatch):
    monkeypatch.setattr(references, "PDF_AVAILABLE", False)
    with pytest.raises(ValueError) as excinfo:
        extract_text_from_upload("photo.png", b"data")
    assert str(excinfo.value) == (
        "Unsupported file type for 'photo.png'. Supported: .txt, .md, .markdown, .rst, .csv, .json"
    )

    monkeypatch.setattr(references, "PDF_AVAILABLE", True)
    with pytest.raises(ValueError) as excinfo2:
        extract_text_from_upload("photo.png", b"data")
    assert str(excinfo2.value) == (
        "Unsupported file type for 'photo.png'. Supported: "
        ".txt, .md, .markdown, .rst, .csv, .json, .pdf"
    )


def test_combine_references_exact_formatting():
    out = combine_references(
        "  pasted facts  ",
        [(" a.md ", "  file text  "), ("b.md", "\nsecond\n"), ("blank.md", "  ")],
    )
    assert out == (
        "pasted facts\n\n---\n\n# Source:  a.md \nfile text\n\n---\n\n# Source: b.md\nsecond"
    )


def test_combine_references_size_cap_boundary(monkeypatch):
    combined = combine_references("pasted", [("a.md", "text")])
    monkeypatch.setenv("SF_MAX_REF_TEXT_BYTES", str(len(combined)))
    assert combine_references("pasted", [("a.md", "text")]) == combined

    monkeypatch.setenv("SF_MAX_REF_TEXT_BYTES", str(len(combined) - 1))
    with pytest.raises(InputLimitError):
        combine_references("pasted", [("a.md", "text")])


# ===========================================================================
# validator.py
# ===========================================================================

_CLEAN_DESCRIPTION = "Use when the user asks for a structured demo of the workflow."


def _skill_md(
    *,
    name: str | None = "demo-skill",
    description: str | None = _CLEAN_DESCRIPTION,
    body: str = "# Overview\nAlways check the inputs.\n\n## Example\nConcrete example.",
) -> str:
    lines = ["---"]
    if name is not None:
        lines.append(f"name: {name}")
    if description is not None:
        lines.append(f"description: {description}")
    lines.extend(["---", "", body])
    return "\n".join(lines)


def _body_of_lines(count: int) -> str:
    lines = ["# Overview", "Always check the inputs.", "## Example", "Concrete example."]
    lines.extend(["filler line"] * (count - len(lines)))
    return "\n".join(lines)


def test_validator_missing_name_errors():
    rep = validate_skill_md(_skill_md(name=None))
    assert rep.errors == ["Frontmatter is missing a 'name' field."]
    assert rep.warnings == []
    assert rep.suggestions == []


def test_validator_missing_description_errors():
    rep = validate_skill_md(_skill_md(description=None))
    assert rep.errors == ["Frontmatter is missing a 'description' field."]
    assert rep.warnings == []
    assert rep.suggestions == []


def test_validator_invalid_name_reports_exact_message():
    rep = validate_skill_md(_skill_md(name="Bad_Name"))
    assert rep.errors == [
        "'name' must be kebab-case (lowercase letters, digits, hyphens): got 'Bad_Name'."
    ]
    assert rep.warnings == []
    assert rep.suggestions == []


def test_validator_name_length_boundary():
    rep_64 = validate_skill_md(_skill_md(name="a" * 64))
    assert rep_64.errors == []
    assert rep_64.warnings == []
    assert rep_64.suggestions == []

    rep_65 = validate_skill_md(_skill_md(name="a" * 65))
    assert rep_65.errors == ["'name' exceeds 64 characters."]
    assert rep_65.warnings == []
    assert rep_65.suggestions == []


def test_validator_long_description_warns():
    description = ("Use when " + "detail " * 150).strip()
    rep = validate_skill_md(_skill_md(description=description))
    assert rep.ok
    assert rep.warnings == [f"'description' is {len(description)} chars; keep it under 1024."]
    assert rep.suggestions == []


def test_validator_short_description_warning_boundary():
    short = "use when " + "a" * 30
    assert len(short) == 39
    rep_short = validate_skill_md(_skill_md(description=short))
    assert rep_short.ok
    assert rep_short.warnings == [
        "'description' is very short. It should explain what the skill does "
        "AND when to use it (trigger conditions)."
    ]
    assert rep_short.suggestions == []

    exact = "use when " + "a" * 31
    assert len(exact) == 40
    rep_exact = validate_skill_md(_skill_md(description=exact))
    assert rep_exact.warnings == []
    assert rep_exact.suggestions == []


def test_validator_description_without_trigger_hint_suggests_action():
    description = "Explains how to review pull requests with a consistent checklist and tone."
    rep = validate_skill_md(_skill_md(description=description))
    assert rep.ok
    assert rep.warnings == []
    assert rep.suggestions == [
        "Add explicit trigger conditions to the description (e.g. 'Use when…') "
        "so the model reliably knows when to activate the skill."
    ]


def test_validator_trigger_hint_is_case_insensitive():
    description = "USE WHEN the user needs a complete walkthrough of the validation rules."
    rep = validate_skill_md(_skill_md(description=description))
    assert rep.warnings == []
    assert rep.suggestions == []


def test_validator_empty_body_errors_and_returns_early():
    rep = validate_skill_md(_skill_md(body="   \n\n  "))
    assert rep.errors == ["The skill body is empty."]
    assert rep.warnings == []
    assert rep.suggestions == []
    assert rep.frontmatter["name"] == "demo-skill"


def test_validator_missing_frontmatter_reports_error_and_stops():
    rep = validate_skill_md("# Just a body\nAlways check.\n\n## Example\nok")
    assert rep.errors == [
        "Missing or malformed YAML frontmatter. The file must start with a "
        "'---' block containing 'name' and 'description'."
    ]
    assert rep.warnings == []
    assert rep.suggestions == []
    assert rep.frontmatter == {}


def test_validator_malformed_yaml_reports_missing_frontmatter():
    rep = validate_skill_md("---\nname: [broken\n---\n\n# Body\nAlways.\n\n## Example\nok")
    assert len(rep.errors) == 1
    assert "Missing or malformed YAML frontmatter" in rep.errors[0]
    assert rep.frontmatter == {}


def test_validator_body_without_structure_imperative_or_example_suggests_all_three():
    body = "Straightforward prose describing the process without concrete illustrations."
    rep = validate_skill_md(_skill_md(body=body))
    assert rep.ok
    assert len(rep.suggestions) == 3
    assert "section headings" in rep.suggestions[0]
    assert "imperative voice" in rep.suggestions[1]
    assert "concrete example" in rep.suggestions[2]


def test_validator_indented_headings_count_towards_structure():
    body = "  # Overview\nAlways check the inputs.\n  ## Example\nConcrete example."
    rep = validate_skill_md(_skill_md(body=body))
    assert rep.suggestions == []


def test_validator_long_body_boundary_400_vs_401_lines():
    assert len(_body_of_lines(400).splitlines()) == 400
    rep_400 = validate_skill_md(_skill_md(body=_body_of_lines(400)))
    assert rep_400.suggestions == []

    rep_401 = validate_skill_md(_skill_md(body=_body_of_lines(401)))
    assert rep_401.suggestions == [
        "The body is 401 lines. Consider progressive disclosure: keep the "
        "main file focused and move deep detail into a 'references/' file."
    ]


def test_validator_token_budget_warning_threshold():
    prefix = "# A\nAlways.\n## Example\n"
    body_15 = prefix + "x" * (60 - len(prefix))
    assert len(body_15) == 60
    assert estimate_tokens(body_15) == 15
    rep_ok = validate_skill_md(_skill_md(body=body_15), token_budget=10)
    assert rep_ok.warnings == []
    assert rep_ok.suggestions == []

    body_16 = prefix + "x" * (64 - len(prefix))
    assert len(body_16) == 64
    rep_warn = validate_skill_md(_skill_md(body=body_16), token_budget=10)
    assert rep_warn.warnings == [
        "Body is ~16 tokens, well above the 10-token target. "
        "Trim to only non-obvious, high-value knowledge."
    ]


def test_validator_zero_token_budget_disables_token_warning():
    prefix = "# A\nAlways.\n## Example\n"
    body = prefix + "x" * (200 - len(prefix))
    rep = validate_skill_md(_skill_md(body=body), token_budget=0)
    assert rep.warnings == []
    assert rep.suggestions == []


def test_validator_report_exposes_parsed_frontmatter():
    rep = validate_skill_md(_skill_md())
    assert rep.ok is True
    assert rep.frontmatter == {"name": "demo-skill", "description": _CLEAN_DESCRIPTION}
    assert rep.errors == []
    assert rep.warnings == []
    assert rep.suggestions == []


def test_validator_estimate_tokens_truncates_partial_tokens():
    assert estimate_tokens("abc") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("a" * 399) == 99


# ===========================================================================
# safety.py
# ===========================================================================


@pytest.mark.parametrize("raw", ["", "not-a-number", "0", "-7"])
def test_safety_env_caps_fall_back_to_defaults_on_invalid_values(monkeypatch, raw):
    monkeypatch.setenv("SF_MAX_REF_TEXT_BYTES", raw)
    monkeypatch.setenv("SF_MAX_UPLOAD_BYTES", raw)
    monkeypatch.setenv("SF_MAX_NAME_LEN", raw)

    assert safety.MAX_REF_TEXT_BYTES() == DEFAULT_REF_TEXT_BYTES
    assert safety.MAX_UPLOAD_BYTES() == DEFAULT_UPLOAD_BYTES
    assert safety.MAX_NAME_LEN() == DEFAULT_NAME_LEN


def test_safety_env_caps_are_read_at_call_time(monkeypatch):
    monkeypatch.setenv("SF_MAX_REF_TEXT_BYTES", "123")
    monkeypatch.setenv("SF_MAX_UPLOAD_BYTES", "456")
    monkeypatch.setenv("SF_MAX_NAME_LEN", "9")

    assert safety.MAX_REF_TEXT_BYTES() == 123
    assert safety.MAX_UPLOAD_BYTES() == 456
    assert safety.MAX_NAME_LEN() == 9


def test_validate_reference_text_rejects_non_string():
    with pytest.raises(InputLimitError, match="Reference text must be a string"):
        validate_reference_text(None)  # type: ignore[arg-type]


def test_validate_reference_text_counts_utf8_bytes_at_exact_limit(monkeypatch):
    monkeypatch.setenv("SF_MAX_REF_TEXT_BYTES", "5")
    assert validate_reference_text("abcde") == "abcde"
    with pytest.raises(InputLimitError, match="6 bytes; limit is 5"):
        validate_reference_text("abcdef")


def test_validate_reference_text_counts_multibyte_characters_as_bytes(monkeypatch):
    monkeypatch.setenv("SF_MAX_REF_TEXT_BYTES", "11")
    assert validate_reference_text("é" * 5) == "é" * 5  # 10 bytes
    with pytest.raises(InputLimitError, match="12 bytes; limit is 11"):
        validate_reference_text("é" * 6)


def test_validate_upload_accepts_bytearray_and_returns_bytes():
    result = validate_upload("a.bin", bytearray(b"abc"))
    assert result == b"abc"
    assert isinstance(result, bytes)
    assert not isinstance(result, bytearray)


def test_validate_upload_size_boundary_and_message(monkeypatch):
    monkeypatch.setenv("SF_MAX_UPLOAD_BYTES", "3")
    assert validate_upload("a.bin", b"abc") == b"abc"
    with pytest.raises(InputLimitError, match=r"Upload 'a\.bin' is 4 bytes; limit is 3"):
        validate_upload("a.bin", b"abcd")


def test_validate_upload_rejects_non_binary_types():
    with pytest.raises(InputLimitError, match=r"Upload 'x\.bin' is not binary data"):
        validate_upload("x.bin", [1, 2, 3])  # type: ignore[arg-type]


def test_validate_skill_name_accepts_exact_length_limit(monkeypatch):
    monkeypatch.setenv("SF_MAX_NAME_LEN", "8")
    assert validate_skill_name("abcd-efg") == "abcd-efg"
    with pytest.raises(ValueError, match="9 chars; limit is 8"):
        validate_skill_name("abcd-efgh")


def test_validate_skill_name_reserved_checked_after_slugification():
    with pytest.raises(ReservedSlugError, match="'con' is a reserved name"):
        validate_skill_name("CON")
    with pytest.raises(ReservedSlugError, match="'///' is a reserved name"):
        validate_skill_name("///")


def test_reserved_slugs_exact_set():
    expected = {"", ".", "..", "~", "con", "prn", "aux", "nul"}
    expected |= {f"com{i}" for i in range(1, 10)}
    expected |= {f"lpt{i}" for i in range(1, 10)}
    assert frozenset(expected) == RESERVED_SLUGS


def test_safe_path_within_accepts_root_and_nonexistent_nested_paths(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    assert safe_path_within(root, root) == root.resolve()
    nested = root / "a" / "b.txt"
    assert safe_path_within(root, nested) == nested.resolve()


def test_safe_path_within_rejects_sibling_with_shared_prefix(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    sibling = tmp_path / "root-sibling"
    sibling.mkdir()
    target = sibling / "x.txt"

    with pytest.raises(ValueError) as excinfo:
        safe_path_within(root, target)

    assert str(excinfo.value) == (f"Path '{target}' is outside the allowed root '{root}'.")


def test_safe_path_within_rejects_symlink_escaping_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    link = root / "link.txt"
    link.symlink_to(secret)

    with pytest.raises(ValueError, match="outside the allowed root"):
        safe_path_within(root, link)


def test_safe_path_within_accepts_symlink_staying_inside_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    real = root / "real.txt"
    real.write_text("ok", encoding="utf-8")
    link = root / "link.txt"
    link.symlink_to(real)

    assert safe_path_within(root, link) == real.resolve()


# ===========================================================================
# frontmatter.py
# ===========================================================================


def test_split_frontmatter_tolerates_bom():
    text = "\ufeff---\nname: bom-skill\ndescription: Use when.\n---\n\n# Body\n"
    fm, body = split_frontmatter(text)
    assert fm == {"name": "bom-skill", "description": "Use when."}
    assert body == "# Body"
    assert has_frontmatter(text) is True


def test_split_frontmatter_accepts_padded_closing_delimiter():
    fm, body = split_frontmatter("---\nname: ws\n  ---  \nBody line\n")
    assert fm == {"name": "ws"}
    assert body == "Body line"


def test_split_frontmatter_returns_empty_for_non_dict_yaml():
    text = "---\n- one\n- two\n---\n\nBody line\n"
    fm, body = split_frontmatter(text)
    assert fm == {}
    assert body == "Body line"
    assert has_frontmatter(text) is False


def test_split_frontmatter_returns_empty_for_scalar_yaml():
    text = "---\njust a string\n---\nbody"
    fm, body = split_frontmatter(text)
    assert fm == {}
    assert body == "body"
    assert has_frontmatter(text) is False


def test_split_frontmatter_empty_block_is_not_frontmatter():
    text = "---\n---\nbody"
    fm, body = split_frontmatter(text)
    assert fm == {}
    assert body == "body"
    assert has_frontmatter(text) is False


def test_split_frontmatter_requires_delimiter_at_start():
    text = "\n---\nname: x\n---\nbody"
    assert split_frontmatter(text) == ({}, text)
    assert has_frontmatter(text) is False


def test_split_frontmatter_unclosed_block_returns_original_text():
    text = "---\nname: x\nno closing delimiter"
    assert split_frontmatter(text) == ({}, text)


def test_build_skill_md_formats_yaml_preserves_order_and_unicode():
    fm = {"name": "demo", "description": "Café — 日本語", "tags": ["a", "b"]}
    md = build_skill_md(fm, "  # Overview\n\nBody text.  ")
    assert md == (
        "---\n"
        "name: demo\n"
        "description: Café — 日本語\n"
        "tags:\n"
        "- a\n"
        "- b\n"
        "---\n\n"
        "# Overview\n\nBody text.\n"
    )
    parsed, body = split_frontmatter(md)
    assert parsed == fm
    assert list(parsed) == ["name", "description", "tags"]
    assert body == "# Overview\n\nBody text."


# ===========================================================================
# exporter.py
# ===========================================================================


def _seed_store(tmp_path):
    store = SkillStore(tmp_path)
    spec = SkillSpec(
        name="demo",
        description="Use when demoing.",
        tags=["alpha", "beta"],
        base_skill="base-skill",
    )
    meta1 = SkillMeta.from_spec(spec, version=1, model="m1", version_notes="first")
    meta1.test_results.append(
        TestResult(test_name="t", user_prompt="p", output="o", model="m1", rating="up")
    )
    store.save_new_version("demo", "---\nname: demo\n---\nbody v1", meta1)
    meta2 = SkillMeta.from_spec(spec, version=2, model="m2", version_notes="second")
    store.save_new_version("demo", "---\nname: demo\n---\nbody v2", meta2)
    return store


def test_zip_skill_explicit_version_uses_that_version(tmp_path):
    store = _seed_store(tmp_path)
    data = zip_skill(store, "demo", version=1)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert sorted(zf.namelist()) == ["demo/SKILL.md", "demo/USAGE.md", "demo/metadata.json"]
        assert "body v1" in zf.read("demo/SKILL.md").decode()
        meta_json = json.loads(zf.read("demo/metadata.json").decode())
        assert meta_json["version"] == 1
        assert meta_json["version_notes"] == "first"
        assert meta_json["test_results"][0]["rating"] == "up"
        usage = zf.read("demo/USAGE.md").decode()
        assert "Version: v1" in usage
        assert "Extends base skill: base-skill" in usage


def test_zip_skill_all_versions_contains_metadata_and_no_usage(tmp_path):
    store = _seed_store(tmp_path)
    data = zip_skill(store, "demo", all_versions=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert sorted(zf.namelist()) == [
            "demo/v1/SKILL.md",
            "demo/v1/metadata.json",
            "demo/v2/SKILL.md",
            "demo/v2/metadata.json",
        ]
        for v in (1, 2):
            meta = json.loads(zf.read(f"demo/v{v}/metadata.json").decode())
            assert meta["version"] == v
            assert f"body v{v}" in zf.read(f"demo/v{v}/SKILL.md").decode()


def test_zip_skill_missing_slug_raises_file_not_found(tmp_path):
    store = SkillStore(tmp_path)
    with pytest.raises(FileNotFoundError, match="No versions for skill 'ghost'"):
        zip_skill(store, "ghost")


def test_copy_skill_to_explicit_version(tmp_path):
    store = _seed_store(tmp_path)
    dest = tmp_path / "out" / "nested"

    target = copy_skill_to(store, "demo", dest, version=1)

    assert target == dest / "demo"
    assert "body v1" in (target / "SKILL.md").read_text(encoding="utf-8")
    meta = json.loads((target / "metadata.json").read_text(encoding="utf-8"))
    assert meta["version"] == 1


def test_copy_skill_to_skips_missing_metadata_file(tmp_path):
    store = SkillStore(tmp_path)
    vdir = store.version_dir("bare", 1)
    vdir.mkdir(parents=True)
    (vdir / "SKILL.md").write_text("---\nname: bare\n---\nbody", encoding="utf-8")
    dest = tmp_path / "out"

    target = copy_skill_to(store, "bare", dest)

    assert (target / "SKILL.md").read_text(encoding="utf-8").endswith("body")
    assert not (target / "metadata.json").exists()


def test_copy_skill_to_missing_slug_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError, match="No versions for skill 'ghost'"):
        copy_skill_to(SkillStore(tmp_path), "ghost", tmp_path / "out")


def test_usage_guide_defaults_and_optional_fields():
    meta = SkillMeta(name="demo", description="", tags=[], version=3)
    guide = usage_guide("demo-z", meta)
    assert "**What it does:** (see SKILL.md)" in guide
    assert "- Tags: —" in guide
    assert "- Version: v3" in guide
    assert "- Type: domain-expert" in guide
    assert "Extends base skill" not in guide
    assert "`demo-z/SKILL.md`" in guide

    meta2 = SkillMeta(
        name="demo",
        description="Use when demoing.",
        tags=["a", "b"],
        version=2,
        skill_type="workflow",
        base_skill="base",
    )
    guide2 = usage_guide("demo", meta2)
    assert "**What it does:** Use when demoing." in guide2
    assert "- Tags: a, b" in guide2
    assert "- Type: workflow" in guide2
    assert "- Extends base skill: base" in guide2


# ===========================================================================
# models.py
# ===========================================================================


def test_skill_spec_roundtrip_and_unknown_keys():
    spec = SkillSpec(
        name="s",
        description="Use when s.",
        skill_type="workflow",
        domain_focus="fin",
        tags=["a"],
        entities=["E"],
        requirements=["R"],
        base_skill="base",
        token_budget=800,
        tone="concise",
        reference_text="ref",
    )
    data = spec.to_dict()
    assert set(data) == {
        "name",
        "description",
        "skill_type",
        "domain_focus",
        "tags",
        "entities",
        "requirements",
        "base_skill",
        "token_budget",
        "tone",
        "reference_text",
    }
    assert SkillSpec.from_dict(data) == spec

    partial = SkillSpec.from_dict({"name": "only", "unknown": 123})
    assert partial == SkillSpec(name="only")
    assert partial.token_budget == 1500
    assert partial.tone == "balanced"
    assert partial.base_skill is None


def test_skill_spec_mutable_defaults_are_independent():
    a = SkillSpec(name="a")
    b = SkillSpec(name="b")
    a.tags.append("t")
    a.entities.append("E")
    a.requirements.append("R")
    assert b.tags == []
    assert b.entities == []
    assert b.requirements == []


def test_test_result_roundtrip_defaults_and_unknown_keys():
    result = TestResult(test_name="n", user_prompt="p", output="o", model="m")
    assert result.rating == ""
    assert result.notes == ""
    assert isinstance(result.created_at, float)
    assert result.created_at > 0
    assert TestResult.__test__ is False

    data = result.to_dict()
    assert data["test_name"] == "n"
    assert TestResult.from_dict({**data, "unexpected": "x"}) == result

    explicit = TestResult.from_dict(
        {
            "test_name": "n",
            "user_prompt": "p",
            "output": "o",
            "model": "m",
            "rating": "down",
            "notes": "bad",
            "created_at": 10.0,
        }
    )
    assert explicit.rating == "down"
    assert explicit.notes == "bad"
    assert explicit.created_at == 10.0


def _meta_with_results() -> SkillMeta:
    return SkillMeta(
        name="demo",
        description="Use when demoing.",
        skill_type="workflow",
        domain_focus="ops",
        tags=["a"],
        entities=["E1"],
        base_skill="base-skill",
        version=2,
        version_notes="notes",
        model="m1",
        created_at=789.0,
        test_results=[
            TestResult(
                test_name="t1",
                user_prompt="p1",
                output="o1",
                model="m1",
                rating="up",
                notes="n1",
                created_at=123.0,
            )
        ],
        eval_results=[{"n": 1}],
        lift_pp=1.5,
        lift_ci_pp=(0.5, 2.5),
        base_pass_rate=0.4,
        skill_pass_rate=0.8,
        last_eval_set="set-a",
        last_eval_at=456.0,
    )


def test_skill_meta_to_dict_serialises_test_results():
    meta = _meta_with_results()
    data = meta.to_dict()
    assert isinstance(data["test_results"][0], dict)
    assert data["test_results"][0]["test_name"] == "t1"
    assert data["test_results"][0]["rating"] == "up"
    assert data["lift_ci_pp"] == (0.5, 2.5)
    assert data["eval_results"] == [{"n": 1}]


def test_skill_meta_from_dict_json_roundtrip_and_unknown_keys():
    meta = _meta_with_results()
    payload = json.loads(json.dumps(meta.to_dict()))
    payload["extra_unknown"] = "ignored"

    restored = SkillMeta.from_dict(payload)

    assert restored == meta
    assert restored.test_results[0].rating == "up"
    assert restored.lift_ci_pp == (0.5, 2.5)


def test_skill_meta_from_dict_handles_missing_or_null_results():
    payload = {"name": "demo", "test_results": None}
    assert SkillMeta.from_dict(payload).test_results == []
    assert SkillMeta.from_dict({"name": "demo"}).test_results == []


def test_skill_meta_from_dict_coerces_lift_ci_pp():
    assert SkillMeta.from_dict({"name": "x", "lift_ci_pp": [1, "2.5"]}).lift_ci_pp == (1.0, 2.5)
    assert SkillMeta.from_dict({"name": "x", "lift_ci_pp": [1.0, 2.0, 3.0]}).lift_ci_pp == (
        0.0,
        0.0,
    )
    assert SkillMeta.from_dict({"name": "x", "lift_ci_pp": []}).lift_ci_pp == (0.0, 0.0)
    assert SkillMeta.from_dict({"name": "x", "lift_ci_pp": (3.0, 4.0)}).lift_ci_pp == (3.0, 4.0)


def test_skill_meta_from_spec_copies_lists_and_fields():
    spec = SkillSpec(
        name="myskill",
        description="Use when.",
        skill_type="hybrid",
        domain_focus="d",
        tags=["x", "y"],
        entities=["e"],
        requirements=["r"],
        base_skill="base",
        token_budget=900,
        tone="concise",
        reference_text="ref",
    )

    meta = SkillMeta.from_spec(spec, version=3, model="model-a", version_notes="initial draft")

    assert meta.name == "myskill"
    assert meta.description == "Use when."
    assert meta.skill_type == "hybrid"
    assert meta.domain_focus == "d"
    assert meta.base_skill == "base"
    assert meta.version == 3
    assert meta.model == "model-a"
    assert meta.version_notes == "initial draft"
    assert meta.tags == ["x", "y"]
    assert meta.tags is not spec.tags
    assert meta.entities == ["e"]
    assert meta.entities is not spec.entities
    assert meta.test_results == []
    assert meta.eval_results == []
    assert meta.lift_pp == 0.0
    assert meta.lift_ci_pp == (0.0, 0.0)


def test_skill_meta_mutable_defaults_are_independent():
    a = SkillMeta(name="a")
    b = SkillMeta(name="b")
    a.tags.append("x")
    a.test_results.append(TestResult(test_name="t", user_prompt="p", output="o", model="m"))
    a.eval_results.append({"k": 1})
    assert b.tags == []
    assert b.test_results == []
    assert b.eval_results == []


def test_generation_result_defaults_are_independent():
    first = GenerationResult(content="c")
    second = GenerationResult(content="d")
    assert first.model == ""
    assert first.usage == {}
    first.usage["x"] = 1
    assert second.usage == {}


def test_validation_report_ok_summary_and_defaults():
    report = ValidationReport(warnings=["w"], suggestions=["s"])
    assert report.ok is True
    assert report.summary() == "0 error(s), 1 warning(s), 1 suggestion(s)"
    report.errors.append("e")
    assert report.ok is False
    assert report.summary() == "1 error(s), 1 warning(s), 1 suggestion(s)"

    first = ValidationReport()
    second = ValidationReport()
    first.frontmatter["k"] = "v"
    assert second.frontmatter == {}


def test_test_case_to_dict_and_not_collected():
    case = TestCase(name="happy", user_prompt="do it")
    assert TestCase.__test__ is False
    assert case.to_dict() == {"name": "happy", "user_prompt": "do it"}


def test_model_constants_are_consistent():
    assert SKILL_TYPES == ["domain-expert", "specialist", "workflow", "hybrid"]
    assert TONES == ["concise", "balanced", "comprehensive"]
    assert set(SKILL_TYPE_HELP) == set(SKILL_TYPES)
    assert all(value for value in SKILL_TYPE_HELP.values())


# ===========================================================================
# skill_store.py
# ===========================================================================


def test_store_exists_with_and_without_version(tmp_path):
    store = SkillStore(tmp_path)
    assert store.exists("ghost") is False
    assert store.exists("ghost", 1) is False

    store.save_new_version("demo", "content", SkillMeta(name="demo"))

    assert store.exists("demo") is True
    assert store.exists("demo", 1) is True
    assert store.exists("demo", 2) is False


def test_store_versions_numeric_sort_and_ignores_noise(tmp_path):
    store = SkillStore(tmp_path)
    for v in (1, 2, 10):
        vdir = store.version_dir("demo", v)
        vdir.mkdir(parents=True)
        (vdir / "SKILL.md").write_text(f"v{v}", encoding="utf-8")
    skill_dir = store.skill_dir("demo")
    (skill_dir / "not-a-version").mkdir()
    (skill_dir / "v3").mkdir()  # no SKILL.md -> ignored
    (skill_dir / "v1-extra").mkdir()
    (skill_dir / "README.md").write_text("x", encoding="utf-8")

    assert store.versions("demo") == [1, 2, 10]
    assert store.latest_version("demo") == 10
    assert store.exists("demo", 3) is False


def test_store_list_skills_skips_files_and_versionless_dirs(tmp_path):
    store = SkillStore(tmp_path)
    store.save_new_version("beta", "b", SkillMeta(name="beta"))
    store.save_new_version("alpha", "a", SkillMeta(name="alpha"))
    (tmp_path / "loose.txt").write_text("x", encoding="utf-8")
    empty_dir = tmp_path / "empty-dir"
    (empty_dir / "v1").mkdir(parents=True)

    assert store.list_skills() == ["alpha", "beta"]


def test_store_load_missing_skill_raises(tmp_path):
    store = SkillStore(tmp_path)
    with pytest.raises(FileNotFoundError, match="No versions for skill 'ghost'"):
        store.load_content("ghost")
    with pytest.raises(FileNotFoundError, match="No versions for skill 'ghost'"):
        store.load_meta("ghost")
    with pytest.raises(FileNotFoundError, match="No versions for skill 'ghost'"):
        store.load("ghost")


def test_store_load_explicit_missing_version_content_raises(tmp_path):
    store = SkillStore(tmp_path)
    store.save_new_version("demo", "a", SkillMeta(name="demo"))
    with pytest.raises(FileNotFoundError):
        store.load_content("demo", 5)
    with pytest.raises(FileNotFoundError):
        store.load("demo", 5)


def test_store_load_meta_falls_back_to_minimal_metadata(tmp_path):
    store = SkillStore(tmp_path)
    vdir = store.version_dir("bare", 1)
    vdir.mkdir(parents=True)
    (vdir / "SKILL.md").write_text("body", encoding="utf-8")

    meta = store.load_meta("bare")

    assert meta.name == "bare"
    assert meta.version == 1
    assert meta.description == ""
    assert meta.tags == []


def test_store_library_skips_corrupt_metadata(tmp_path):
    store = SkillStore(tmp_path)
    store.save_new_version("good", "ok", SkillMeta(name="good", description="Use when good."))
    vdir = store.version_dir("broken", 1)
    vdir.mkdir(parents=True)
    (vdir / "SKILL.md").write_text("body", encoding="utf-8")
    (vdir / "metadata.json").write_text("{not valid json", encoding="utf-8")

    assert store.list_skills() == ["broken", "good"]
    assert [meta.name for meta in store.library()] == ["good"]


def test_store_update_meta_creates_version_dir_without_skill_file(tmp_path):
    store = SkillStore(tmp_path)
    meta = SkillMeta(name="fresh", version=2, description="Use when fresh.")

    store.update_meta("fresh", 2, meta)

    vdir = store.version_dir("fresh", 2)
    assert (vdir / "metadata.json").exists()
    assert not (vdir / "SKILL.md").exists()
    loaded = json.loads((vdir / "metadata.json").read_text(encoding="utf-8"))
    assert loaded == json.loads(json.dumps(meta.to_dict()))


def test_store_save_and_overwrite_set_meta_version(tmp_path):
    store = SkillStore(tmp_path)
    meta = SkillMeta(name="demo")
    assert store.save_new_version("demo", "one", meta) == 1
    assert meta.version == 1

    stale = SkillMeta(name="demo", version=1)
    assert store.save_new_version("demo", "two", stale) == 2
    assert stale.version == 2

    rewrite = SkillMeta(name="demo", version=1, version_notes="rewritten")
    store.overwrite_version("demo", 1, "new one", rewrite)
    assert rewrite.version == 1
    content, loaded = store.load("demo", 1)
    assert content == "new one"
    assert loaded.version_notes == "rewritten"
    assert store.versions("demo") == [1, 2]


def test_slugify_truncates_and_normalises():
    slug = slugify("Long Skill Name " * 10)
    assert len(slug) == 64
    assert slug.startswith("long-skill-name-long-skill-name")
    assert set(slug) <= set("abcdefghijklmnopqrstuvwxyz-")
    assert slugify("x" * 70) == "x" * 64
    assert slugify("---") == ""
    assert slugify("") == ""
    assert slugify("  Hello,  World!! ") == "hello-world"


# ===========================================================================
# logging_setup.py
# ===========================================================================

_NOISY_LOGGERS = ("httpx", "httpcore", "urllib3.connectionpool", "openai._base_client")


@pytest.fixture(autouse=True)
def _isolate_logging():
    root = logging.getLogger("skill_factory")
    saved_handlers = root.handlers[:]
    saved_level = root.level
    saved_propagate = root.propagate
    saved_configured = logging_setup._CONFIGURED
    noisy_levels = {name: logging.getLogger(name).level for name in _NOISY_LOGGERS}
    logging_setup._CONFIGURED = False
    yield
    root.handlers = saved_handlers
    root.setLevel(saved_level)
    root.propagate = saved_propagate
    logging_setup._CONFIGURED = saved_configured
    for name, level in noisy_levels.items():
        logging.getLogger(name).setLevel(level)


def test_configure_logging_int_level_and_noisy_logger_floor():
    root = configure_logging(logging.ERROR, force=True)

    assert root.level == logging.ERROR
    for name in _NOISY_LOGGERS:
        assert logging.getLogger(name).level == logging.ERROR


def test_configure_logging_unknown_level_defaults_to_warning(monkeypatch):
    monkeypatch.delenv("SKILL_FACTORY_LOG_LEVEL", raising=False)
    root = configure_logging("not-a-level", force=True)
    assert root.level == logging.WARNING


def test_configure_logging_env_level_overrides_and_ignores_unknown(monkeypatch):
    monkeypatch.setenv("SKILL_FACTORY_LOG_LEVEL", "debug")
    root = configure_logging("ERROR", force=True)
    assert root.level == logging.DEBUG
    for name in _NOISY_LOGGERS:
        assert logging.getLogger(name).level == logging.WARNING

    monkeypatch.setenv("SKILL_FACTORY_LOG_LEVEL", "NOPE")
    root = configure_logging("INFO", force=True)
    assert root.level == logging.INFO


def test_configure_logging_plain_output_goes_to_stream(monkeypatch):
    # CI exports SKILL_FACTORY_LOG_FORMAT=json; this test asserts the plain default.
    monkeypatch.delenv("SKILL_FACTORY_LOG_FORMAT", raising=False)
    stream = io.StringIO()
    configure_logging("INFO", stream=stream, force=True)

    logging.getLogger("skill_factory.plain").info("hello %s", "world")

    output = stream.getvalue()
    assert output.startswith("20")
    assert " INFO skill_factory.plain: hello world" in output


def test_configure_logging_fmt_plain_overrides_json_env(monkeypatch):
    monkeypatch.setenv("SKILL_FACTORY_LOG_FORMAT", "json")
    stream = io.StringIO()
    configure_logging("INFO", fmt="plain", stream=stream, force=True)

    handler = logging.getLogger("skill_factory").handlers[0]
    assert not isinstance(handler.formatter, logging_setup._JsonFormatter)
    logging.getLogger("skill_factory.x").info("plain message")
    output = stream.getvalue()
    assert "plain message" in output
    assert not output.lstrip().startswith("{")


def test_configure_logging_json_format_includes_extras_and_exception():
    stream = io.StringIO()
    configure_logging("DEBUG", fmt="json", stream=stream, force=True)
    log = logging.getLogger("skill_factory.json")

    log.info(
        "count=%s",
        3,
        extra={"request_id": "req-9", "path": Path("/tmp/x"), "_hidden": "no"},
    )
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("failed")

    lines = stream.getvalue().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["level"] == "INFO"
    assert first["logger"] == "skill_factory.json"
    assert first["msg"] == "count=3"
    assert first["ts"].startswith("20")
    assert first["request_id"] == "req-9"
    assert first["path"] == "/tmp/x"
    assert "_hidden" not in first

    second = json.loads(lines[1])
    assert second["level"] == "ERROR"
    assert second["msg"] == "failed"
    assert "ValueError: boom" in second["exc"]


def test_configure_logging_force_replaces_handler_stream():
    old_stream = io.StringIO()
    configure_logging("INFO", stream=old_stream, force=True)
    new_stream = io.StringIO()
    root = configure_logging("INFO", stream=new_stream, force=True)

    assert len(root.handlers) == 1
    logging.getLogger("skill_factory.switch").info("to new")

    assert old_stream.getvalue() == ""
    assert "to new" in new_stream.getvalue()


def test_get_logger_autoconfigures_and_normalises_names():
    log = get_logger("validator")
    assert log.name == "skill_factory.validator"
    assert logging_setup._CONFIGURED is True
    assert len(logging.getLogger("skill_factory").handlers) == 1

    prefixed = get_logger("skill_factory.exporter")
    assert prefixed.name == "skill_factory.exporter"
    assert prefixed is logging.getLogger("skill_factory.exporter")
