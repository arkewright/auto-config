"""Exercise the shipped executable, including failure-before-publication cases."""

import concurrent.futures
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

PROGRAM = Path(sys.argv.pop(1)).resolve()
INTERACTIVE = "--tmux" in sys.argv
if INTERACTIVE:
    sys.argv.remove("--tmux")

BASELINE = (
    '# Built by Kconfig\nCONFIG_MODULES=y\nCONFIG_UNMAPPED="quotes and spaces"\n'
    "CONFIG_USED=y\nCONFIG_IDLE=y\nCONFIG_ROOT=m\nCONFIG_LATE=y\nCONFIG_PARTIAL=y\n"
    "CONFIG_ALWAYS=y\nCONFIG_NUM=14\nCONFIG_ALREADY=m\n# CONFIG_OFF is not set\n"
    "CONFIG_NO_MODULE=y\nCONFIG_UNRELATED=y"
)
ROWS = [
    ("USED", "used", "drop", "fs/used/one.c"),
    ("USED", "used", "drop", "fs/used/two.c"),
    ("IDLE", "idle", "drop", "drivers/idle.c"),
    ("ROOT", "root", "defer", "fs/root.c"),
    ("LATE", "late-io", "defer", "drivers/late.c"),
    ("PARTIAL", "partial", "drop", "fs/p1.c"),
    ("PARTIAL", "partial", "drop", "fs/p2.c"),
    ("ALWAYS", "-", "keep", "drivers/always.c"),
    ("NUM", "-", "drop", "drivers/number.c"),
    ("ABSENT", "-", "drop", "drivers/missing.c"),
    ("ALREADY", "already", "defer", "drivers/already.c"),
    ("OFF", "-", "drop", "drivers/off.c"),
    ("NO_MODULE", "-", "defer", "drivers/builtin.c"),
    ("MODULES", "-", "drop", "kernel/module/example.c"),
]
SWITCHES = {
    "MODULES": "bool", "USED": "tristate", "IDLE": "bool", "ROOT": "tristate",
    "LATE": "tristate", "PARTIAL": "bool", "ALWAYS": "bool", "ALREADY": "tristate",
    "OFF": "bool", "NO_MODULE": "tristate", "UNRELATED": "bool", "ABSENT": "bool",
}
GRAPH = "KCFG-GRAPH\t1\nmodules\tCONFIG_MODULES\n" + "".join(
    f"symbol\tCONFIG_{name}\t{kind}\n" for name, kind in SWITCHES.items()
)
HITS = {1: "0\t0\t1", 2: "0\t1\t0", 3: "0\t0\t1", 4: "1\t0\t0", 5: "0\t1\t0"}
CAMPAIGN_ID = "0123456789abcdef" * 4
OTHER_CAMPAIGN_ID = "d" * 64


def trace_for(campaign_id, hits):
    records = [f"KCFG-TRACE\t1\t{campaign_id}"]
    for i in range(len(ROWS), 0, -1):  # The wire format does not require row order.
        records.append(str(i) + "\t" + hits.get(i, "0\t0\t0"))
    return "\n".join([*records, f"END\t{len(ROWS)}", ""])


