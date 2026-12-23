"""Nothing a person is shown names, or draws the mark of, an app mediaman took over from.

Licence notices and comments may, and so may code that speaks to those apps or reads what
was saved: identifiers, saved keys and the few strings listed below.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "src" / "mediaman"

#: In a document, the names in any spelling.
_ANY = re.compile(r"sonarr|radarr|prowlarr|\barrs?\b", re.I)
#: In code, a name as written for a person, one opening a phrase, or a mark's class or id.
_SHOWN = re.compile(
    r"Sonarr|Radarr|Prowlarr|SONARR|RADARR|\b[Tt]he arrs\b"
    r"|(?:sonarr|radarr|prowlarr) [a-z]"
    r"|(?:logo|tile|brand|gy)-+(?:sonarr|radarr|prowlarr)"
)
_COMMENTS = re.compile(r"\{#.*?#\}|<!--.*?-->|/\*.*?\*/|(?:^|(?<=\s))//[^\n]*", re.S | re.M)

#: Strings that are compared with what an app answers or what was saved, never shown.
_READ_NOT_SHOWN = {
    ("domain/engine/migrate/service.py", "Sonarr"),
    ("domain/engine/migrate/service.py", "Radarr"),
    ("domain/engine/migrate/service.py", "Prowlarr"),
    ("domain/engine/migrate/config.py", " (Prowlarr)"),
    ("web/repository/asked.py", "' to Radarr"),
    ("web/repository/asked.py", "' to Sonarr"),
    ("web/routes/_history_view.py", r"Added (?:(?:film|show) '.*' by |'.*' to (?:Radarr|Sonarr))"),
    ("web/routes/watch/another_copy_api.py", "Radarr"),
    ("web/routes/watch/another_copy_api.py", "Sonarr"),
}


def _without_sql_comments(text: str) -> str:
    return re.sub(r"--[^\n]*", "", text) if "CREATE TABLE" in text else text


def _strings(path: Path) -> list[str]:
    """The module's strings, without docstrings and without what only goes to the log."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    unseen: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            unseen.add(id(node.value))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "logger"
        ):
            unseen.update(id(inner) for inner in ast.walk(node))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in unseen
    ]


def test_no_server_string_names_them():
    found = [
        (name, said)
        for path in sorted(_SOURCE.rglob("*.py"))
        for name in [path.relative_to(_SOURCE).as_posix()]
        for said in _strings(path)
        if _SHOWN.search(_without_sql_comments(said)) and (name, said) not in _READ_NOT_SHOWN
    ]

    assert found == []


def test_no_page_script_style_or_mail_names_them():
    files = [
        path
        for path in sorted((_SOURCE / "web").rglob("*"))
        if path.suffix in {".html", ".js", ".css", ".svg", ".json", ".txt", ".webmanifest"}
    ]
    assert any(path.name == "_logos.html" for path in files)

    found = [
        (path.relative_to(_SOURCE).as_posix(), match[0])
        for path in files
        for match in _SHOWN.finditer(_COMMENTS.sub("", path.read_text(encoding="utf-8")))
    ]

    assert found == []


def test_no_document_names_them():
    documents = [_ROOT / "README.md", _ROOT / "pyproject.toml"]
    documents += [p for p in sorted((_ROOT / "docs").rglob("*")) if p.suffix in {".md", ".svg"}]

    found = [
        (path.relative_to(_ROOT).as_posix(), number, line.strip())
        for path in documents
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _ANY.search(line)
    ]

    assert found == []
