"""Build-time data for the Clang probe, trace processor and reviewed Kconfig changes."""

import argparse
import base64
import json
import re
import secrets
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

# The host runs Python in isolated mode; import only our installed sibling scripts.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture_manifest import (
    inventory,
    read_gaps,
    read_members,
    write_gaps,
    write_members,
)
from capture_scope import SYMBOL, read_scope

DRIVER = Path(__file__).resolve().parents[1] / "driver"
CAPTURE_CONFIG = {"CONFIG_MODULES": "y", "CONFIG_TRACEPOINTS": "y", "CONFIG_TRIM_UNUSED_KSYMS": "n"}


def config_values(path):
    values = {}
    for line in path.read_text().splitlines():
        on = re.fullmatch(rf"({SYMBOL})=(.*)", line)
        off = re.fullmatch(rf"# ({SYMBOL}) is not set", line)
        if on or off:
            key = (on or off)[1]
            if key in values:
                raise ValueError(f"duplicate {key} in {path}")
            values[key] = on[2] if on else "n"
        elif line and not line.startswith("#"):
            raise ValueError(f"invalid configuration line in {path}: {line!r}")
    return values


def probe_symbol(key):
    # BASIC_MODVERSIONS allows 55 characters plus NUL on 64-bit targets.
    return "kc_" + base64.b32encode(bytes.fromhex(key)).decode("ascii").rstrip("=").lower()


def read_campaign_id(directory):
    value = (directory / "campaign.id").read_bytes()
    if not re.fullmatch(rb"[0-9a-f]{64}\n", value):
        raise ValueError(f"invalid campaign.id in {directory}")
    return value[:-1].decode("ascii")


def compiler_wrapper(linux, objtree, cc, campaign, plugin, units):
    lookup = campaign / "by-object"
    for i, unit in enumerate(units, 1):
        if unit.source == "-":
            continue
        entry = lookup / unit.object
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(f"{i}\t{unit.source}\n")

    def quote(value):
        return shlex.quote(str(value))

    wrapper = campaign / "clang"
    wrapper.write_text(f'''#!/bin/sh
src={quote(linux)}; out={quote(objtree)}; map={quote(lookup)}; cc={quote(cc)}; conf={quote(campaign / 'bridge-config.h')}
input=; object=; next=; compile=
for a do
    case "$next" in output) object=$a; next=; continue ;; skip) next=; continue ;; esac
    case "$a" in
    -o) next=output ;; -c) compile=1 ;;
    -include|-imacros|-MF|-MT|-MQ|-x|-Xclang) next=skip ;;
    *.c) input=$a ;;
    esac
done
case "$input" in '') exec "$cc" "$@" ;; /*) ;; *) input=$(realpath -m -- "$input") ;; esac
if [ "$input" = "$src/init/init_task.c" ]; then
    exec "$cc" "$@" -include "$conf" -include {quote(DRIVER / 'bridge.c')}
fi
case "$compile:$object" in 1:*.o)
    case "$object" in /*) ;; *) object=$PWD/${{object#./}} ;; esac
    case "$object" in "$out/"*) entry=$map/${{object#"$out/"}}
        if [ -f "$entry" ] && read -r id expected < "$entry" && [ "$input" = "$src/$expected" ]; then
            exec "$cc" -include "$conf" -include {quote(DRIVER / 'probe.h')} -fplugin={quote(plugin)} \\
                "-fplugin-arg-kcfgtrace-id=$id" "-fplugin-arg-kcfgtrace-receipt="{quote(campaign / 'receipts')}/"$id" "$@"
        fi ;;
    esac ;;
esac
exec "$cc" "$@"
''')
    wrapper.chmod(0o755)


