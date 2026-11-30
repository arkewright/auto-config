"""Attribute finalized Kbuild targets to direct, literal selection rules."""

import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path


@dataclass
class Attribution:
    owners: dict[str, set[str]]
    gates: dict[tuple[str, str], set[str]]
    gaps: dict[str, set[str]]
    direct_modules: set[tuple[str, str]] = field(default_factory=set)


_SYMBOL = r"CONFIG_[A-Za-z0-9_]+"
_CONFIG = re.compile(rf"\$\(({_SYMBOL})\)|\$\{{({_SYMBOL})\}}")
_LITERAL = re.compile(r"[A-Za-z0-9_+./-]+")
_EXPANSION = re.compile(r"\$\(([A-Za-z0-9_+./-]+)\)|\$\{([A-Za-z0-9_+./-]+)\}")
_ASSIGNMENT = re.compile(r"(.+?)\s*(\+=|::=|:=|\?=|!=|=)\s*(.*)")
_LIST = re.compile(r"([A-Za-z0-9_+./-]+?)-(y|m|objs|\$[({].*)")
_CONDITIONAL = re.compile(r"(ifdef|ifndef|ifeq|ifneq)\b\s*(.*)")
_INCLUDE = re.compile(r"(include|-include|sinclude)\s+(.+)")
_TOP = ("obj-y", "obj-m", "lib-y", "lib-m", "subdir-y", "subdir-m")


def _references(text: str) -> frozenset[str]:
    return frozenset(re.findall(rf"\b{_SYMBOL}\b", text))


def _config_symbol(text: str) -> str | None:
    match = _CONFIG.fullmatch(text)
    return (match[1] or match[2]) if match else None


def _words(text):
    """Split list terms without separating the arguments of opaque expansions."""
    end = []
    start = 0
    for i, char in enumerate(text):
        if char.isspace() and not end:
            if start < i:
                yield text[start:i]
            start = i + 1
        elif end and char == end[-1]:
            end.pop()
        elif char in "({" and (end or (i and text[i - 1] == "$")):
            end.append(")" if char == "(" else "}")
    if start < len(text):
        yield text[start:]


def _path(directory, word):
    if not _LITERAL.fullmatch(word) or word.startswith("/"):
        return None
    path = posixpath.normpath(posixpath.join(directory, word))
    return path if path not in {".", ".."} and not path.startswith("../") else None


@dataclass(frozen=True)
class _Condition:
    kind: str
    arguments: str

    @property
    def symbols(self):
        return _references(self.arguments)

    def test(self, value):
        if self.kind in {"ifdef", "ifndef"}:
            if not re.fullmatch(_SYMBOL, self.arguments):
                return None
            return bool(value(self.arguments)) == (self.kind == "ifdef")
        if self.arguments.startswith("(") and self.arguments.endswith(")"):
            operands = self.arguments[1:-1].split(",")
        else:
            quoted = re.fullmatch(r'''(['"])(.*?)\1\s+(?P<quote>['"])(.*?)(?P=quote)''', self.arguments)
            operands = [quoted[2], quoted[4]] if quoted else []
        if len(operands) != 2:
            return None
        args = []
        for operand in operands:
            operand = operand.strip()
            symbol = _config_symbol(operand)
            if not symbol and "$" in operand:
                return None
            args.append(value(symbol) if symbol else operand)
        return (args[0] == args[1]) == (self.kind == "ifeq")


@dataclass(frozen=True)
class _Rule:
    base: str
    suffix: str
    op: str
    words: tuple[str, ...]
    guards: tuple[tuple[_Condition, bool], ...]


