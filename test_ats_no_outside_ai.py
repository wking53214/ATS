"""Applicant text stays on the machine: no ATS module may import an outside AI service."""

import ast
from pathlib import Path

OUTSIDE_AI = {"openai", "voyageai", "anthropic", "cohere", "mistralai", "groq", "google"}
ROOT = Path(__file__).resolve().parent


def _imported_packages(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]


def test_no_module_imports_an_outside_ai_service():
    found = {
        (path.name, package)
        for path in ROOT.rglob("*.py")
        for package in _imported_packages(path)
        if package in OUTSIDE_AI
    }
    assert not found


def test_optional_requirements_name_no_outside_ai_service():
    lines = (ROOT / "requirements-optional.txt").read_text(encoding="utf-8").splitlines()
    names = {line.split("#")[0].strip().split("=")[0].lower() for line in lines}
    assert not names & {"openai", "voyageai", "anthropic", "cohere", "mistralai", "groq"}
