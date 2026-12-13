"""Unit tests for config merging and per-project keyterm resolution."""

from __future__ import annotations

from pathlib import Path

from omascribed.config import (
    DEFAULT_CONFIG,
    deep_merge,
    extract_project_keyterms,
    language_chip_tag,
    load_config,
    resolve_keyterms,
)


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
    assert language_chip_tag(DEFAULT_CONFIG) == "AUTO"
    bilingual = deep_merge(
        DEFAULT_CONFIG,
        {"api": {"language_code": "eng", "secondary_language_codes": ["ces"]}},
    )
    assert language_chip_tag(bilingual) == "EN/CS"


def test_extract_project_keyterms_and_cache(tmp_path: Path) -> None:
    repo = tmp_path / "my-agent-repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        '{"name": "@org/super-runner", "dependencies": {"zod": "^3.0", "drizzle-orm": "^0.30"}}',
        encoding="utf-8",
    )
    (repo / "AGENTS.md").write_text(
        "# Agent Guide\nUse `WorkflowRunner` and `SkillRegistry` with MCP.\n",
        encoding="utf-8",
    )
    cache_dir = tmp_path / "state"

    terms = extract_project_keyterms(repo, max_terms=20, cache_dir=cache_dir)
    assert "my-agent-repo" in terms
    assert "super-runner" in terms
    assert "drizzle-orm" in terms
    assert "WorkflowRunner" in terms
    assert "SkillRegistry" in terms
    assert (cache_dir / "project-keyterms-cache.json").is_file()

    # Manual project terms take priority over auto-extracted terms (when enabled), which beat base.txt
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (repo / ".elevenlabs-keyterms").write_text("ManualPriorityTerm\n", encoding="utf-8")
    (cfg_dir / "base.txt").write_text("skill\nagentic\n", encoding="utf-8")

    opt_in_cfg = deep_merge(DEFAULT_CONFIG, {"keyterms": {"auto_extract_project_terms": True}})
    _, merged = resolve_keyterms(opt_in_cfg, "my-agent-repo", repo, cfg_dir=cfg_dir, cache_dir=cache_dir)
    assert merged[0] == "ManualPriorityTerm"
    assert merged.index("WorkflowRunner") < merged.index("skill")

    # Disabled by default -> no auto-extracted terms included
    _, default_merged = resolve_keyterms(
        DEFAULT_CONFIG, "my-agent-repo", repo, cfg_dir=cfg_dir, cache_dir=cache_dir
    )
    assert "WorkflowRunner" not in default_merged
