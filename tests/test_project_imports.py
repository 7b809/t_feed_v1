"""Static import smoke tests for the application package layout."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_all_local_python_imports_resolve_to_project_modules():
    missing = []
    for source in ROOT.rglob("*.py"):
        if any(part in {".git", "myenv", ".venv", "__pycache__"} for part in source.parts):
            continue
        try:
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                root_name = module.split(".", 1)[0]
                if root_name in {"api", "core", "jobs", "models", "repositories", "services"}:
                    target = ROOT.joinpath(*module.split("."))
                    if not (target.with_suffix(".py").is_file() or (target / "__init__.py").is_file()):
                        missing.append(f"{source.relative_to(ROOT)}: {module}")
    assert not missing, "Unresolved local imports:\n" + "\n".join(missing)


def test_telegram_notifier_stale_import_is_absent():
    source = (ROOT / "update_project.py").read_text(encoding="utf-8")
    assert "core.telegram_notifier" not in source
    assert "services.telegram_service" in source
