"""Unit tests for config merging and per-project keyterm resolution."""

from __future__ import annotations

from pathlib import Path

from omascribed.config import DEFAULT_CONFIG, language_chip_tag, load_config, resolve_keyterms


def test_load_config_merges_partial_toml(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text("[api]\nbatch_polish = true\n", encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg["api"]["batch_polish"] is True
    assert cfg["api"]["mode"] == "streaming"
    assert cfg["api"]["realtime_model_id"] == "scribe_v3_live"


def test_resolve_keyterms_prioritizes_project_and_caps_at_100(tmp_path: Path) -> None:
    (tmp_path / "projects").mkdir()
    (tmp_path / "projects" / "flowchart.txt").write_text("# comment\nFlowChart\nCaflou\n", encoding="utf-8")
    base_terms = "\n".join([f"Term{i}" for i in range(120)] + ["flowchart"])
    (tmp_path / "base.txt").write_text(base_terms, encoding="utf-8")

    # Worktree suffix ("flowchart-keek-main") should still load flowchart.txt
    proj, terms = resolve_keyterms(DEFAULT_CONFIG, "flowchart-keek-main", None, cfg_dir=tmp_path)
    assert proj == "flowchart-keek-main"
    assert len(terms) == 100
    assert terms[0] == "FlowChart"
    assert terms[1] == "Caflou"
    assert sum(1 for t in terms if t.lower() == "flowchart") == 1


def test_language_chip_tag_formats_primary_and_secondary() -> None:
    assert language_chip_tag(DEFAULT_CONFIG) == "EN/CS"