def _read_rules(linux, directory, path, guards=(), stack=()):
    if path in stack or not path.is_file():
        return
    branches = []
    definition = 0
    recipe = False
    text = path.read_text(errors="replace").replace("\\\n", " ")
    for line in text.splitlines():
        if recipe and line.startswith("\t"):
            continue
        line = line.partition("#")[0].strip()
        if not line:
            continue
        if re.match(r"(?:override\s+)?define\b", line):
            definition += 1
        if definition:
            definition -= line == "endef"
            continue
        if test := _CONDITIONAL.fullmatch(line):
            branches.append([(_Condition(*test.groups()), True)])
        elif line == "else" or line.startswith("else "):
            if branches:
                condition, expected = branches[-1][-1]
                branches[-1][-1] = condition, not expected
                if test := _CONDITIONAL.fullmatch(line[4:].strip()):
                    branches[-1].append((_Condition(*test.groups()), True))
        elif line == "endif":
            if branches:
                branches.pop()
        else:
            context = (*guards, *(guard for branch in branches for guard in branch))
            if include := _INCLUDE.fullmatch(line):
                for word in _words(include[2]):
                    name = word.replace("$(src)/", f"{directory}/" if directory else "")
                    name = name.removeprefix("$(srctree)/")
                    if literal := _path("", name):
                        included = linux / literal
                        if not included.is_file() and name == word and directory:
                            included = linux / directory / literal
                        if included.is_file() and included not in (*stack, path):
                            yield from _read_rules(linux, directory, included, context, (*stack, path))
                            continue
                        if include[1] != "include" and not included.is_file():
                            continue
                    # An opaque include can supply or replace a list in this scope.
                    yield _Rule("*", "", "+=", (word,), context)
            elif line.startswith("$(eval "):
                yield _Rule("*", "", "+=", (line,), context)
            elif assignment := _ASSIGNMENT.fullmatch(line.removeprefix("override ")):
                name = assignment[1].strip()
                words = tuple(_words(assignment[3]))
                if slot := _LIST.fullmatch(name):
                    yield _Rule(slot[1], slot[2], assignment[2], words, context)
                elif _LITERAL.fullmatch(name):
                    yield _Rule(name, "", assignment[2], words, context)
                recipe = ":" in name and not _LIST.fullmatch(name)
            else:
                recipe = ":" in line


@dataclass(frozen=True)
class _Term:
    word: str | None
    controls: frozenset[str]
    uncertain: frozenset[str]
    direct: str | None = None
    tentative: bool = False
    expansions: frozenset[str] = frozenset()

    @property
    def symbols(self):
        return self.controls | self.uncertain


def _evaluate(rules, config, change):
    def value(symbol):
        setting = change[1] if change and symbol == change[0] else config.get(symbol, "")
        return "" if setting == "n" else setting

    lists = defaultdict(set)
    history = defaultdict(set)
    defined = set(_TOP)
    for rule in rules:
        controls, uncertain, indirect_refs = set(), set(), set()
        possible = False
        for condition, expected in rule.guards:
            result = condition.test(value)
            if result is None:
                possible = True
                uncertain.update(s for s in condition.symbols if value(s) in {"y", "m"})
                if condition.kind in {"ifdef", "ifndef"} and _LITERAL.fullmatch(condition.arguments):
                    indirect_refs.add(condition.arguments)
                indirect_refs.update(a or b for a, b in _EXPANSION.findall(condition.arguments))
            elif result != expected:
                break
            else:
                for symbol in condition.symbols:
                    if value(symbol) in {"y", "m"} and condition.test(
                        lambda s, disabled=symbol: "" if s == disabled else value(s)
                    ) != expected:
                        controls.add(symbol)
        else:
            direct = _config_symbol(rule.suffix)
            worked = value(direct) if direct else rule.suffix
            if direct and worked in {"y", "m"}:
                controls.add(direct)
            if not rule.suffix:
                names = (rule.base,)
            elif worked in {"y", "m", "objs"}:
                names = (f"{rule.base}-{worked}",)
            elif direct is None and "$" in worked:
                names = tuple(f"{rule.base}-{suffix}" for suffix in ("y", "m", "objs"))
                possible = True
                uncertain.update(s for s in _references(worked) if value(s) in {"y", "m"})
                indirect_refs.update(a or b for a, b in _EXPANSION.findall(worked))
            else:
                continue
            for name in names:
                if rule.op == "?=" and name in defined:
                    continue
                if rule.op not in {"+=", "?="}:
                    if possible:
                        lists[name] = {replace(term, tentative=True, uncertain=term.uncertain | uncertain,
                                               expansions=term.expansions | indirect_refs) for term in lists[name]}
                    else:
                        lists[name].clear()
                if not possible:
                    defined.add(name)
                for word in rule.words if rule.op != "!=" else (f"$(shell {' '.join(rule.words)})",):
                    literal = rule.base != "*" and _LITERAL.fullmatch(word)
                    if not literal and "$" not in word and rule.base != "*":
                        continue
                    refs = (s for s in _references(word) if value(s) in {"y", "m"}) if not literal else ()
                    expansions = (a or b for a, b in _EXPANSION.findall(word)) if not literal else ()
                    term = _Term(word if literal else None, frozenset(controls),
                                 frozenset(uncertain.union(refs)), direct if rule.base == "obj" else None,
                                 possible or not literal, frozenset(indirect_refs.union(expansions)))
                    lists[name].add(term)
                    history[name].add(term)

    def indirect(initial):
        symbols = set()
        pending, seen = list(initial), set()
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                for term in history.get(name, ()):
                    symbols.update(term.symbols)
                    pending.extend(term.expansions - seen)
        return symbols

    # Follow references only for gaps: helpers may be expanded before or after
    # replacement. Neither timing makes an opaque term a selecting rule.
    return {name: {replace(term, uncertain=term.uncertain | indirect(term.expansions))
                   if term.expansions else term for term in terms}
            for name, terms in lists.items()}


