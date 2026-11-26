"""Workflow visibility: hide a workflow's child skills from discovery.

The registry's ``workflows`` block maps a workflow (skill) name to the names of
its child skills. ``search`` and ``route`` see ``visible(catalog, workflows)``,
which drops every child. ``use_skill``, ``call_tool`` and ``auto_start`` keep the
full catalog: hidden means "not discoverable, still loadable". This is separate
from ``routing.exclude``, which means "never pick in route" and leaves search alone.

Pure and standard library only. The server, CLI and cleanup pass in the skills.
"""
import pathlib
import sys
from typing import Any


def _matches(skill: dict[str, Any], name: str) -> bool:
    return skill.get("name") == name


def _plugin_matches(skill: dict[str, Any], plugin: str, bare: str) -> bool:
    # shortcut: path-segment matching (cache/<marketplace>/<plugin>/<version>/skills/<name>/SKILL.md);
    # if a layout breaks it, upgrade to recording the plugin key on each skill entry at registration.
    return skill.get("name") == bare and plugin in pathlib.Path(skill.get("path", "")).parts


def matches_for(skills: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """Every skill ``name`` names: an exact name first, else ``plugin:name`` by path segment."""
    exact = [s for s in skills if _matches(s, name)]
    if exact or ":" not in name:
        return exact
    plugin, bare = name.split(":", 1)
    return [s for s in skills if _plugin_matches(s, plugin, bare)]


def resolve_names(skills: list[dict[str, Any]], names: list[str]):
    """``(found, missing, ambiguous)`` for ``names``.

    ``found`` maps each name that resolves to its skill, in ``names`` order. A name
    with several matches resolves first-wins, as ``use_skill`` always has, and is
    also listed in ``ambiguous``. ``missing`` lists names that no skill provides.
    """
    found: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    ambiguous: list[str] = []
    for name in names:
        if name in found or name in missing:
            continue
        hits = matches_for(skills, name)
        if not hits:
            missing.append(name)
            continue
        found[name] = hits[0]
        if len(hits) > 1:
            ambiguous.append(name)
    return found, missing, ambiguous


def validate_workflows(block, skills=None) -> dict[str, list[str]]:
    """A normalized copy of a ``workflows`` block. Raises ``ValueError`` on a bad shape or a cycle.

    With ``skills``, names are also checked by the skill they resolve to, so
    ``{"deploy": ["p:build"], "build": ["deploy"]}`` is a cycle when ``p:build`` is ``build``.
    """
    if not isinstance(block, dict):
        raise ValueError("workflows must be an object of workflow name -> list of child skill names")
    out: dict[str, list[str]] = {}
    for name, children in block.items():
        if not isinstance(name, str) or not name:
            raise ValueError("workflows: every workflow name must be a non-empty string")
        if not isinstance(children, list) or not all(isinstance(c, str) and c for c in children):
            raise ValueError(f"workflows.{name} must be a list of skill names")
        out[name] = list(dict.fromkeys(children))  # order kept, duplicates dropped
    cycle = _find_cycle(out)
    if cycle is None and skills:
        by_path, label = {}, {}
        for name in list(out) + [c for kids in out.values() for c in kids]:
            hits = matches_for(skills, name)
            key = hits[0].get("path") if hits else f"\0{name}"  # unresolved names stay distinct
            label.setdefault(key, name)
            by_path.setdefault(name, key)
        graph: dict[str, list[str]] = {}
        for name, kids in out.items():
            graph.setdefault(by_path[name], []).extend(by_path[c] for c in kids)
        cycle = _find_cycle(graph)
        cycle = [label[k] for k in cycle] if cycle else None
    if cycle:
        raise ValueError(f"workflows has a cycle: {' -> '.join(cycle)}")
    return out


def _find_cycle(graph: dict[str, list[str]]):
    """The first cycle as a name path ending where it starts, else ``None``."""
    state: dict[str, int] = {}  # 1 visiting, 2 done

    def walk(node, path):
        state[node] = 1
        for child in graph.get(node, []):
            if state.get(child) == 1:
                return path[path.index(child):] + [child]  # visiting means on the current path
            if state.get(child) is None:
                got = walk(child, path + [child])
                if got:
                    return got
        state[node] = 2
        return None

    for start in graph:
        if state.get(start) is None:
            got = walk(start, [start])
            if got:
                return got
    return None


def _skills(catalog):
    return [e for e in catalog if e.get("type") == "skill"]


def hidden_paths(skills: list[dict[str, Any]], workflows: dict[str, list[str]], warn=True) -> set:
    """The ``path`` of every skill some workflow lists as a child."""
    children = [c for kids in workflows.values() for c in kids]
    found, _missing, ambiguous = resolve_names(skills, children)
    if warn:
        for name in ambiguous:
            _note(f"workflow child '{name}' matches several skills; hiding the first "
                  f"({found[name].get('path')}). Use plugin:name to pick one.")
    return {s.get("path") for s in found.values()}


def visible(catalog: list[dict[str, Any]], workflows: dict[str, list[str]], hidden_names=()) -> list[dict[str, Any]]:
    """``catalog`` without the skills that are any workflow's child or named in ``hidden_names``
    (the registry's ``hidden`` list). Tool entries always pass."""
    if not workflows and not hidden_names:
        return list(catalog)
    skills = _skills(catalog)
    hidden = hidden_paths(skills, workflows) if workflows else set()
    hidden |= {s.get("path") for name in hidden_names for s in matches_for(skills, name)}
    return [e for e in catalog if e.get("type") != "skill" or e.get("path") not in hidden]


def children_of(name: str, workflows: dict[str, list[str]], skills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The direct child skills of workflow ``name``, in config order (missing ones skipped).

    ``name`` may be the configured key, or another name for the same skill
    (``p:deploy`` for a ``deploy`` key, or the reverse).
    """
    key = name if name in workflows else None
    if key is None:
        target = matches_for(skills, name)
        if target:
            for k in workflows:
                hits = matches_for(skills, k)
                if hits and hits[0].get("path") == target[0].get("path"):
                    key = k
                    break
    if key is None:
        return []
    found, _, _ = resolve_names(skills, workflows[key])
    return list(found.values())


def first_sentence(text: str, cap: int = 160) -> str:
    """Text up to the first ``. `` or newline, capped at ``cap`` characters."""
    text = (text or "").strip()
    cut = len(text)
    for sep in (". ", "\n"):
        i = text.find(sep)
        if i != -1:
            cut = min(cut, i + (1 if sep == ". " else 0))
    return text[:cut][:cap].rstrip()


_noted: set = set()


def _note(msg: str) -> None:
    if msg in _noted:  # once per process, so every search does not repeat it
        return
    _noted.add(msg)
    try:
        print(f"warden: {msg}", file=sys.stderr)
    except OSError:
        pass
