"""Wire IDs identify compilation units; option ownership is a separate relation."""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

SYMBOL = r"CONFIG_[A-Za-z0-9_]+"
MODULE = r"[A-Za-z0-9_][A-Za-z0-9_-]*"
POLICIES = {"auto", "keep", "drop", "defer"}
HEADER = "KCFG-SCOPE\t2"
MAX_ID = 65535


def build_path(path, suffix):
    return len(path) <= 4095 and path.endswith(suffix) and all(
        p not in {".", ".."} and re.fullmatch(r"[A-Za-z0-9_+.\-]+", p) for p in path.split("/"))


@dataclass(frozen=True)
class Unit:
    object: str
    source: str
    owners: tuple[str, ...]


@dataclass(frozen=True)
class Group:
    module: str
    policy: str


@dataclass
class Scope:
    units: list[Unit]
    groups: dict[str, Group]
    incomplete: set[str]

    def write(self, path):
        with path.open("w") as out:
            print(HEADER, file=out)
            for i, u in enumerate(self.units, 1):
                print("unit", i, u.object, u.source, sep="\t", file=out)
                for symbol in u.owners:
                    g = self.groups[symbol]
                    print("owner", i, symbol, g.module, g.policy, sep="\t", file=out)
            for symbol in sorted(self.incomplete):
                print("incomplete", symbol, sep="\t", file=out)


def read_scope(path):
    lines = path.read_text().splitlines()
    modern = bool(lines and lines[0] == HEADER)
    units, owners, groups = {}, defaultdict(set), {}
    incomplete, unique_paths = set(), set()
    modules = defaultdict(set)

    def number(text):
        if not re.fullmatch(r"[1-9][0-9]{0,4}", text) or int(text) > MAX_ID:
            raise ValueError(f"invalid probe id: {text}")
        return int(text)

    def unit(i, obj, source):
        if (i in units or obj in unique_paths or not build_path(obj, ".o") or
                not (source == "-" and modern or build_path(source, ".c"))):
            raise ValueError(f"invalid or duplicate compilation unit: {i} {obj} {source}")
        units[i] = (obj, source)
        unique_paths.add(obj)

    def owner(i, symbol, module, policy):
        if (not re.fullmatch(SYMBOL, symbol) or policy not in POLICIES or
                not (re.fullmatch(MODULE, module) or module == "-" and (modern or policy != "defer"))):
            raise ValueError(f"invalid option ownership: {symbol} {module} {policy}")
        g = Group(module, policy)
        if symbol in owners[i] or groups.setdefault(symbol, g) != g:
            raise ValueError(f"duplicate or inconsistent owner: {symbol}")
        owners[i].add(symbol)
        if module != "-":
            modules[module.replace("-", "_")].add(symbol)

    for line in lines[1 if modern else 0:]:
        if not modern and (not line or line.startswith("#")):
            continue
        f = line.split("\t")
        if not modern and len(f) == 5:
            i = number(f[0])
            unit(i, str(PurePosixPath(f[4]).with_suffix(".o")), f[4])
            owner(i, *f[1:4])
        elif modern and len(f) == 4 and f[0] == "unit":
            unit(number(f[1]), f[2], f[3])
        elif modern and len(f) == 5 and f[0] == "owner":
            owner(number(f[1]), *f[2:])
        elif modern and len(f) == 2 and f[0] == "incomplete" and re.fullmatch(SYMBOL, f[1]) and f[1] not in incomplete:
            incomplete.add(f[1])
        else:
            raise ValueError(f"invalid scope row: {line}")
    if units.keys() != owners.keys() or max(units, default=0) != len(units) or not (modern or units):
        raise ValueError("expected dense, owned compilation unit IDs from 1")
    shared = set().union(*(s for s in owners.values() if len(s) > 1), *(s for s in modules.values() if len(s) > 1))
    if shared and not modern:
        raise ValueError("ambiguous legacy module")
    for symbol in shared:
        groups[symbol] = Group("-", groups[symbol].policy)
    return Scope([Unit(*units[i], tuple(sorted(owners[i]))) for i in range(1, len(units) + 1)], groups, incomplete)
