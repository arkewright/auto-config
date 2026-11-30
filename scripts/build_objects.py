"""Recover active translation units from a completed Kbuild output tree."""

import os
import re
import shlex
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from sys import intern


@dataclass
class BuildObjects:
    """Final input membership and per-input rebuild cues, not symbol owners."""

    sources: dict[str, str | None]
    members: dict[str, set[str]]
    modules: set[str]
    unresolved: set[str]
    references: dict[str, set[str]]


_FIXDEP = re.compile(r"\$\(wildcard[ \t]+(?:\./)?include/config/([a-zA-Z0-9_/]+)(\.h)?\)")
_ASSIGNMENT_END = re.compile(r"\n(?<!\\\n)")
_SHELL_WORD = re.compile(r"""(?:[^\s'"\\;&|<>]+|'[^']*'|"(?:[^"\\]|\\.)*"|\\.)+|[;&|<>]""")
_LEGACY_SYMBOL = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.$]*")


def _relative(root: Path, value: str) -> str | None:
    value = os.path.normpath(value)
    if os.path.isabs(value):
        value = os.path.relpath(value, root)
    if value in {".", ".."} or value.startswith("../"):
        return None
    return value


def _required_path(obj: Path, value: str, suffix: str, record: str) -> str:
    path = _relative(obj, value)
    if not path or not path.endswith(suffix):
        raise ValueError(f"invalid {suffix} input {value!r} in {record}")
    return path


def _lines(path: Path):
    with path.open(encoding="utf-8", errors="surrogateescape") as stream:
        yield from stream


def _records(obj: Path, target: str, *, dependencies: bool = False):
    path = obj / target
    try:
        with path.with_name(f".{path.name}.cmd").open(encoding="utf-8", errors="surrogateescape") as stream:
            for line in stream:
                if not line.startswith(("savedcmd_", "cmd_", "source_", "deps_")):
                    continue
                key, sep, value = line.partition(":=")
                kind, _, name = key.partition("_")
                name = name.strip()
                if not sep or (name != target and _relative(obj, name) != target):
                    continue
                value = value.strip()
                if kind in {"savedcmd", "cmd"}:
                    yield "command", value.replace("$(pound)", "#").replace("$$", "$")
                    if not dependencies:
                        break
                elif kind == "source":
                    yield kind, value
                elif kind == "deps":
                    if value.endswith("\\"):
                        rest = stream.read()
                        end = _ASSIGNMENT_END.search(rest)
                        value += "\n" + (rest[:end.start()] if end else rest)
                    yield "deps", value
                    break
    except FileNotFoundError:
        pass


def _command_words(command: str):
    # Only the first simple command. Kernel recipes append tools such as objtool
    # after a semicolon; their flags and inputs are unrelated to compilation.
    for match in _SHELL_WORD.finditer(command):
        word = match[0]
        if word in ";&|<>":
            break
        if any(char in word for char in "'\"\\"):
            yield shlex.split(word, comments=False)[0]
        else:
            yield word


def _link_inputs(obj: Path, target: str) -> list[str]:
    command = next((value for kind, value in _records(obj, target) if kind == "command"), "")
    words = list(_command_words(command))
    if "-o" not in words:
        return []
    output = words.index("-o")
    if output + 1 == len(words) or _relative(obj, words[output + 1]) != target:
        return []
    args = words[1:output] + words[output + 2:]
    args = [part for arg in args for part in (arg[4:].split(",") if arg.startswith("-Wl,") else [arg])]
    inputs = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in {"-m", "-z", "-T", "--script", "-Map", "--Map", "-L", "--library-path", "--defsym"}:
            skip = True
        elif arg.startswith(("@", "$", "-l", "--library=")):
            raise ValueError(f"cannot enumerate link input {arg!r} for {target}")
        elif not arg.startswith("-") and arg.endswith((".a", ".o")):
            inputs.append(arg)
    return inputs


def _builtin_objects(obj: Path, ar: str) -> set[str]:
    inputs = []
    for target in ("vmlinux", "vmlinux.unstripped", "vmlinux.o"):
        candidates = _link_inputs(obj, target)
        if any(p.endswith(".a") or _relative(obj, p) == "vmlinux.o" for p in candidates):
            inputs = candidates
            break
    if not inputs:
        raise ValueError(f"missing final archive inputs in vmlinux link records under {obj}")
    if any(_relative(obj, p) == "vmlinux.o" for p in inputs):
        intermediate = _link_inputs(obj, "vmlinux.o")
        if not any(p.endswith(".a") for p in intermediate):
            raise ValueError(f"missing archive inputs for {obj / 'vmlinux.o'}")
        inputs = [p for p in inputs if _relative(obj, p) != "vmlinux.o"] + intermediate

    objects = set()
    archives = set()
    pending = [(value, "vmlinux link") for value in inputs]
    while pending:
        value, record = pending.pop()
        if value.endswith(".o"):
            objects.add(_required_path(obj, value, ".o", record))
        else:
            archive = _required_path(obj, value, ".a", record)
            if archive in archives:
                continue
            archives.add(archive)
            try:
                with (obj / archive).open("rb") as stream:
                    if stream.read(8) != b"!<thin>\n":
                        # Regular archives may discard the member's original path.
                        raise ValueError(f"cannot prove object paths in non-thin archive {obj / archive}")
                listing = subprocess.check_output([ar, "t", archive], cwd=obj, stderr=subprocess.PIPE,
                                                  encoding="utf-8", errors="surrogateescape")
            except (OSError, subprocess.CalledProcessError) as exc:
                raise ValueError(f"cannot list linked archive {obj / archive}: {exc}") from exc
            pending.extend((value, archive) for value in listing.splitlines())
    if not objects:
        raise ValueError(f"no built-in objects in final archive inputs under {obj}")
    return objects


