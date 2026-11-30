"""Join path-qualified Kbuild selectors with the inputs of the finished kernel build."""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from build_objects import inspect_build
from capture_scope import MAX_ID, MODULE, Group, Scope, Unit, build_path
from kbuild_rules import ownership


@dataclass(frozen=True, order=True)
class Member:
    target: str
    linkage: str
    object: str
    source: str
    selectors: tuple[str, ...]
    gates: tuple[str, ...]


def inventory(linux, obj, ar, config, policy):
    built = inspect_build(linux, obj, ar)
    rules = ownership(linux, config, built.members, built.unresolved)
    gaps = defaultdict(set, {s: set(notes) for s, notes in rules.gaps.items() if config.get(s) in {"y", "m"}})
    objects, roots, names, consumers = (defaultdict(set) for _ in range(4))
    records = []
    for target, parts in sorted(built.members.items()):
        selectors = tuple(sorted(s for s in rules.owners.get(target, ()) if config.get(s) in {"y", "m"}))
        for s in selectors:
            roots[s].add(target)
        names[PurePosixPath(target).stem.replace("-", "_")].add(target)
        for part in sorted(parts):
            source = built.sources.get(part) or "-"
            gates = tuple(sorted(rules.gates.get((target, part), ())))
            records.append(Member(target, "module" if target in built.modules else "builtin", part, source, selectors, gates))
            consumers[part].add(target)
            if not build_path(part, ".o"):
                for s in selectors:
                    gaps[s].add(f"object path cannot be numbered: {part}")
            elif selectors:
                objects[part].update(selectors)

    # A dependency on a config header does not establish ownership. Outside that
    # option's known objects it is evidence that trimming could also change other code.
    symbols = set(roots)
    external = {}
    for part, references in sorted(built.references.items()):
        for s in (symbols & references) - objects.get(part, set()):
            external.setdefault(s, part)
    for s, part in external.items():
        gaps[s].add(f"{part} references this switch outside its owned objects")

    shared = {s for part, ss in objects.items() if len(ss) > 1 or len(consumers[part]) > 1 for s in ss}
    groups = {}
    for s, targets in roots.items():
        module = "-"
        if len(targets) == 1 and s not in shared:
            t, = targets
            name = PurePosixPath(t).stem.replace("-", "_")
            if (t, s) in rules.direct_modules and len(names[name]) == 1 and re.fullmatch(MODULE, name):
                module = name
        groups[s] = Group(module, policy)
    units = []
    for part, ss in sorted(objects.items()):
        source = built.sources.get(part)
        units.append(Unit(part, source if source and build_path(source, ".c") else "-", tuple(sorted(ss))))
    if len(units) > MAX_ID:
        raise ValueError(f"{len(units)} compiled units exceed the probe ID limit of {MAX_ID}")
    return Scope(units, groups, set(gaps)), records, gaps


def write_members(path, records):
    with path.open("w") as out:
        print("target\tlinkage\tobject\tsource\tselectors\tmember_conditions", file=out)
        for r in records:
            print(r.target, r.linkage, r.object, r.source, " ".join(r.selectors) or "-", " ".join(r.gates) or "-",
                  sep="\t", file=out)


def read_members(path):
    with path.open() as stream:
        next(stream)
        for line in stream:
            target, linkage, obj, source, selectors, gates = line.rstrip("\n").split("\t")
            yield Member(target, linkage, obj, source, () if selectors == "-" else tuple(selectors.split()),
                         () if gates == "-" else tuple(gates.split()))


def write_gaps(path, gaps):
    with path.open("w") as out:
        for s, notes in sorted(gaps.items()):
            for note in sorted(notes):
                print(s, note, sep="\t", file=out)


def read_gaps(path):
    gaps = defaultdict(set)
    for row in path.read_text().splitlines():
        s, note = row.split("\t", 1)
        gaps[s].add(note)
    return gaps