class Terminal:
    def __init__(self, case, *options):
        directory = Path(os.environ.get("CLAUDE_TMUX_SOCKET_DIR", "/tmp/claude-tmux-sockets"))
        directory.mkdir(exist_ok=True, parents=True)
        tmp = tempfile.TemporaryDirectory(prefix="kcfg-plan-", dir=directory)
        case.addCleanup(tmp.cleanup)
        self.tmux = ["tmux", "-S", str(Path(tmp.name) / "test.sock"), "-f", "/dev/null"]
        self.program = [PROGRAM, case.campaign, case.trace, case.output, *options]
        case.addCleanup(self.run, "kill-server", check=False)

    def run(self, *args, check=True):
        return subprocess.run([*self.tmux, *args], check=check, timeout=5, capture_output=True, text=True)

    def launch(self, title="Kernel configuration editor"):
        self.run("new-session", "-d", "-s", "review", "-x", "110", "-y", "32", *self.program)
        self.shown(title)

    def screen(self):
        return self.run("capture-pane", "-p", "-t", "review", check=False)

    def wait(self, predicate, expected="editor response"):
        deadline = time.monotonic() + 6
        while not (value := predicate()):
            if time.monotonic() >= deadline:
                screen = self.screen()
                raise AssertionError(f"Timed out waiting for {expected}; last screen:\n{screen.stdout or screen.stderr}")
            time.sleep(0.03)
        return value

    def shown(self, text):
        self.wait(lambda: text in self.screen().stdout, repr(text))

    def hidden(self, text):
        self.wait(lambda: (pane := self.screen()).returncode == 0 and text not in pane.stdout, f"{text!r} to close")

    def cell(self, pattern, *, below=None):
        pattern = re.compile(pattern, re.IGNORECASE)

        def locate():
            lines = self.screen().stdout.splitlines()
            start = max((i for i, s in enumerate(lines, 1) if below in s), default=len(lines)) if below else 0
            for y, line in enumerate(lines[start:], start + 1):
                if match := pattern.search(line):
                    prefix = line[:match.start() + len(match[0]) // 2]
                    x = sum(2 if unicodedata.east_asian_width(c) in {"W", "F"} else 1
                            for c in prefix if not unicodedata.combining(c))
                    return x + 1, y
            return None
        return self.wait(locate, f"visible control matching {pattern.pattern!r}")

    def send(self, *keys):
        self.run("send-keys", "-t", "review", *keys)

    def mouse(self, code, cell, *, release=False):
        # Feed the bytes a mouse-reporting terminal sends, not a synthetic application event.
        x, y = cell
        self.run("send-keys", "-t", "review", "-l", f"\x1b[<{code};{x};{y}{'m' if release else 'M'}")

    def click_at(self, cell):
        self.mouse(0, cell)
        self.mouse(0, cell, release=True)

    def click(self, label, *, below=None):
        self.click_at(self.cell(rf"\b{re.escape(label)}\b", below=below))

    def resize(self, width, height):
        self.run("resize-window", "-t", "review", "-x", str(width), "-y", str(height))
        self.wait(lambda: max((len(s) for s in self.screen().stdout.splitlines()), default=0) <= width)


class Contract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="kcfg-contract-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.campaign = self.root / "campaign"
        self.campaign.mkdir()
        self.output = self.root / "proposal"
        self.trace = self.root / "trace"
        self.scope = "# ID, symbol, module, policy, source\n\n" + "".join(
            f"{i}\tCONFIG_{symbol}\t{module}\t{policy}\t{source}\n"
            for i, (symbol, module, policy, source) in enumerate(ROWS, 1)
        )
        self.coverage = "".join(f"{i}\t2\n" for i in range(1, len(ROWS) + 1) if i != 7)
        for name, data in {
            "baseline.config": BASELINE,
            "scope.tsv": self.scope,
            "coverage.tsv": self.coverage,
            "campaign.id": CAMPAIGN_ID + "\n",
            "dependencies.tsv": GRAPH,
        }.items():
            (self.campaign / name).write_text(data)
        self.trace.write_text(trace_for(CAMPAIGN_ID, HITS))

    def plan(self, *extra, output=None, batch=True):
        flags = ["--batch"] if batch else []
        return subprocess.run(
            [PROGRAM, self.campaign, self.trace, output or self.output, *flags, *extra],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
            stdin=subprocess.DEVNULL,
        )

    def ok(self, *extra):
        proc = self.plan(*extra)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def refused(self, *extra, diagnostic=None):
        proc = self.plan(*extra)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue(proc.stderr)
        if diagnostic is not None:
            self.assertIn(diagnostic, proc.stderr)
        self.assertFalse(os.path.lexists(self.output))
        self.assertEqual(list(self.root.glob(".kcfg-plan-*")), [])

    def result(self, name):
        return (self.output / name).read_text()

    def test_candidate(self):
        self.ok()
        expected = BASELINE.replace(
            "CONFIG_IDLE=y", "# CONFIG_IDLE is not set"
        ).replace("CONFIG_LATE=y", "CONFIG_LATE=m")
        self.assertEqual(self.result("requested.config"), expected)
        self.assertEqual(
            self.result("changes.tsv"), "CONFIG_IDLE\ty\tn\nCONFIG_LATE\ty\tm\n"
        )
        self.assertEqual(self.result("modules-load.late"), "already\nlate-io\n")
        self.assertEqual(self.result("campaign.id"), CAMPAIGN_ID + "\n")
        self.assertIn("CONFIG_IDLE\ty\tn\t0\t0\t1\t1\t1\t", self.result("report.tsv"))
        self.assertIn(
            "CONFIG_PARTIAL\ty\ty\t0\t0\t0\t1\t2\tincomplete", self.result("report.tsv")
        )

    def automatic_inventory(self):
        scope = self.scope
        for policy in ("keep", "drop", "defer"):
            scope = scope.replace(f"\t{policy}\t", "\tauto\t")
        (self.campaign / "scope.tsv").write_text(scope)

    def test_automatic_policy_uses_ordinary_hits_across_all_units(self):
        self.automatic_inventory()
        self.trace.write_text(trace_for(CAMPAIGN_ID, HITS | {8: "0\t1\t0", 11: "0\t1\t0", 13: "0\t1\t0"}))
        self.ok()
        # Initialization alone permits neither a boot-use inference nor a late-load inference.
        self.assertEqual(self.result("changes.tsv").splitlines(), [
            "CONFIG_IDLE\ty\tn", "CONFIG_LATE\ty\tm", "CONFIG_USED\ty\tm",
        ])
        self.assertEqual(self.result("modules-load.late").splitlines(), ["already", "late-io", "used"])

    def test_automatic_policy_respects_locks_dependencies_and_other_boots(self):
        self.automatic_inventory()
        graph = self.with_rules("select\tCONFIG_ALWAYS\tCONFIG_LATE\ty")
        second = self.root / "second"
        second.write_text(trace_for(CAMPAIGN_ID, {2: "1\t0\t0", 13: "0\t1\t0"}))
        self.ok("--also", second, "--force", self.force("CONFIG_ALWAYS=y\n"), "--graph", graph)
        self.assertEqual(self.result("changes.tsv").splitlines(), ["CONFIG_ALREADY\tm\tn", "CONFIG_IDLE\ty\tn"])
        self.assertEqual(self.result("modules-load.late"), "")
        self.assertIn("CONFIG_LATE\ty\ty\t0\t1\t0\t1\t1\tretained:", self.result("report.tsv"))

    def test_multiple_runs_conservative_union(self):
        second = self.root / "second"
        second.write_text(trace_for(CAMPAIGN_ID, {3: "0\t1\t0", 5: "1\t0\t0"}))
        self.ok("--also", second)
        self.assertEqual(self.result("requested.config"), BASELINE)
        self.assertEqual(self.result("changes.tsv"), "")
        self.assertEqual(self.result("modules-load.late"), "already\n")

    def test_primary_trace_from_different_campaign(self):
        self.trace.write_text(trace_for(OTHER_CAMPAIGN_ID, HITS))
        self.refused(diagnostic="wrong trace version or campaign ID")

    def test_additional_trace_from_different_campaign(self):
        second = self.root / "second"
        second.write_text(trace_for(OTHER_CAMPAIGN_ID, {}))
        self.refused("--also", second, diagnostic="wrong trace version or campaign ID")

    def test_no_coverage_preserves_all(self):
        (self.campaign / "coverage.tsv").write_text("3\t0\n")
        self.ok()
        self.assertEqual(self.result("requested.config"), BASELINE)
        self.assertEqual(self.result("modules-load.late"), "")

    def test_no_module_support(self):
        text = BASELINE.replace("CONFIG_MODULES=y", "# CONFIG_MODULES is not set").replace("=m\n", "=y\n")
        (self.campaign / "baseline.config").write_text(text + "\n")
        self.ok()
        self.assertEqual(
            self.result("requested.config"),
            text.replace("CONFIG_IDLE=y", "# CONFIG_IDLE is not set") + "\n",
        )
        self.assertEqual(self.result("modules-load.late"), "")

    def test_invalid_trace(self):
        valid = self.trace.read_text()
        cases = [
            valid[:-1],
            valid + "\n",
            valid.replace("END\t14\n", "END\t13\n"),
            valid.replace("2\t0\t1\t0\n", ""),
            valid.replace("1\t0\t0\t1\n", "2\t0\t0\t1\n"),
            valid.replace("4\t1\t0\t0\n", "65\t1\t0\t0\n"),
            valid.replace("4\t1\t0\t0\n", "4\t2\t0\t0\n"),
            valid.replace("KCFG-TRACE\t1", "KCFG-TRACE\t3"),
            valid.replace(CAMPAIGN_ID, CAMPAIGN_ID.upper()),
            valid.replace(CAMPAIGN_ID, CAMPAIGN_ID + " "),
            valid.replace("5\t0\t1\t0", "5\t0\t1"),
            valid.replace("\n", "\r\n"),
        ]
        for idx, text in enumerate(cases):
            with self.subTest(case=idx):
                self.trace.write_bytes(text.encode())
                self.refused()

    def test_invalid_scope(self):
        variants = [
            "\t../used.c",
            "\t/used.c",
            "\tfs//used.c",
            "\tfs/used.s",
            "\tfs/used/one.c",
        ]
        scopes = [self.scope.replace("\tfs/used/two.c", part) for part in variants]
        scopes += [
            self.scope.replace("idle\tdrop", "late_io\tdrop"),
            self.scope.replace("2\tCONFIG", "1\tCONFIG", 1),
            self.scope.replace("14\tCONFIG", "15\tCONFIG"),
            self.scope.replace("used\tdrop", "used\tdefer", 1),
            self.scope.replace("ROOT\troot", "ROOT\t--flag"),
            self.scope.replace("CONFIG_IDLE", "IDLE"),
            self.scope.replace("drop\tfs/used/one", "remove\tfs/used/one"),
            "# no units\n",
        ]
        for idx, text in enumerate(scopes):
            with self.subTest(case=idx):
                (self.campaign / "scope.tsv").write_text(text)
                self.refused()

    def test_invalid_coverage(self):
        for row in (
            "1\t4",
            "5\t-1",
            "0\t2",
            "15\t1",
            "1\t9999999999999999999999",
            "x\ty",
            "",
            "8\t1\textra",
        ):
            with self.subTest(row=row):
                (self.campaign / "coverage.tsv").write_text(self.coverage + row + "\n")
                self.refused()

    def test_missing_campaign_id(self):
        (self.campaign / "campaign.id").unlink()
        self.refused(diagnostic="campaign.id:")

    def test_malformed_campaign_id(self):
        for text in (
            "",
            CAMPAIGN_ID,
            CAMPAIGN_ID[:-1] + "\n",
            CAMPAIGN_ID + "\n\n",
            CAMPAIGN_ID + "\r\n",
            CAMPAIGN_ID.upper() + "\n",
            CAMPAIGN_ID[:-1] + "g\n",
            CAMPAIGN_ID[:-1] + " \n",
        ):
            with self.subTest(text=text):
                (self.campaign / "campaign.id").write_bytes(text.encode())
                self.refused(diagnostic="campaign.id:")

    def test_id_does_not_bind_valid_scope_contents(self):
        (self.campaign / "scope.tsv").write_text(
            self.scope.replace("idle\tdrop", "idle\tkeep")
        )
        self.ok()
        self.assertEqual(self.result("changes.tsv"), "CONFIG_LATE\ty\tm\n")
        self.assertEqual(self.result("campaign.id"), CAMPAIGN_ID + "\n")

    def test_malformed_baseline(self):
        for text in (
            BASELINE + "\n# CONFIG_USED is not set\n",
            BASELINE + "\nCONFIG X=y",
            "",
            "CONFIG_X=y\0",
        ):
            with self.subTest(text=text[-20:]):
                (self.campaign / "baseline.config").write_bytes(text.encode())
                self.refused()

    def test_existing_destination_untouched(self):
        self.output.mkdir()
        self.assertNotEqual(self.plan().returncode, 0)
        self.assertEqual(list(self.output.iterdir()), [])
        marker = self.output / "marker"
        marker.write_text("keep")
        self.assertNotEqual(self.plan().returncode, 0)
        self.assertEqual(marker.read_text(), "keep")
        link = self.root / "link"
        link.symlink_to(self.campaign)
        self.assertNotEqual(self.plan(output=link).returncode, 0)
        self.assertTrue(link.is_symlink())
        self.assertEqual((self.campaign / "baseline.config").read_text(), BASELINE)
        self.assertNotEqual(self.plan(output=self.trace).returncode, 0)
        self.assertEqual(self.trace.read_text(), trace_for(CAMPAIGN_ID, HITS))

    def test_concurrent_publish(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.plan(), range(4)))
        self.assertEqual(sum(proc.returncode == 0 for proc in results), 1)
        self.assertEqual(self.result("campaign.id"), CAMPAIGN_ID + "\n")
        self.assertEqual(list(self.root.glob(".kcfg-plan-*")), [])

    def with_rules(self, *rules):
        graph = self.root / "parser-export.tsv"
        graph.write_text(GRAPH + "".join(row + "\n" for row in rules))
        return graph

    def force(self, opinions):
        path = self.root / "opinions.config"
        path.write_text(opinions)
        return path

    def test_default_requires_terminal(self):
        proc = self.plan(batch=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("interactive terminal", proc.stderr)
        self.assertFalse(self.output.exists())

    def test_missing_or_incomplete_graph(self):
        path = self.campaign / "dependencies.tsv"
        path.unlink()
        self.refused(diagnostic="dependencies.tsv")
        path.write_text(GRAPH.replace("symbol\tCONFIG_USED\ttristate\n", ""))
        self.refused(diagnostic="CONFIG_USED")
        path.write_text(GRAPH + "depends\tCONFIG_USED\tCONFIG_IDLE ||\n")
        self.refused(diagnostic="dependencies.tsv")

    def test_forced_values_are_an_explicit_authority(self):
        opinions = self.force("# final board choices\nCONFIG_USED=n\nCONFIG_IDLE=y\nCONFIG_LATE=m\nCONFIG_ABSENT=y\nCONFIG_OFF=y\n")
        proc = self.plan("--force", opinions)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("CONFIG_USED: locked by forced opinion; overrides recorded use", proc.stderr)
        self.assertEqual(self.result("overrides.tsv").splitlines(), [
            "CONFIG_ABSENT\ty\tforced", "CONFIG_IDLE\ty\tforced", "CONFIG_LATE\tm\tforced",
            "CONFIG_OFF\ty\tforced", "CONFIG_USED\tn\tforced",
        ])
        config = self.result("requested.config")
        for item in ("CONFIG_IDLE=y", "CONFIG_LATE=m", "CONFIG_ABSENT=y", "CONFIG_OFF=y", "# CONFIG_USED is not set"):
            self.assertIn(item, config.splitlines())
        self.assertIn("CONFIG_ABSENT\tn\ty\n", self.result("changes.tsv"))
        self.assertEqual(self.result("modules-load.late"), "already\n")

    def test_invalid_opinions_do_not_publish(self):
        for value in ("CONFIG_USES=y", "CONFIG_NUM=n", "CONFIG_IDLE=m", "CONFIG_IDLE=maybe", "CONFIG_IDLE=y\nCONFIG_IDLE=n"):
            with self.subTest(opinions=value):
                self.refused("--force", self.force(value))

    def test_force_dependency_conflict_is_not_applied(self):
        graph = self.with_rules("depends\tCONFIG_USED\tCONFIG_IDLE")
        self.refused("--graph", graph, "--force", self.force("CONFIG_USED=y\nCONFIG_IDLE=n\n"), diagnostic="cannot apply")

    def test_dependency_chain_protects_zero_hit_prerequisites(self):
        graph = self.with_rules("depends\tCONFIG_USED\tCONFIG_IDLE", "depends\tCONFIG_IDLE\tCONFIG_ALWAYS")
        (self.campaign / "scope.tsv").write_text(self.scope.replace("keep\tdrivers/always", "drop\tdrivers/always"))
        self.ok("--graph", graph)
        self.assertEqual(self.result("changes.tsv"), "CONFIG_LATE\ty\tm\n")
        self.assertIn("CONFIG_IDLE\ty\ty\t0\t0\t1\t1\t1\tretained:", self.result("report.tsv"))

    def test_drop_unused_parent_and_child_together(self):
        graph = self.with_rules("depends\tCONFIG_ALWAYS\tCONFIG_IDLE")
        (self.campaign / "scope.tsv").write_text(self.scope.replace("keep\tdrivers/always", "drop\tdrivers/always"))
        self.ok("--graph", graph)
        self.assertEqual(self.result("changes.tsv").splitlines(), [
            "CONFIG_ALWAYS\ty\tn", "CONFIG_IDLE\ty\tn", "CONFIG_LATE\ty\tm",
        ])

    def test_disjunction_retains_one_available_alternative(self):
        graph = self.with_rules("depends\tCONFIG_USED\tCONFIG_ALWAYS CONFIG_IDLE ||")
        (self.campaign / "scope.tsv").write_text(self.scope.replace("keep\tdrivers/always", "drop\tdrivers/always"))
        self.ok("--graph", graph)
        config = self.result("requested.config").splitlines()
        self.assertIn("CONFIG_USED=y", config)
        self.assertEqual(sum(f"CONFIG_{symbol}=y" in config for symbol in ("ALWAYS", "IDLE")), 1)

    def test_unreachable_branch_does_not_protect_unused_option(self):
        graph = self.with_rules("depends\tCONFIG_USED\tCONFIG_IDLE CONFIG_OFF && CONFIG_ALWAYS ||")
        (self.campaign / "scope.tsv").write_text(self.scope.replace("keep\tdrivers/always", "drop\tdrivers/always"))
        self.ok("--graph", graph)
        self.assertEqual(self.result("changes.tsv"), "CONFIG_IDLE\ty\tn\nCONFIG_LATE\ty\tm\n")

    def test_architecture_absent_targets_do_not_constrain_the_selector(self):
        graph = self.with_rules("select\tCONFIG_USED\tCONFIG_FOREIGN\ty", "imply\tCONFIG_USED\tCONFIG_FOREIGN\ty\tn\ty",
                                "absent\tCONFIG_FOREIGN", "select\tCONFIG_USED\tCONFIG_IDLE\ty")
        self.ok("--graph", graph)
        config = self.result("requested.config")
        self.assertNotIn("CONFIG_FOREIGN", config)
        self.assertIn("CONFIG_IDLE=y", config.splitlines())  # The other target of the same selector is real.

    def test_select_still_requires_declared_target_omitted_from_config(self):
        graph = self.with_rules("select\tCONFIG_USED\tCONFIG_ABSENT\ty")
        self.refused("--graph", graph, diagnostic="CONFIG_USED selects CONFIG_ABSENT")

    def test_architecture_absent_symbol_cannot_satisfy_a_dependency_or_be_forced(self):
        graph = self.with_rules("absent\tCONFIG_FOREIGN", "depends\tCONFIG_USED\tCONFIG_FOREIGN")
        self.refused("--graph", graph, diagnostic="CONFIG_USED depends on CONFIG_FOREIGN")
        self.refused("--graph", graph, "--force", self.force("CONFIG_FOREIGN=y"), diagnostic="not a declared")

    def test_absent_target_does_not_hide_malformed_graph_references(self):
        for rule, unknown in [("select\tCONFIG_USED\tCONFIG_TYPO\ty", "CONFIG_TYPO"),
                              ("select\tCONFIG_USED\tCONFIG_FOREIGN\tCONFIG_BAD_COND", "CONFIG_BAD_COND")]:
            graph = self.with_rules("absent\tCONFIG_FOREIGN", rule)
            self.refused("--graph", graph, diagnostic=f"undeclared symbol: {unknown}")

    def test_conditional_select_evaluates_current_config(self):
        graph = self.with_rules("select\tCONFIG_USED\tCONFIG_IDLE\tCONFIG_UNRELATED")
        self.ok("--graph", graph)
        self.assertIn("CONFIG_IDLE=y", self.result("requested.config").splitlines())
        other = self.root / "after"
        proc = self.plan("--graph", graph, "--force", self.force("CONFIG_UNRELATED=n"), output=other)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("# CONFIG_IDLE is not set", (other / "requested.config").read_text().splitlines())

    def test_batch_ignores_interactive_settings_and_draft(self):
        self.output.with_suffix(".draft").write_text("unrelated draft")
        self.output.with_suffix(".settings").write_text("check_normalization=on\n")
        self.ok("--kbuild", "-C", self.root / "no kernel sources")
        self.assertIn("CONFIG_IDLE\ty\tn\n", self.result("changes.tsv"))

    def test_opt_in_needs_native_context_after_graph_review(self):
        self.refused("--check-normalization", diagnostic="olddefconfig: no Kbuild context")
        graph = self.with_rules("depends\tCONFIG_USED\tCONFIG_IDLE")
        self.refused("--check-normalization", "--graph", graph, "--force", self.force("CONFIG_USED=y\nCONFIG_IDLE=n\n"),
                     diagnostic="cannot apply")

    def test_native_failure_discards_scratch_and_leaves_inputs_untouched(self):
        scratch = self.root / "temporary builds"
        scratch.mkdir()
        kbuild = self.root / "kernel tree"
        kbuild.mkdir()
        (kbuild / "Makefile").write_text('olddefconfig:\n\t@printf "incomplete\\n" > "$(O)/$(KCONFIG_CONFIG)"\n'
                                         '\t@printf "configuration tool failed\\n" >&2; exit 1\n')
        original = kbuild / ".config"
        original.write_text("board configuration\n")
        with mock.patch.dict(os.environ, TMPDIR=str(scratch)):
            self.refused("--check-normalization", "--kbuild", "-C", kbuild, f"O={kbuild}",
                         f"KCONFIG_CONFIG={original}", diagnostic="configuration tool failed")
        self.assertEqual(list(scratch.iterdir()), [])
        self.assertEqual(original.read_text(), "board configuration\n")
        self.assertEqual((self.campaign / "baseline.config").read_text(), BASELINE)

    @unittest.skipUnless(
        INTERACTIVE and shutil.which("tmux"), "run with --tmux for PTY interaction"
    )
    def test_editor_in_terminal(self):
        opinions = self.force("CONFIG_IDLE=y\n")
        graph = self.with_rules("depends\tCONFIG_USED\tCONFIG_ALWAYS")
        draft = self.output.with_suffix(".draft")
        kbuild = self.root / "kbuild"
        kbuild.mkdir()
        (kbuild / "Makefile").write_text(
            ".PHONY: olddefconfig\n"
            "olddefconfig:\n"
            '\t@test "$(KCONFIG_CONFIG)" = .config\n'
            '\t@config="$(O)/$(KCONFIG_CONFIG)"; '
            'awk \'/^# CONFIG_UNRELATED is not set$$/ { $$0 = "CONFIG_UNRELATED=y" } { print }\' '
            '"$$config" > "$$config.tmp" && mv "$$config.tmp" "$$config"\n'
        )

        terminal = Terminal(self, "--force", opinions, "--graph", graph, "--kbuild", "-C", kbuild)
        launch, send, shown = terminal.launch, terminal.send, terminal.shown
        wait, screen = terminal.wait, terminal.screen

        def row(before, current, symbol):
            wait(lambda: any(line.split()[:5] == [">", "*", before, current, symbol]
                             for line in screen().stdout.splitlines()))

        def selected(symbol):
            wait(lambda: any(line.startswith(">") and symbol in line.split() for line in screen().stdout.splitlines()))

        launch()
        send("G")
        selected("CONFIG_USED")
        send("g", "g")
        selected("CONFIG_ABSENT")
        send("j")
        selected("CONFIG_ALREADY")
        send("k")
        selected("CONFIG_ABSENT")
        send("/al", "Enter", "n")
        selected("CONFIG_ALWAYS")
        send("N")
        selected("CONFIG_ALREADY")
        send("Escape")
        shown("CONFIG_ABSENT")
        terminal.cell(r"\bS\W+Settings\b")
        send("S")
        shown("Check normalization: Off")
        send("Space")
        shown("Check normalization: On")
        send("A", "i", "s", "q")  # Settings do not dispatch editor shortcuts.
        terminal.hidden("Check normalization:")
        self.assertFalse(draft.exists())
        send("q")
        wait(lambda: screen().returncode != 0)
        self.assertFalse(self.output.exists())

        launch()
        send("?")
        shown("Configuration editor help")
        shown("S or :settings")
        send("?", "/idle", "Enter", "i", "n")
        shown("CONFIG_IDLE is locked by forced opinion at y")
        send("a")
        shown("Analysis complete")
        send("/unrelated", "Enter", "i", "n")
        row("y", "n", "CONFIG_UNRELATED")
        send("s")
        shown("Draft saved")
        self.assertFalse(self.output.exists())
        self.assertIn("CONFIG_UNRELATED=n\n", draft.read_text())
        send("r")
        shown("Manual choice released")
        send("u")
        row("y", "n", "CONFIG_UNRELATED")
        send("/always", "Enter", "i", "n", "A")
        shown("cannot apply:")
        self.assertFalse(self.output.exists())
        send("c", "u")
        shown("Undone")
        send(":w", "Enter")
        shown("Draft saved")
        send("/unrelated", "Enter", "i", "y", "q")
        shown("Discard unsaved edits?")
        send("y")
        wait(lambda: screen().returncode != 0)
        self.assertFalse(self.output.exists())

        launch()
        send(":settings", "Enter")
        shown("Check normalization: On")
        send("Escape")
        terminal.hidden("Check normalization:")
        send("/unrelated", "Enter")
        row("y", "n", "CONFIG_UNRELATED")
        send("/does_not_exist", "Enter")
        shown("No matching options")
        send("Escape")
        wait(lambda: "No matching options" not in screen().stdout)
        saved_draft = draft.read_bytes()
        send("d", "g", "g", "j", "G", "k", ":wq", "Enter")
        wait(lambda: "CONFIG_UNRELATED" in screen().stdout.partition("olddefconfig:")[2])
        self.assertFalse(self.output.exists())
        self.assertEqual(draft.read_bytes(), saved_draft)

        send("S")
        shown("Check normalization: On")
        send("Enter")
        shown("Check normalization: Off")
        send("q")
        terminal.hidden("Check normalization:")
        send(":wq", "Enter")
        wait(lambda: (self.output / "requested.config").exists())
        self.assertEqual(self.result("changes.tsv"), "CONFIG_LATE\ty\tm\nCONFIG_UNRELATED\ty\tn\n")
        self.assertEqual(self.result("overrides.tsv"), "CONFIG_IDLE\ty\tforced\nCONFIG_UNRELATED\tn\tmanual\n")
        self.assertIn("CONFIG_IDLE=y", self.result("requested.config").splitlines())
        self.assertEqual(self.result("modules-load.late"), "already\nlate-io\n")

    @unittest.skipUnless(
        INTERACTIVE and shutil.which("tmux"), "run with --tmux for PTY interaction"
    )
    def test_native_review_in_terminal(self):
        self.trace.write_text(trace_for(CAMPAIGN_ID, HITS | {1: "1\t0\t1"}))
        self.ok("--force", self.force("CONFIG_IDLE=y\n"))
        original = {p.name: p.read_bytes() for p in self.output.iterdir()}
        self.assertNotIn("CONFIG_USED", self.result("changes.tsv"))
        request = self.output / "requested.config"
        effective = self.root / "effective config"
        effective.write_text(request.read_text().replace("CONFIG_USED=y\n", "").replace("CONFIG_IDLE=y", "CONFIG_IDLE=n"))
        next_request = self.root / "next config"
        rc = self.root / "review status"
        ui = Terminal(self)

        def open_pass(submitted=request):
            rc.unlink(missing_ok=True)
            # The PTY drives the shipped CLI. Preserve its choice after tmux releases the pane.
            ui.program = ["sh", "-c", 'out=$1; shift; "$@"; printf "%s\\n" "$?" > "$out"', "review", rc,
                          PROGRAM, "--review", self.output, submitted, effective, next_request,
                          "--graph", self.campaign / "dependencies.tsv"]
            ui.launch("Native configuration review")

        def closed(code):
            ui.wait(lambda: ui.screen().returncode != 0)
            self.assertEqual(rc.read_text().strip(), str(code))

        open_pass()
        ui.shown("2 differences")
        ui.click("CONFIG_USED")
        ui.shown("boot=1  workload=1  init=1")
        ui.shown("coverage 2/2")
        ui.shown("Analysis: y   Submitted: y   Effective: n   Next request: y")
        ui.send("y")
        ui.shown("Already requested y")
        ui.click("CONFIG_IDLE")
        ui.shown("Value locked by forced opinion")
        ui.send("n")
        ui.shown("0 staged")
        ui.click("Find")  # A graph-declared switch omitted from both configurations is still editable.
        ui.send("absent", "Enter")
        ui.shown("CONFIG_ABSENT")
        ui.click("Built-in")
        ui.shown("1 staged")
        ui.click("olddefconfig")
        closed(3)
        submitted = self.root / "second request"
        next_request.rename(submitted)
        self.assertIn("CONFIG_ABSENT=y", submitted.read_text().splitlines())
        self.assertIn("CONFIG_IDLE=y", submitted.read_text().splitlines())
        self.assertIn("CONFIG_USED=y", submitted.read_text().splitlines())

        # The new pass still compares to the first analysis; an unresolved observation permits Build.
        effective.write_text(submitted.read_text().replace("CONFIG_USED=y\n", ""))
        open_pass(submitted)
        ui.shown("CONFIG_USED")
        ui.resize(32, 12)
        ui.click("CONFIG_USED")
        ui.click("Details")
        ui.shown("Analysis: y")
        ui.shown("Effective: n")
        ui.shown("Next request: y")
        ui.click("Back")
        ui.click_at(ui.cell(r"\[B Build\]"))
        closed(0)
        self.assertFalse(next_request.exists())

        effective.write_bytes(request.read_bytes())
        open_pass()
        ui.shown("No differences to review")
        ui.send("/unrelated", "Enter", "n")
        ui.shown("1 staged")
        ui.send("u")
        ui.shown("0 staged")
        ui.send("n", "q")
        ui.shown("Discard staged review edits?")
        ui.click("Keep editing")
        ui.shown("1 staged")
        ui.send("q", "y")
        closed(2)
        self.assertFalse(next_request.exists())

        open_pass()
        ui.send("/unrelated", "Enter", "n", "B")
        closed(0)
        self.assertIn("# CONFIG_UNRELATED is not set", next_request.read_text().splitlines())
        self.assertEqual({p.name: p.read_bytes() for p in self.output.iterdir()}, original)

    @unittest.skipUnless(
        INTERACTIVE and shutil.which("tmux"), "run with --tmux for PTY interaction"
    )
    def test_shortcut_hints_in_terminal(self):
        ui = Terminal(self)
        ui.launch()
        ui.resize(52, 16)
        ui.send("s")
        ui.shown("Draft saved")  # Transient messages must not hide the route to the full guide.
        ui.shown("Space Actions")
        ui.shown("? Help")
        ui.click("Help")
        ui.shown("Configuration editor help")
        ui.resize(32, 12)

        def page_at(start):
            panel = ui.screen().stdout.partition("Configuration editor help")[2]
            counter = re.search(rf"Lines {start}-(\d+) of (\d+)", panel)
            if not counter:
                return None
            lines = [row.split("│")[1].strip() for row in panel[:counter.start()].splitlines()[1:-1]]
            return int(counter[1]), int(counter[2]), lines

        guide = {}
        start = 1
        while True:
            end, total, lines = ui.wait(lambda start=start: page_at(start), f"help starting at line {start}")
            self.assertEqual(len(lines), end - start + 1)
            guide.update(enumerate(lines, start))
            if end == total:
                break
            step = min(end - start + 1, total - end)
            ui.send(*(["Down"] * step))
            start += step
        self.assertEqual(len(guide), total)
        text = " ".join(" ".join(guide[i].split()) for i in range(1, total + 1))
        for hint in ("i or Enter", "gg or Home", "G or End", "PgDn or Ctrl-f", "PgUp or Ctrl-b", "Ctrl-d", "Ctrl-u",
                     "Ctrl-c", "Space Open action menu", "n Next match", "N Previous match", "Esc Clear search filter",
                     ": Enter a command", ":wq or :apply", ":w Save draft", ":q! Discard", ":analyze", ":undo", ":settings",
                     ":help", ":q Quit", "Backspace Delete last character", "Ctrl-u Clear input", "Enter or Space",
                     "n or Esc Keep editing", "Esc or q or ? Close help", "LATE deferred"):
            self.assertIn(hint, text)

        ui.send("q", "End", "Enter")
        ui.shown("Edit value")
        ui.shown("CONFIG_USED")
        ui.send("Escape")
        ui.hidden("Edit value")
        ui.send("Home", "/", "idleX", "BSpace")
        ui.shown("1 matching options")
        ui.send("C-u")
        ui.shown("14 matching options")
        ui.send("Escape")
        ui.hidden("Find options")
        ui.send(":")
        ui.shown(":settings")
        ui.shown("Backspace deletes")
        ui.send("bad", "C-u", "analyze", "Enter")
        ui.shown("Analysis complete")
        ui.send("/", "C-c")
        ui.shown("Discard unsaved edits?")
        ui.shown("n/Esc Keep editing")
        ui.send("n")
        ui.hidden("Discard unsaved edits?")
        ui.send(":q!", "Enter")
        ui.wait(lambda: ui.screen().returncode != 0)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(
        INTERACTIVE and shutil.which("tmux"), "run with --tmux for PTY interaction"
    )
    def test_mouse_in_terminal(self):
        # Workspaces from the previous editor have only the normalization preference.
        self.output.with_suffix(".settings").write_text("check_normalization=on\n")
        draft = self.output.with_suffix(".draft")
        (self.root / "Makefile").write_text('olddefconfig:\n\t@touch "$(CURDIR)/applied"\n')
        ui = Terminal(self, "--force", self.force("CONFIG_IDLE=y\n"), "--kbuild", "-C", self.root)
        ui.launch()
        flags = ui.run("display-message", "-t", "review", "-p", "#{mouse_any_flag} #{mouse_sgr_flag}")
        self.assertEqual(flags.stdout.split(), ["1", "1"], "the editor must request terminal mouse reports")

        apply = ui.cell(r"\bApply\b")
        row = ui.cell(r"\bCONFIG_IDLE\b")
        ui.mouse(35, apply)  # Motion without a button, then a drag that ends outside Apply.
        ui.mouse(0, apply)
        ui.mouse(32, row)
        ui.mouse(0, row, release=True)
        ui.click("Settings")
        ui.shown("Check normalization: On")
        ui.shown("Animations: On")
        ui.click_at(apply)  # The underlying toolbar must not receive a click through Settings.
        ui.click("Animations")
        ui.shown("Animations: Off")
        ui.shown("Check normalization: On")
        ui.click("Back")
        ui.hidden("Check normalization:")
        ui.send("q")
        ui.wait(lambda: ui.screen().returncode != 0)
        self.assertFalse(self.output.exists())
        self.assertFalse(draft.exists())
        self.assertFalse((self.root / "applied").exists())

        ui.launch()
        ui.send(":settings", "Enter")
        ui.shown("Animations: Off")
        ui.shown("Check normalization: On")
        ui.click("Check normalization")
        ui.shown("Check normalization: Off")
        ui.send("Escape")
        ui.hidden("Check normalization:")
        ui.click("Analyze")
        ui.shown("Analysis complete")

        ui.click("CONFIG_IDLE")
        ui.send("i", "n")
        ui.shown("CONFIG_IDLE is locked by forced opinion at y")
        # Clicking the current value on a different row must edit that row, not the old selection.
        x, _ = ui.cell(r"\bCurrent\b")
        _, y = ui.cell(r"\bCONFIG_PARTIAL\b")
        ui.click_at((x, y))
        ui.click("m Module", below="Edit value")
        ui.shown("CONFIG_PARTIAL: boolean option cannot be m")
        _, y = ui.cell(r"\bCONFIG_USED\b")
        ui.click_at((x, y))
        ui.click("m Module", below="Edit value")
        ui.shown("CONFIG_USED = m")
        ui.click("Edit")
        ui.click("y Built-in", below="Edit value")
        ui.shown("CONFIG_USED = y")
        ui.send("u")
        ui.shown("Undone")

        ui.resize(52, 16)
        ui.send("g", "g")
        first = ui.cell(r"\bCONFIG_ABSENT\b")
        ui.mouse(65, first)  # Wheel down/up over the option list after a resize.
        ui.wait(lambda: "CONFIG_ABSENT" not in ui.screen().stdout)
        ui.mouse(64, first)
        ui.shown("CONFIG_ABSENT")
        ui.click("Actions")
        ui.shown("Esc/q Back")
        ui.click("Find", below="Actions")
        ui.shown("Find options")
        ui.send("unrelated", "Enter")
        ui.hidden("Find options")
        ui.click("CONFIG_UNRELATED")
        ui.send("i")
        ui.click("n Disabled", below="Edit value")
        ui.shown("CONFIG_UNRELATED = n")

        ui.resize(110, 32)
        ui.click("Save")
        ui.shown("Draft saved")
        self.assertIn("CONFIG_USED=m\n", draft.read_text())
        self.assertIn("CONFIG_UNRELATED=n\n", draft.read_text())
        self.assertFalse(self.output.exists())
        ui.click("Apply")
        ui.wait(lambda: (self.output / "requested.config").exists())
        self.assertEqual(self.result("changes.tsv"), "CONFIG_LATE\ty\tm\nCONFIG_UNRELATED\ty\tn\nCONFIG_USED\ty\tm\n")
        self.assertEqual(self.result("overrides.tsv"), "CONFIG_IDLE\ty\tforced\nCONFIG_UNRELATED\tn\tmanual\n"
                         "CONFIG_USED\tm\tmanual\n")
        self.assertEqual(self.result("modules-load.late"), "already\nlate-io\n")

    @unittest.skipUnless(INTERACTIVE and os.environ.get("KCFG_NATIVE_CONF"), "requires native conf and a terminal")
    def test_native_review_workflow(self):
        fixture = Path(__file__).resolve().parent / "native-review"
        host = fixture.parents[2] / "kcfg"
        work = self.root / "board"
        campaign = work / "profile/campaign"
        campaign.mkdir(parents=True)
        (campaign / "campaign.id").write_text(CAMPAIGN_ID + "\n")
        (campaign / "build.json").write_text('{"arch":"x86_64"}\n')
        (campaign / "scope.tsv").write_text("1\tCONFIG_WIDE\t-\tdrop\twindow.c\n2\tCONFIG_ROOT_READER\t-\tdrop\troot.c\n")
        (campaign / "coverage.tsv").write_text("1\t1\n2\t1\n")
        (work / "trace.tsv").write_text(f"KCFG-TRACE\t1\t{CAMPAIGN_ID}\n1\t0\t0\t0\n2\t1\t0\t0\nEND\t2\n")
        native = os.environ["KCFG_NATIVE_CONF"]
        baseline = campaign / "baseline.config"
        baseline.write_text("CONFIG_WIDE=y\nCONFIG_ROOT_READER=y\n")
        subprocess.run([native, "--olddefconfig", fixture / "Kconfig"], cwd=self.root,
                       env=os.environ | {"KCONFIG_CONFIG": str(baseline)}, capture_output=True, check=True)
        tool = self.root / "host/processor/kcfg-plan"
        tool.parent.mkdir(parents=True)
        tool.symlink_to(PROGRAM)
        settings = self.root / "board.env"
        settings.write_text('source "$ROOT/.env.example"\n' + f'WORK={shlex.quote(str(work))}\n'
                            'TRACE="$WORK/trace.tsv"\nPACKAGE_DIR="$WORK/packages"\n'
                            f'LINUX_SRC={shlex.quote(str(fixture))}\nHOST_BUILD={shlex.quote(str(tool.parents[1]))}\n'
                            f'KBUILD_ARGS=({shlex.quote("CONF=" + native)})\nKERNEL_CC=cc\nKERNEL_TARGETS=(bzImage)\n')
        cli = [host, "--env", settings]
        analysis = subprocess.run([*cli, "--plan", "--batch"], check=False, capture_output=True, text=True)
        self.assertEqual(analysis.returncode, 0, analysis.stderr)
        plan = work / "plan"
        original = {p.name: p.read_bytes() for p in plan.iterdir()}
        self.assertEqual(original["changes.tsv"], b"CONFIG_WIDE\ty\tn\n")
        self.assertIn(b"CONFIG_ROOT_READER\ty\ty\t1\t0\t0\t1\t1\tused before workload", original["report.tsv"])

        ui = Terminal(self)
        status, errors = self.root / "status", self.root / "errors"
        ui.program = ["sh", "-c", 's=$1; e=$2; shift 2; "$@" 2>"$e"; printf "%s\\n" "$?" > "$s"',
                      "review", status, errors, *cli, "--review"]
        ui.launch("Native configuration review")
        ui.shown("CONFIG_ROOT_READER")
        ui.shown("olddefconfig changed the request")
        ui.shown("Analysis: y   Submitted: y   Effective: n")
        ui.shown("boot=1  workload=0  init=0")
        current = plan / "review/current"
        first = current.resolve()
        self.assertIn("CONFIG_WINDOW_SIZE=4", (first / "effective.config").read_text())

        def build_snapshot():
            expected = (current / "effective.config").read_bytes()
            ui.send("B")
            ui.wait(lambda: ui.screen().returncode != 0)
            self.assertEqual(status.read_text().strip(), "0", errors.read_text())
            self.assertEqual((work / "candidate/.config").read_bytes(), expected)
            with tarfile.open(work / "packages/kernel-candidate.tar.gz") as archive:
                for name in ("config", "vmlinuz"):
                    self.assertEqual(archive.extractfile(f"kernel-candidate/boot/{name}-1.0-kcfg-candidate").read(), expected)

        build_snapshot()  # The native result can be built with a boot-used option missing.
        (work / "candidate").rename(work / "first-candidate")
        ui.launch("Native configuration review")
        ui.send("/wide", "Enter", "y", "R")
        ui.wait(lambda: current.resolve() != first, "next native pass")
        ui.shown("1 difference")  # WIDE now differs from the analysis; the boot reader is restored.
        ui.shown("Review edit took effect")
        ui.send("/root_reader", "Enter")
        ui.shown("Analysis: y   Submitted: y   Effective: y")
        ui.shown("boot=1  workload=0  init=0")
        self.assertIn("CONFIG_WINDOW_SIZE=16", (current / "effective.config").read_text())
        build_snapshot()
        self.assertEqual({name: (plan / name).read_bytes() for name in original}, original)


if __name__ == "__main__":
    unittest.main()