def prepare(args):
    values = config_values(args.config)
    for symbol, value in CAPTURE_CONFIG.items():
        if values.get(symbol, "n") != value:
            raise ValueError(f"profiling requires {symbol}={value}")
    linux, discovery, obj = args.linux.resolve(), args.discovery.resolve(), args.obj.resolve()
    if discovery == obj or any(config_values(tree / ".config") != values for tree in (discovery, obj)):
        raise ValueError("discovery and profiling require separate object directories with the same effective configuration")
    scope, records, gaps = inventory(linux, discovery, args.ar, values, args.default_policy)
    campaign = args.campaign.resolve()
    campaign.mkdir(parents=True)
    (campaign / "receipts").mkdir()
    shutil.copyfile(args.config, campaign / "baseline.config")
    scope.write(campaign / "scope.tsv")
    write_members(campaign / "membership.tsv", records)
    write_gaps(campaign / "discovery-gaps.tsv", gaps)
    key = secrets.token_hex(32)
    name = probe_symbol(key)
    (campaign / "campaign.id").write_text(key + "\n")
    (campaign / "bridge-config.h").write_text(f'#define KCFG_ID "{key}"\n#define KCFG_COUNT {len(scope.units)}\n'
                                               f'#define KCFG_LINK_NAME "{name}"\n#define KCFG_LINK_SYMBOL {name}\n')
    compiler_wrapper(linux, obj, args.cc, campaign, args.plugin.resolve(), scope.units)


def verified_sites(nm, obj, campaign, units, actual, probe):
    counts = {}
    for i, u in enumerate(units, 1):
        receipt = campaign / "receipts" / str(i)
        if (u.source != "-" and actual.get(u.object) == u.source and (obj / u.object).is_file() and receipt.is_file()):
            sites = int(receipt.read_text())
            if sites > 0:
                counts[u.object] = sites
    paths = list(counts)
    verified = {}
    for start in range(0, len(paths), 128):
        batch = paths[start:start + 128]
        result = subprocess.run([nm, "--undefined-only", "--print-file-name", *batch], cwd=obj,
                                capture_output=True, text=True, check=False)
        if result.returncode:
            raise ValueError(f"cannot read compiled probe references: {result.stderr.strip()}")
        for line in result.stdout.splitlines():
            path, sep, symbols = line.partition(":")
            if sep and path in counts and symbols.split()[-1:] == [probe]:
                verified[path] = counts[path]
    return verified


def coverage(args):
    linux, campaign, obj = args.linux.resolve(), args.campaign, args.obj.resolve()
    scope = read_scope(campaign / "scope.tsv")
    after, records, new_gaps = inventory(linux, obj, args.ar, config_values(obj / ".config"), "auto")
    gaps = read_gaps(campaign / "discovery-gaps.tsv")
    for s, notes in new_gaps.items():
        gaps[s].update(notes)
    for r in sorted(set(read_members(campaign / "membership.tsv")) ^ set(records)):
        for s in r.selectors:
            gaps[s].add(f"membership changed between passes: {r.target} / {r.object}")
    for s, group in scope.groups.items():
        if s not in after.groups or group.module != after.groups[s].module:
            gaps[s].add("module attribution changed between passes")
    write_gaps(campaign / "coverage-gaps.tsv", gaps)
    scope.incomplete = set(gaps)
    scope.write(campaign / "scope.tsv")
    probe = probe_symbol(read_campaign_id(campaign))
    verified = verified_sites(args.nm, obj, campaign, scope.units, {r.object: r.source for r in records}, probe)
    with (campaign / "coverage.tsv").open("w") as counts:
        for i, u in enumerate(scope.units, 1):
            print(i, verified.get(u.object, 0), sep="\t", file=counts)
    release = (obj / "include/config/kernel.release").read_text().strip()
    (campaign / "build.json").write_text(json.dumps({"arch": args.arch, "release": release}, indent=2) + "\n")


def explicit_settings(plan, baseline):
    try:
        rows = (plan / "overrides.tsv").read_text().splitlines()
    except FileNotFoundError:
        return {}
    values = {}
    for row in rows:
        match = re.fullmatch(rf"({SYMBOL})\t([nmy])\t(forced|manual)", row)
        if not match or match[1] in values or baseline.get(match[1], "n") not in {"y", "m", "n"}:
            raise ValueError(f"invalid explicit setting: {row}")
        values[match[1]] = match[2]
    return values


