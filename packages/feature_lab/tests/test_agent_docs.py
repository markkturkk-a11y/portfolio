from pathlib import Path

def test_agent_docs_exist_and_cover_rules():
    root = Path(__file__).resolve().parent.parent
    agents = (root / "AGENTS.md").read_text()
    claude = (root / "CLAUDE.md").read_text()
    for kw in ["fast", "full", "leakage", "seed", "FAIL", "never tune"]:
        assert kw.lower() in agents.lower(), f"AGENTS.md missing: {kw}"
    assert "@AGENTS.md" in claude          # single source of truth import