@dataclass(frozen=True)
class _Reach:
    symbols: frozenset[str] = frozenset()
    definite: bool = True


@dataclass(frozen=True)
class _Route:
    scope: str
    bucket: str
    term: _Term
    inherited: _Reach

    @property
    def symbols(self):
        return self.term.symbols | self.inherited.symbols

    @property
    def definite(self):
        return self.term.word is not None and not self.term.tentative and self.inherited.definite


class _Attribution:
    def __init__(self, linux, config, members, unresolved):
        self.linux, self.config, self.members, self.unresolved = linux, config, members, unresolved
        self.unresolved_by_dir = defaultdict(set)
        for path in unresolved:
            self.unresolved_by_dir[posixpath.dirname(path)].add(path)
        self.rules = {}
        self.rule_symbols = {}
        self.replacements = {}
        self.lists = {}
        self.parents = {}
        self.output = Attribution({}, {}, defaultdict(set))

    def lists_for(self, scope, change=None):
        if scope not in self.rules:
            path = self.linux / scope / "Kbuild"
            if not path.is_file():
                path = path.with_name("Makefile")
            rules = self.rules[scope] = tuple(_read_rules(self.linux, scope, path))
            self.rule_symbols[scope] = frozenset().union(*(
                _references(rule.suffix + " " + " ".join(rule.words))
                | frozenset().union(*(guard.symbols for guard, _ in rule.guards)) for rule in rules))
            replacements = self.replacements[scope] = defaultdict(set)
            for rule in rules:
                if rule.suffix and rule.op not in {"+=", "?="}:
                    replacements[rule.base].update(symbol for guard, _ in rule.guards for symbol in guard.symbols
                                                   if self.config.get(symbol) in {"y", "m"})
        if change and (change[0] not in self.rule_symbols[scope] or self.config.get(change[0]) == change[1]):
            change = None
        key = scope, change
        if key not in self.lists:
            self.lists[key] = _evaluate(self.rules[scope], self.config, change)
        return self.lists[key]

    @staticmethod
    def scopes(path):
        while (path := posixpath.dirname(path)):
            yield path
        yield ""

    def raw_routes(self, path, change=None, *, directory=False):
        for scope in self.scopes(path):
            lists = self.lists_for(scope, change)
            for bucket in _TOP:
                if directory and bucket.startswith("lib-") or not directory and bucket.startswith("subdir-"):
                    continue
                for term in lists.get(bucket, ()):
                    if term.word is None:
                        if not directory and scope == posixpath.dirname(path):
                            yield scope, bucket, term
                    elif (directory == (bucket.startswith("subdir-") or term.word.endswith("/"))
                          and _path(scope, term.word) == path):
                        yield scope, bucket, term
            if not directory and scope == posixpath.dirname(path):
                for term in lists.get("*", ()):
                    yield scope, "obj-y", term
                    yield scope, "obj-m", term

    def reach(self, directory, change=None):
        if not directory:
            return _Reach()
        key = directory, change
        if key not in self.parents:
            before = tuple(self.raw_routes(directory, directory=True))
            if not before:
                result = self.reach(posixpath.dirname(directory), change)
            else:
                terms = tuple(self.raw_routes(directory, change, directory=True)) if change else before
                possible = [_Route(scope, bucket, term, inherited) for scope, bucket, term in terms
                            if (inherited := self.reach(scope, change)) is not None]
                # An opaque expression in a scope that selects this directory
                # could be an alternate descent, including across y/m buckets.
                for scope in {scope for scope, _, _ in (*before, *terms)}:
                    if (inherited := self.reach(scope, change)) is not None:
                        lists = self.lists_for(scope, change)
                        for bucket in ("obj-y", "obj-m", "subdir-y", "subdir-m", "*"):
                            opaque = [term for term in lists.get(bucket, ()) if term.word is None]
                            possible.extend(_Route(scope, bucket, term, inherited) for term in opaque)
                result = (_Reach(frozenset().union(*(route.symbols for route in possible)),
                                 any(route.definite for route in possible)) if possible else None)
            self.parents[key] = result
        return self.parents[key]

    def routes(self, target, change=None):
        return [_Route(scope, bucket, term, inherited)
                for scope, bucket, term in self.raw_routes(target, change)
                if (inherited := self.reach(scope, change)) is not None]

    def gap(self, symbols, reason):
        for symbol in symbols:
            self.output.gaps[symbol].add(reason)

    def replacement_controls(self, target, *, composite=False):
        # A replacement in the inactive branch can remove an otherwise
        # unconditional item when a currently enabled gate is switched off.
        names = ("obj", "lib", "subdir")
        for scope in self.scopes(target):
            replacements = self.replacements[scope]
            for name in (*names, posixpath.relpath(target, scope or ".")[:-2]) if composite else names:
                yield from replacements.get(name, ())

    def whole_target(self, target, routes):
        symbols = frozenset().union(*(route.symbols for route in routes))
        known = any(route.term.word is not None for route in routes)
        candidates = symbols.union(self.replacement_controls(target))
        owners = {symbol for symbol in candidates if known and not self.routes(target, (symbol, "n"))}
        self.gap(symbols - owners, f"alternate or opaque selection of {target}")
        if owners:
            self.output.owners[target] = owners
        if target in self.unresolved or not self.members[target] or self.members[target] & self.unresolved:
            self.gap(symbols | owners, f"unresolved membership of {target}")
        if not known and (reach := self.reach(posixpath.dirname(target))) is not None:
            self.gap(reach.symbols, f"unknown selection of {target}")
        for symbol in owners:
            if not any(route.term.direct == symbol and route.term.word is not None for route in routes):
                continue
            module_routes = self.routes(target, (symbol, "m"))
            if (any(route.definite for route in module_routes)
                    and all(route.bucket == "obj-m" and route.term.direct == symbol
                            and route.term.word is not None for route in module_routes)):
                self.output.direct_modules.add((target, symbol))
        return owners

    def composite_terms(self, target, routes, change=None):
        # A directory containing the target can select it as a path-valued object.
        # In that case Kbuild uses the composite list in that selecting scope.
        locations = {(route.scope, route.bucket == "obj-m") for route in routes}
        if not locations:
            locations = {(posixpath.dirname(target), True)}
        for scope, modular in locations:
            if modular and any(r.scope == scope and r.bucket == "obj-y" and r.definite for r in routes):
                continue
            base = posixpath.relpath(target, scope or ".")[:-2]
            lists = self.lists_for(scope, change)
            for suffix in ("objs", "y", "m") if modular else ("objs", "y"):
                for term in lists.get(f"{base}-{suffix}", ()):
                    if term.word is None or (path := _path(scope, term.word)) and path.endswith(".o"):
                        yield (None if term.word is None else path), term
            for term in lists.get("*", ()):
                yield None, term

    def members_of(self, target, routes, owners):
        terms = defaultdict(set)
        for path, term in self.composite_terms(target, routes):
            terms[path].add(term)
        for path, entries in terms.items():
            symbols = frozenset().union(*(entry.symbols for entry in entries)) - owners
            if path is None:
                self.gap(symbols, f"opaque member list for {target}")
                scopes = {route.scope for route in routes} | {
                    posixpath.dirname(member) for member in self.members[target] | {target}}
                if any(self.unresolved_by_dir.get(scope) for scope in scopes):
                    self.gap(owners, f"opaque list may contain unresolved members of {target}")
            elif path in self.unresolved:
                self.gap(symbols | owners, f"unresolved member {path} of {target}")
            elif path not in self.members[target]:
                self.gap(symbols, f"unmatched member {path} of {target}")
        replacements = set(self.replacement_controls(target, composite=True)) - owners
        for member in self.members[target]:
            symbols = frozenset().union(*(entry.symbols for entry in terms[member] | terms[None])) - owners
            for symbol in symbols | replacements:
                change = symbol, "n"
                other_routes = self.routes(target, change)
                other_terms = self.composite_terms(target, other_routes, change)
                proven = (terms[member] and member not in self.unresolved and other_routes
                          and any(route.term.word is not None for route in routes)
                          and not any(path is None or path == member for path, _ in other_terms))
                if proven:
                    self.output.gates.setdefault((target, member), set()).add(symbol)
                if proven or symbol in symbols:
                    self.gap({symbol}, f"additional or ambiguous control of {member} in {target}")

    def review_lists(self, scopes, target_dirs, by_member):
        for scope in scopes:
            lists = self.lists_for(scope)
            if self.reach(scope) is None:
                continue
            unmatched = set()
            for bucket in _TOP:
                for term in lists.get(bucket, ()):
                    if term.word is None:
                        self.gap(term.symbols, f"opaque {bucket} list in {scope or '.'}")
                        continue
                    path = _path(scope, term.word)
                    if not path:
                        continue
                    if term.word.endswith("/") or bucket.startswith("subdir-"):
                        if path not in target_dirs:
                            self.gap(term.symbols, f"unmatched directory {path}")
                    elif path.endswith(".o") and path not in self.members:
                        unmatched.add((posixpath.relpath(path, scope or ".")[:-2], bucket == "obj-m"))
                        self.gap(term.symbols, f"unmatched target {path}")
                        for target in by_member.get(path, ()):
                            self.gap(self.output.owners.get(target, ()), f"possible standalone selection of {path}")
                            self.gap(self.output.gates.get((target, path), ()), f"possible standalone selection of {path}")
            for term in lists.get("*", ()):
                self.gap(term.symbols, f"opaque Kbuild rules in {scope or '.'}")
            # A raw composite with no logical target in the manifest might
            # explain an unclassified output, but does not prove membership.
            for base, modular in unmatched:
                for suffix in ("objs", "y", "m") if modular else ("objs", "y"):
                    for term in lists.get(f"{base}-{suffix}", ()):
                        if term.word and (path := _path(scope, term.word)) in self.unresolved:
                            self.gap(term.symbols, f"unresolved member {path}")

    def run(self):
        by_member = defaultdict(set)
        for target, members in self.members.items():
            routes = self.routes(target)
            owners = self.whole_target(target, routes)
            if members != {target}:
                self.members_of(target, routes, owners)
            for member in members:
                by_member[member].add(target)
        for member, targets in by_member.items():
            if len(targets) > 1:
                for target in targets:
                    self.gap(self.output.owners.get(target, ()), f"shared member {member}")
                    self.gap(self.output.gates.get((target, member), ()), f"shared member {member}")
        target_dirs = {scope for target in self.members for scope in self.scopes(target)}
        scopes = target_dirs | {scope for member in by_member.keys() | self.unresolved for scope in self.scopes(member)}
        self.review_lists(scopes, target_dirs, by_member)
        self.output.gaps = dict(self.output.gaps)
        return self.output


def ownership(linux: Path, config: dict[str, str], members: dict[str, set[str]],
              unresolved: set[str]) -> Attribution:
    """Use kernel-relative .o paths and finalized members, never source stems.

    Owners and member gates describe positive evidence; consumers must also check
    gaps before treating a symbol as fully covered. `unresolved` contains actual
    outputs whose logical target or membership was not established by the build.
    """
    return _Attribution(linux, config, members, unresolved).run()
