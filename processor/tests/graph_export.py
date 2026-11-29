"""Compare the shipped exporter + processor with the target kernel's conf --olddefconfig.

Run: uv run --no-project python -I processor/tests/graph_export.py KCFG_PLAN PATH_TO_CONF
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

EXPORTER = Path(__file__).resolve().parents[2] / "scripts/export_graph.py"
KCONFIG = '''mainmenu "Dependency fixture"
config MODULES
	bool "Module support"
	modules
config LEFT
	tristate "Left"
config RIGHT
	tristate "Right"
config USED
	tristate "Used"
	depends on LEFT || RIGHT
config CONDITION
	bool "Exercise conditional rules"
config CONDITIONAL_DEP
	bool "Conditional dependent"
	depends on LEFT if CONDITION
config BOOL_ON_M
	bool "Boolean on a module"
	depends on RIGHT
config SYSFB_SIMPLEFB
	bool "System framebuffer"
	select SYSFB
	imply ARCH_HELPER
config SYSFB
	bool
	select BOOT_VESA_SUPPORT
	select SCREEN_INFO
config SCREEN_INFO
	bool
config ARCH_HELPER
	default n
source "Kconfig.$(ARCH)"
config SELECTOR
	tristate "Conditional selector"
	select SELECTED if CONDITION
	imply WEAK
config SELECTED
	bool "Selected Boolean"
config WEAK
	bool "Implied Boolean"
config HINT
	bool "Suggest a helper"
	imply HELPER
config SHOW_HELPER
	bool "Expose helper in the menu"
config HELPER
	tristate "Optional helper" if SHOW_HELPER
	depends on RIGHT
config PRIVATE_DEFAULT
	bool
	default y
config PROMPT_DEFAULT
	bool "Editable when helper is hidden" if !SHOW_HELPER
	default y
config SCALAR
	string "Scalar"
	default "board name"
config MATCH
	bool "Matches recorded scalar"
	depends on SCALAR = "board name"
config NUMBER
	int "Numeric bound"
	default 1
config MIXED
	bool "Mixed scalar/switch comparison"
	depends on NUMBER >= RIGHT
config SIGNED_LIMIT
	int
	default -1
config UNSIGNED_LIMIT
	hex
	default 0xffffffffffffffff
config LIMITS_DIFFER
	bool "Signed/hex comparison"
	depends on SIGNED_LIMIT != UNSIGNED_LIMIT
config HAS_SIZE
	bool "Has buffer sizing"
config BUFFER_SIZE
	int "Buffer size"
	default 42
	depends on HAS_SIZE
choice
	prompt "Transport"
config FIRST
	bool "First"
config SECOND
	bool "Second" if CONDITION
endchoice
'''
BASE = '''CONFIG_MODULES=y
CONFIG_LEFT=y
CONFIG_RIGHT=m
CONFIG_USED=y
CONFIG_CONDITION=y
CONFIG_CONDITIONAL_DEP=y
CONFIG_BOOL_ON_M=y
CONFIG_SYSFB_SIMPLEFB=y
CONFIG_SELECTOR=m
CONFIG_SELECTED=y
# CONFIG_WEAK is not set
CONFIG_SHOW_HELPER=y
# CONFIG_HELPER is not set
CONFIG_MATCH=y
CONFIG_HAS_SIZE=y
CONFIG_FIRST=y
# CONFIG_SECOND is not set
'''
CASES = [
    ({}, True),
    ({"LEFT": "n", "RIGHT": "y", "CONDITIONAL_DEP": "n"}, True),
    ({"LEFT": "n", "RIGHT": "n", "CONDITIONAL_DEP": "n", "BOOL_ON_M": "n"}, False),
    ({"LEFT": "n", "RIGHT": "m", "CONDITIONAL_DEP": "n"}, False),  # USED=y exceeds the m upper bound.
    ({"LEFT": "n", "RIGHT": "y", "CONDITION": "n", "SELECTED": "n"}, True),
    ({"SELECTED": "n"}, False),  # An m selector with a Boolean target forces it to y.
    ({"FIRST": "n"}, False),
    ({"SECOND": "y"}, False),
    ({"FIRST": "n", "SECOND": "y"}, True),
    ({"FIRST": "n", "SECOND": "y", "CONDITION": "n"}, False),
    ({"RIGHT": "y", "MODULES": "n", "SELECTOR": "y"}, True),
    ({"MODULES": "n"}, False),
    ({"MIXED": "y"}, True),
    ({"RIGHT": "y", "MIXED": "y"}, False),
    ({"LIMITS_DIFFER": "y"}, False),
    ({"HAS_SIZE": "n"}, False),  # Native Kconfig also removes the recorded BUFFER_SIZE assignment.
    ({"HINT": "y", "SHOW_HELPER": "n", "HELPER": "n"}, False),
    ({"HINT": "y", "SHOW_HELPER": "n", "HELPER": "m"}, True),  # Hidden imply capped by RIGHT=m.
    ({"HINT": "y", "SHOW_HELPER": "y", "HELPER": "n"}, True),  # Visible target honors its own n.
    ({"HINT": "y", "SHOW_HELPER": "n", "RIGHT": "n", "BOOL_ON_M": "n"}, True),
]


def values(config):
    out = {}
    for row in config.splitlines():
        if active := re.fullmatch(r"(CONFIG_\w+)=(.*)", row):
            out[active[1]] = active[2]
        elif off := re.fullmatch(r"# (CONFIG_\w+) is not set", row):
            out[off[1]] = "n"
    return out


def compare_arch(program, native, arch, cases):
    with tempfile.TemporaryDirectory(prefix="kcfg-graph-test-") as tmp:
        root = Path(tmp)
        (root / "Kconfig").write_text(KCONFIG)
        (root / "Kconfig.x86_64").write_text("config BOOT_VESA_SUPPORT\n\tbool\nconfig ARCH_HELPER\n\tbool\n")
        (root / "Kconfig.riscv").write_text("")

        def normalize(path):
            subprocess.run([native, "--olddefconfig", root / "Kconfig"], cwd=root, check=True, capture_output=True,
                           env={**os.environ, "ARCH": arch, "KCONFIG_CONFIG": str(path)})
            return values(path.read_text())

        campaign = root / "capture"
        campaign.mkdir()
        ident = "aa" * 32
        (campaign / "campaign.id").write_text(ident + "\n")
        (campaign / "scope.tsv").write_text("1\tCONFIG_USED\tused\tdrop\tdrivers/used.c\n"
                                            "2\tCONFIG_PRIVATE_DEFAULT\t-\tauto\tdrivers/private.c\n"
                                            "3\tCONFIG_PROMPT_DEFAULT\t-\tauto\tdrivers/prompt.c\n")
        (campaign / "coverage.tsv").write_text("1\t1\n2\t1\n3\t1\n")
        trace = root / "trace.tsv"
        trace.write_text(f"KCFG-TRACE\t1\t{ident}\n1\t0\t1\t0\n2\t0\t0\t0\n3\t0\t0\t0\nEND\t3\n")
        baseline = campaign / "baseline.config"
        baseline.write_text(BASE)
        original = normalize(baseline)
        if original["CONFIG_SYSFB"] != "y" or original["CONFIG_SCREEN_INFO"] != "y":
            raise AssertionError(f"{arch}: framebuffer selection is inactive")
        for target in ("CONFIG_BOOT_VESA_SUPPORT", "CONFIG_ARCH_HELPER"):
            if original.get(target) != ("y" if arch == "x86_64" else None):
                raise AssertionError(f"{arch}: unexpected native value for {target}")
        graph = campaign / "dependencies.tsv"
        subprocess.run(["uv", "run", "--script", EXPORTER, "--linux", root, "--config", baseline,
                        "--arch", arch, "--output", graph], check=True)
        force = root / "opinion"
        for index, (changes, valid) in enumerate(cases):
            opinions = {"CONFIG_" + key: value for key, value in changes.items()}
            force.write_text("".join(f"{key}={val}\n" for key, val in opinions.items()))
            planned = root / f"plan-{index}"
            process = subprocess.run([program, campaign, trace, planned, "--force", force, "--batch"],
                                     check=False, capture_output=True, text=True)
            wanted = original | opinions
            request = root / "native.config"
            request.write_text("".join(f"{key}={val}\n" for key, val in wanted.items()))
            actual = normalize(request)
            stable = all(wanted.get(k, "n") == actual.get(k, "n") for k in wanted.keys() | actual.keys())
            if stable != valid or (process.returncode == 0) != stable:
                raise AssertionError(f"{changes}: native stable={stable}, planner={process.returncode}: {process.stderr}")
            if stable and values((planned / "requested.config").read_text()) != wanted:
                raise AssertionError(f"plan failed to honor {changes}")
            if not stable and (planned.exists() or "cannot apply" not in process.stderr):
                raise AssertionError(f"wrong conflict diagnostic for {changes}: {process.stderr}")
        # An explicit edit to a hidden default passes graph review, but native conf restores it.
        # The optional check must normalize the current request, not the capture or a previous candidate.
        (root / "Makefile").write_text('olddefconfig:\n'
                                      '\t@cd "$(O)" && srctree="$(CURDIR)" "$(CONF)" --olddefconfig "$(CURDIR)/Kconfig"\n')
        context = ["--kbuild", "-s", "-C", root, f"ARCH={arch}", f"CONF={native}"]
        base_args = [program, campaign, trace]
        annotated = baseline.read_bytes() + b"# Keep this board note in the request.\n"
        baseline.write_bytes(annotated)
        matched = root / "checked-match"
        subprocess.run([*base_args, matched, "--batch", "--check-normalization", *context], check=True)
        if (matched / "requested.config").read_bytes() != annotated:
            raise AssertionError("the native preview replaced the request on a semantic match")
        force.write_text("CONFIG_PRIVATE_DEFAULT=n\n")
        unchecked = root / "unchecked-edit"
        subprocess.run([*base_args, unchecked, "--batch", "--force", force, *context], check=True)
        if values((unchecked / "requested.config").read_text())["CONFIG_PRIVATE_DEFAULT"] != "n":
            raise AssertionError("unchecked application normalized the user's request")
        refused = root / "checked-edit"
        proc = subprocess.run([*base_args, refused, "--force", force, "--check-normalization", "--batch", *context],
                              check=False, capture_output=True, text=True)
        if not proc.returncode or refused.exists() or "CONFIG_PRIVATE_DEFAULT: n -> y" not in proc.stderr:
            raise AssertionError(f"optional native check did not expose the hidden default: {proc.stderr}")
        if baseline.read_bytes() != annotated:
            raise AssertionError("the native preview modified the capture")
        print(f"{arch}: {len(cases)} graph decisions and optional pre-apply comparison matched native olddefconfig")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    program, native = (Path(arg).resolve() for arg in sys.argv[1:])
    off = {"SYSFB_SIMPLEFB": "n", "SYSFB": "n", "SCREEN_INFO": "n"}
    compare_arch(program, native, "x86_64", [
        *CASES,
        ({"SCREEN_INFO": "n"}, False),
        ({"BOOT_VESA_SUPPORT": "n"}, False),
        ({"ARCH_HELPER": "n"}, False),
        (off | {"BOOT_VESA_SUPPORT": "n", "ARCH_HELPER": "n"}, True),
    ])
    compare_arch(program, native, "riscv", [({}, True), ({"SCREEN_INFO": "n"}, False), (off, True)])
