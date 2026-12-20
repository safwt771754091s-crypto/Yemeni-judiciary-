"""Guards for the Dependabot auto-merge setup."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
AUTO_MERGE = ROOT / ".github" / "workflows" / "dependabot-auto-merge.yml"


def test_dependabot_tracks_pip_and_actions() -> None:
    config = DEPENDABOT.read_text(encoding="utf-8")
    assert "version: 2" in config
    assert "package-ecosystem: pip" in config
    assert "package-ecosystem: github-actions" in config


def test_runtime_does_not_install_unused_llm_framework_adapters() -> None:
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    for package in (
        "llama-index",
        "langchain-text-splitters",
        "langchain-openai",
        "langchain-anthropic",
        "tiktoken",
    ):
        assert package not in requirements


def test_auto_merge_is_gated_on_the_ci_workflow_result() -> None:
    workflow = AUTO_MERGE.read_text(encoding="utf-8")
    assert "workflow_run:" in workflow
    assert 'workflows: ["CI"]' in workflow
    assert "github.event.workflow_run.conclusion == 'success'" in workflow
    assert "github.event.workflow_run.event == 'pull_request'" in workflow


def test_auto_merge_only_touches_dependabot_pull_requests() -> None:
    workflow = AUTO_MERGE.read_text(encoding="utf-8")
    assert 'author.login == \\"dependabot[bot]\\"' in workflow
    assert 'author.login == \\"app/dependabot\\"' in workflow
    assert 'startswith(\\"dependabot/\\")' in workflow
    assert "gh pr merge" in workflow and "--squash" in workflow
