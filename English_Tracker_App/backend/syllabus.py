"""Course syllabus enriched with numbered sections from the Anderson PDF outline."""
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Iterator

from settings import BACKEND_DIR


NUMBER = re.compile(r"^(\d+(?:\.\d+)+)(?=\s|:)")


def walk(nodes: list[dict]) -> Iterator[dict]:
    for node in nodes:
        yield node
        yield from walk(node.get("children", []))


@lru_cache(maxsize=1)
def syllabus() -> list[dict]:
    installed_path = BACKEND_DIR / "syllabus.json"
    source_path = BACKEND_DIR.parent / "frontend/src/syllabus.json"
    source: Path = installed_path if installed_path.exists() else source_path
    curriculum = json.loads(source.read_text(encoding="utf-8"))
    outline = json.loads((BACKEND_DIR / "toc.json").read_text(encoding="utf-8"))
    by_number = {}
    seen = set()
    for node in walk(curriculum):
        seen.add(node["id"])
        match = NUMBER.match(node["id"])
        if match:
            by_number[match[1]] = node

    for section in outline:
        title = section["title"].strip()
        match = NUMBER.match(title)
        if not match or match[1].count(".") < 2 or title in seen:
            continue
        number = match[1]
        parent = by_number.get(number.rsplit(".", 1)[0])
        if parent is None:
            continue
        node = {"id": title, "name": title, "children": []}
        parent.setdefault("children", []).append(node)
        by_number[number] = node
        seen.add(title)
    return curriculum


def completed_topics(saved_flags: dict[str, bool]) -> list[str]:
    completed = []

    def visit(node, inherited=False):
        marked = saved_flags.get(node["id"], inherited)
        children = node.get("children", [])
        descendants = [visit(child, marked) for child in children]
        done = all(descendants) if descendants else marked
        if done:
            completed.append(node["id"])
        return done

    for module in syllabus():
        for chapter in module["children"]:
            for topic in chapter["children"] or [chapter]:
                visit(topic)
    return sorted(completed)