def validate_plan(args):
    campaign, plan = args.campaign, args.plan
    if read_campaign_id(campaign) != read_campaign_id(plan):
        raise ValueError("proposal is for a different capture campaign")
    if json.loads((campaign / "build.json").read_text())["arch"] != args.arch:
        raise ValueError("target architecture changed since capture")
    scope = read_scope(campaign / "scope.tsv")
    baseline = config_values(campaign / "baseline.config")
    sites = {int(i): int(n) for i, n in (row.split("\t") for row in (campaign / "coverage.tsv").read_text().splitlines())}
    incomplete = scope.incomplete | {"CONFIG_MODULES"}
    for i, u in enumerate(scope.units, 1):
        if u.source == "-" or sites.get(i, 0) <= 0:
            incomplete.update(u.owners)
    overrides = explicit_settings(plan, baseline)
    modules_enabled = overrides.get("CONFIG_MODULES", baseline.get("CONFIG_MODULES")) == "y"
    removable = {s for s, g in scope.groups.items() if s not in incomplete and g.policy in {"auto", "drop"}}
    deferrable = {s: g.module for s, g in scope.groups.items() if modules_enabled and g.module != "-"
                  and s not in incomplete and g.policy in {"auto", "defer"}}
    changes = {}
    for row in (plan / "changes.tsv").read_text().splitlines():
        match = re.fullmatch(rf"({SYMBOL})\t([nmy])\t([nmy])", row)
        if not match:
            raise ValueError(f"invalid configuration change: {row}")
        key, old, new = match.groups()
        if key in overrides:
            authorized = overrides[key] == new
        else:
            authorized = ((key in removable and old in {"y", "m"} and new == "n") or
                          (key in deferrable and old == "y" and new == "m"))
        if key in changes or old == new or baseline.get(key, "n") != old or not authorized:
            raise ValueError(f"unauthorized configuration change: {row}")
        changes[key] = new
    planned = baseline | changes
    for key, value in overrides.items():
        if planned.get(key, "n") != value:
            raise ValueError(f"explicit setting missing from reviewed changes: {key}={value}")
    eligible = {module: symbol for symbol, module in deferrable.items()
                if symbol not in overrides and planned.get(symbol) == "m"}
    converted = {module for module, symbol in eligible.items() if baseline.get(symbol) == "y"}
    late = (plan / "modules-load.late").read_text().splitlines()
    if len(late) != len(set(late)) or not converted <= set(late) <= eligible.keys():
        raise ValueError("invalid deferred-module list")


def effective_late(args):
    late = (args.plan / "modules-load.late").read_text().splitlines()
    if not late:
        return
    values = config_values(args.config)
    if values.get("CONFIG_MODULES") == "y":
        scope = read_scope(args.campaign / "scope.tsv")
        modular = {group.module for symbol, group in scope.groups.items() if values.get(symbol) == "m"}
        for name in late:
            if name in modular:
                print(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--linux", required=True, type=Path)
    common.add_argument("--campaign", required=True, type=Path)
    start = sub.add_parser("prepare", parents=[common])
    start.add_argument("--config", required=True, type=Path)
    start.add_argument("--discovery", required=True, type=Path)
    start.add_argument("--obj", required=True, type=Path)
    start.add_argument("--ar", required=True)
    start.add_argument("--cc", required=True)
    start.add_argument("--plugin", required=True, type=Path)
    start.add_argument("--default-policy", choices=("auto", "keep", "drop"), default="auto")
    finish = sub.add_parser("coverage", parents=[common])
    finish.add_argument("--obj", required=True, type=Path)
    finish.add_argument("--ar", required=True)
    finish.add_argument("--nm", required=True)
    finish.add_argument("--arch", required=True)
    review = sub.add_parser("validate-plan", parents=[common])
    review.add_argument("--plan", required=True, type=Path)
    review.add_argument("--arch", required=True)
    late = sub.add_parser("effective-late")
    late.add_argument("--campaign", required=True, type=Path)
    late.add_argument("--plan", required=True, type=Path)
    late.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    {"prepare": prepare, "coverage": coverage, "validate-plan": validate_plan, "effective-late": effective_late}[args.action](args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"capture: {exc}")