def _module_members(obj: Path) -> dict[str, set[str]]:
    # CONFIG_MODULES=n does not produce modules.order; ignore a leftover copy.
    config = obj / ".config"
    if config.is_file() and any(line.rstrip() in {"# CONFIG_MODULES is not set", "CONFIG_MODULES=n"}
                                for line in _lines(config)):
        effective = obj / "include/config/auto.conf"
        if effective.is_file() and any(line.rstrip() == "CONFIG_MODULES=y" for line in _lines(effective)):
            raise ValueError(f"inconsistent module configuration under {obj}")
        return {}

    order = obj / "modules.order"
    members = {}
    try:
        for row in _lines(order):
            entry = row.strip()
            if not entry:
                continue
            legacy = entry.endswith(".ko")
            target = _required_path(obj, entry[:-3] + ".o" if legacy else entry, ".o", str(order))
            if target in members:
                continue
            manifest = obj / (target[:-2] + ".mod")
            rows = [row.split() for row in _lines(manifest) if row.strip()]
            # Older .ko orders paired with a first line of objects followed by
            # an optional line of undefined symbol names (TRIM_UNUSED_KSYMS).
            if legacy and len(rows) == 2 and all(_LEGACY_SYMBOL.fullmatch(word) for word in rows[1]) and not any(
                word.endswith(".o") for word in rows[1]
            ):
                rows.pop()
            if not rows:
                raise ValueError(f"empty module membership in {manifest}")
            members[target] = {_required_path(obj, word, ".o", str(manifest)) for row in rows for word in row}
    except OSError as exc:
        raise ValueError(f"cannot read module membership: {exc}") from exc
    return members


def _compile_input(obj: Path, target: str, command: str) -> tuple[str | None, list[str]]:
    if " -c " not in command:
        return None, []
    flags = []
    tail = []
    compiling = language_next = False
    language = None
    for word in _command_words(command):
        if language_next:
            language = word
        language_next = word == "-x"
        if word == "-c":
            compiling = True
        if compiling:
            tail.append(word)
        if word.startswith("-DKBUILD_MODFILE="):
            flags.append(word.partition("=")[2].strip('"'))
    if "-o" in tail:
        i = tail.index("-o")
        if i + 1 < len(tail) and _relative(obj, tail[i + 1]) == target:
            inputs = tail[1:i] + tail[i + 2:]
            if len(inputs) == 1:
                return inputs[0] if language in {None, "none", "c"} else None, flags
    return None, []


def _source(linux: Path, obj: Path, target: str, claimed: str) -> str | None:
    path = Path(os.path.normpath(obj / claimed))
    if path.suffix != ".c" or not path.is_relative_to(linux) or (obj != linux and path.is_relative_to(obj)):
        return None
    if not path.is_file() or not (obj / target).is_file():
        return None
    resolved = path.resolve()
    if not resolved.is_relative_to(linux) or (obj != linux and resolved.is_relative_to(obj)):
        return None
    rel = path.relative_to(linux)
    real_rel = resolved.relative_to(linux)
    if any(p.is_relative_to("include/generated") or p.name.endswith((".mod.c", ".asn1.c", ".tab.c", ".lex.c"))
           for p in (rel, real_rel)):
        return None
    # An in-tree build can generate a C file next to checked-in sources.
    if obj == linux and next(_records(linux, real_rel.as_posix()), None) is not None:
        return None
    return rel.as_posix()


def _object_record(linux: Path, obj: Path, target: str) -> tuple[str | None, set[str], set[str]]:
    command = source = None
    references = set()
    for kind, value in _records(obj, target, dependencies=True):
        if kind == "command":
            command = value
        elif kind == "source":
            source = value
        elif kind == "deps":
            references = {intern("CONFIG_" + (name.upper().replace("/", "_") if header else name))
                          for name, header in _FIXDEP.findall(value) if header or "/" not in name}
    if not command:
        return None, set(), references
    operand, flags = _compile_input(obj, target, command)
    owners = set()
    if flags:
        # KBUILD_MODNAME folds hyphens and may name multiple modules. Only
        # KBUILD_MODFILE can identify cross-object ownership by path.
        for name in flags[-1].split():
            if "/" not in name and "/" in target:
                continue
            if path := _relative(obj, name + ".o"):
                owners.add(path)
    if len(owners) == 1:
        owner = next(iter(owners))
        if owner != target and os.path.basename(owner) == os.path.basename(target):
            # A default MODFILE for a nested standalone object can use the
            # Kbuild directory instead of the object's actual directory.
            owners.clear()
    if operand and (source is None or os.path.normpath(obj / source) == os.path.normpath(obj / operand)):
        return _source(linux, obj, target, operand), owners, references
    return None, owners, references


def inspect_build(linux: Path, obj: Path, ar: str) -> BuildObjects:
    """Read final Kbuild inputs, or raise ValueError if roots cannot be enumerated."""
    linux, obj = linux.resolve(), obj.resolve()
    if not linux.is_dir():
        raise ValueError(f"missing kernel source tree {linux}")
    builtin = _builtin_objects(obj, ar)
    members = defaultdict(set, _module_members(obj))
    modules = set(members)
    actual = builtin.union(*members.values())
    sources = {}
    references = {}
    unresolved = set()
    for target in actual:
        source, owners, cues = _object_record(linux, obj, target)
        sources[target] = source
        references[target] = cues
        if target in builtin:
            owners.difference_update(modules)
            if not owners:
                unresolved.add(target)
                owners.add(target)
            for owner in owners:
                members[owner].add(target)
    return BuildObjects(sources, dict(members), modules, unresolved, references)
