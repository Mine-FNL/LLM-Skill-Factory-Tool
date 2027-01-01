"""Tests for research context providers and data-driven entity presets."""

from __future__ import annotations

import json

import pytest

from skill_factory.presets import entity_labels, list_presets, load_preset, save_preset
from skill_factory.research import ManualProvider, NullProvider, WebResearchProvider

# -- research providers -----------------------------------------------------


def test_null_provider_contributes_nothing():
    provider = NullProvider()
    assert provider.gather("anything") == ""
    assert provider.gather("") == ""


def test_manual_provider_returns_text_verbatim():
    assert ManualProvider().text == ""
    assert ManualProvider().gather("query") == ""
    text = "  pasted facts\nwith whitespace  "
    provider = ManualProvider(text)
    assert provider.text == text
    assert provider.gather("ignored query") == text
    assert provider.gather("") == text


def test_manual_provider_accepts_keyword_text():
    provider = ManualProvider(text="context")
    assert provider.gather("q") == "context"


def test_web_research_provider_is_unavailable_placeholder():
    assert WebResearchProvider.available is False
    provider = WebResearchProvider(api_key="k")
    assert provider.api_key == "k"
    assert WebResearchProvider().api_key == ""
    with pytest.raises(NotImplementedError, match="Web research is not wired in this build") as exc:
        provider.gather("query")
    assert "WebResearchProvider.gather()" in str(exc.value)


# -- presets ----------------------------------------------------------------


def test_list_presets_missing_dir_returns_empty(tmp_path):
    assert list_presets(tmp_path / "missing") == []


def test_list_presets_returns_sorted_json_stems_only(tmp_path):
    directory = tmp_path / "presets"
    directory.mkdir()
    (directory / "zeta.json").write_text("{}", encoding="utf-8")
    (directory / "alpha.json").write_text("{}", encoding="utf-8")
    (directory / "notes.txt").write_text("not json", encoding="utf-8")
    (directory / "nested").mkdir()
    assert list_presets(directory) == ["alpha", "zeta"]


def test_save_preset_creates_dirs_and_formats_json(tmp_path):
    presets_dir = tmp_path / "nested" / "presets"
    preset = {
        "name": "Banks",
        "description": "Banks on the exchange — Café",
        "entities": [{"name": "Qatar National Bank", "ticker": "QNBK"}],
    }
    path = save_preset(presets_dir, "qse-banks", preset)
    assert path == presets_dir / "qse-banks.json"
    assert path.exists()
    text = path.read_text(encoding="utf-8")
    assert text == json.dumps(preset, indent=2, ensure_ascii=False)
    assert "Café" in text
    assert "\\u00e9" not in text


def test_save_preset_overwrites_existing_file(tmp_path):
    path = save_preset(tmp_path, "demo", {"name": "One", "entities": []})
    assert load_preset(tmp_path, "demo") == {"name": "One", "entities": []}
    save_preset(tmp_path, "demo", {"name": "Two", "entities": [{"name": "X"}]})
    assert load_preset(tmp_path, "demo") == {"name": "Two", "entities": [{"name": "X"}]}
    assert path == tmp_path / "demo.json"


def test_load_preset_reads_utf8_json(tmp_path):
    raw = {"name": "Ünicode", "description": "日本語", "entities": [{"name": "A", "ticker": "A1"}]}
    (tmp_path / "unicode.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert load_preset(tmp_path, "unicode") == raw


def test_load_preset_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_preset(tmp_path, "ghost")


def test_entity_labels_formats_name_and_ticker():
    preset = {
        "entities": [
            {"name": "Qatar National Bank", "ticker": "QNBK"},
            {"name": "  Trimmed Name  ", "ticker": "  TKR  "},
            {"name": "No Ticker"},
            {"name": "Empty Ticker", "ticker": ""},
            {"name": "   ", "ticker": ""},
        ]
    }
    assert entity_labels(preset) == [
        "Qatar National Bank (QNBK)",
        "Trimmed Name (TKR)",
        "No Ticker",
        "Empty Ticker",
    ]


def test_entity_labels_without_entities_key_is_empty():
    assert entity_labels({}) == []
    assert entity_labels({"entities": []}) == []
    assert entity_labels({"name": "no entities"}) == []
