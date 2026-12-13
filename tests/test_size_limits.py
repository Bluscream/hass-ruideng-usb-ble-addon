"""File (1000 lines) and function (200 lines) size limits for the repository's own code."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE_LIMIT = 1000
FUNCTION_LIMIT = 200


def source_files() -> list[Path]:
    python = [*ROOT.glob("rd_usb/rootfs/usr/lib/**/*.py"), *ROOT.glob("tests/*.py"), *ROOT.glob("scripts/*.py")]
    scripts = [*ROOT.glob("rd_usb/rootfs/usr/bin/*"), ROOT / "unraid/start.sh"]
    return python + scripts


def test_glob_matches_files() -> None:
    files = source_files()
    assert any(p.suffix == ".py" for p in files)
    assert any(p.name == "rd-usb-run" for p in files)


def test_no_file_exceeds_limit() -> None:
    over = [
        f"{p.relative_to(ROOT)}: {n} lines"
        for p in source_files()
        if (n := len(p.read_text(encoding="utf-8").splitlines())) > FILE_LIMIT
    ]
    assert not over, "files over the size limit:\n" + "\n".join(over)


def test_no_python_function_exceeds_limit() -> None:
    over = []
    for path in (p for p in source_files() if p.suffix == ".py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.end_lineno is not None:
                length = node.end_lineno - node.lineno + 1
                if length > FUNCTION_LIMIT:
                    over.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.name}: {length} lines")
    assert not over, "functions over the size limit:\n" + "\n".join(over)
