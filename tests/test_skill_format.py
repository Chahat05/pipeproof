"""Every skill and subagent follows the Agent Skills spec and the Claude Code plugin layout."""
import json
import re
import subprocess
import sys

import pytest
import yaml

from conftest import ROOT, SKILLS

SKILL_DIRS = sorted(p for p in SKILLS.iterdir() if p.is_dir())
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def frontmatter(path):
    text = path.read_text()
    assert text.startswith("---\n"), f"{path} must start with YAML frontmatter"
    end = text.index("\n---", 4)
    return yaml.safe_load(text[4:end]), text[end + 4:]


def test_expected_skills_present():
    names = {p.name for p in SKILL_DIRS}
    assert names == {"sql-reviewer", "data-quality-gate", "pipeline-debugger", "dbt-model-reviewer",
                     "schema-drift-check", "phi-safe-handling", "migration-reconcile", "snowflake-cost-check"}


@pytest.mark.parametrize("skill", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_md_spec(skill):
    fm, body = frontmatter(skill / "SKILL.md")
    assert set(fm) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    assert fm["name"] == skill.name, "name must match the directory"
    assert NAME_RE.match(fm["name"]) and len(fm["name"]) <= 64
    assert 50 <= len(fm["description"]) <= 1024
    assert "Use when" in fm["description"] or "Use whenever" in fm["description"], "say when to use it"
    if "compatibility" in fm:
        assert len(fm["compatibility"]) <= 500
    if "metadata" in fm:
        assert all(isinstance(v, str) for v in fm["metadata"].values())
    assert len(body.splitlines()) < 500, "keep SKILL.md under 500 lines (progressive disclosure)"


@pytest.mark.parametrize("skill", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_has_script_example_and_valid_links(skill):
    assert list((skill / "scripts").glob("*.py")), "each skill ships a script"
    assert [p for p in (skill / "examples").iterdir()], "each skill ships an example"
    _, body = frontmatter(skill / "SKILL.md")
    for link in re.findall(r"\]\(([^)#]+)\)", body):
        if link.startswith("http"):
            continue
        assert (skill / link).exists(), f"broken link {link} in {skill.name}/SKILL.md"
        assert not link.startswith(".."), "references stay inside the skill directory"


@pytest.mark.parametrize("script", sorted(SKILLS.glob("*/scripts/*.py")), ids=lambda p: f"{p.parent.parent.name}/{p.name}")
def test_script_help_runs(script):
    p = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert "usage" in p.stdout.lower()


@pytest.mark.parametrize("agent", sorted((ROOT / "agents").glob("*.md")), ids=lambda p: p.stem)
def test_agent_frontmatter(agent):
    fm, body = frontmatter(agent)
    assert fm["name"] == agent.stem and ":" not in fm["name"]
    assert len(fm["description"]) <= 1024
    assert set(fm) <= {"name", "description", "tools", "disallowedTools", "model", "skills", "memory", "maxTurns"}
    assert len(body.strip()) > 200


def test_plugin_and_marketplace_manifests():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert NAME_RE.match(plugin["name"])
    assert not re.match(r"^(claude|anthropic)", plugin["name"]), "reserved prefix"
    entry = market["plugins"][0]
    assert entry["name"] == plugin["name"], "entry name must equal manifest name"
    assert entry["source"] == "./" and market["owner"]["name"]
    for a in plugin["agents"]:
        assert a.startswith("./") and (ROOT / a).exists()
    assert (ROOT / "skills").is_dir()


def test_no_private_names_in_repo():
    """Optional guard: set PRIVATE_NAMES="name1,name2" to fail on any listed name."""
    import os
    names = [n.strip() for n in os.environ.get("PRIVATE_NAMES", "").split(",") if n.strip()]
    if not names:
        pytest.skip("PRIVATE_NAMES not set")
    banned = re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b", re.I)
    for p in ROOT.rglob("*"):
        if p.is_file() and ".git" not in p.parts and p.suffix in {".md", ".py", ".json", ".sql", ".yml", ".txt", ".csv", ".log"}:
            assert not banned.search(p.read_text(errors="ignore")), f"private name in {p}"


def test_signature_patterns_compile():
    sigs = json.loads((SKILLS / "pipeline-debugger" / "references" / "signatures.json").read_text())
    ids = [s["id"] for s in sigs]
    assert len(ids) == len(set(ids))
    for s in sigs:
        re.compile(s["pattern"])
        assert s["likely_causes"] and s["checks"] and s["fix"]
