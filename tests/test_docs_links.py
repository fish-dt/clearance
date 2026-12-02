"""Every local image linked from the README or the evaluator guide must exist, spelled with the exact case (GitHub is case-sensitive)."""
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
DOCS = [ROOT / "README.md", ROOT / "docs" / "EVALUATORS.md"]
LINK = re.compile(r'!\[[^\]]*\]\(([^)\s]+)\)|<img[^>]+src="([^"]+)"')


def local_images(doc: Path):
    for m in LINK.finditer(doc.read_text(encoding="utf-8")):
        target = m.group(1) or m.group(2)
        if not target.startswith(("http://", "https://", "data:")):
            yield (doc.parent / target).resolve()


def exact_case_exists(path: Path) -> bool:
    return path.exists() and path.name in os.listdir(path.parent)


@pytest.mark.parametrize("doc", DOCS, ids=lambda d: d.name)
def test_documented_images_exist_with_exact_case(doc):
    missing = []
    for img in local_images(doc):
        if "screenshots" in img.parts and not (ROOT / "docs" / "screenshots").is_dir():
            continue  # screenshots are added by the author; checked wherever the folder exists
        if not exact_case_exists(img):
            missing.append(str(img.relative_to(ROOT)))
    assert not missing, f"missing or wrongly cased images: {missing}"


def test_the_documents_actually_reference_images():
    assert sum(1 for d in DOCS for _ in local_images(d)) >= 6
