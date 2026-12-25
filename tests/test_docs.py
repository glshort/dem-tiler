"""The docs: the node reference says what the program does now, and every page is in the table of contents."""
import re
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def test_node_reference_is_up_to_date():
    pages = runpy.run_path(str(ROOT / "tools" / "make_node_reference.py"))["pages"]()
    for name, text in pages.items():
        there = DOCS / "reference" / name
        assert there.is_file() and there.read_text(encoding="utf-8") == text, f"docs/reference/{name} is out of date: run python tools/make_node_reference.py"


def test_all_pages_are_in_the_contents():
    listed = set(re.findall(r"file: (\S+\.md)", (DOCS / "myst.yml").read_text(encoding="utf-8")))
    there = {p.relative_to(DOCS).as_posix() for p in DOCS.rglob("*.md") if "_build" not in p.parts}
    assert listed == there
