import json
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CAPTURE = Path(__file__).resolve().parents[1] / "scripts/capture.py"
DATA = runpy.run_path(str(CAPTURE))


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="test capture ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.linux = self.root / "linux"
        self.drivers = self.linux / "drivers"
        self.drivers.mkdir(parents=True)
        (self.drivers / "Kbuild").write_text("obj-$(CONFIG_FOO) += foo.o\nobj-$(CONFIG_BAR) += bar.o\n")
        self.base = self.root / "board.config"
        self.base.write_text('CONFIG_MODULES=y\nCONFIG_TRACEPOINTS=y\nCONFIG_BAR=m\nCONFIG_FOO=y\nCONFIG_NAME="board"\n')
        self.campaign = self.root / "campaign"
        self.cc = self.root / "test compiler"
        self.cc.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        self.cc.chmod(0o755)
        self.plugin = self.root / "frontend.so"
        self.discovery = self.root / "discovery"
        self.obj = self.root / "kernel"
        self.ar = shutil.which("llvm-ar") or shutil.which("ar")
        for root in (self.discovery, self.obj):
            (root / "include/config").mkdir(parents=True)
            (root / "include/config/kernel.release").write_text("test-profile\n")
            (root / ".config").write_bytes(self.base.read_bytes())
            self.compiled(root, "drivers/bar.o", modular=True)
            self.compiled(root, "drivers/foo.o")
            self.link(root, ["drivers/foo.o"], {"drivers/bar.o": ["drivers/bar.o"]})
        self.nm = self.root / "test nm"
        self.nm.write_text('''#!/bin/sh
[ "$1:$2" = --undefined-only:--print-file-name ] || exit 1
shift 2
for file do IFS= read -r symbol < "$file" && printf '%s: U %s\\n' "$file" "$symbol"; done
''')
        self.nm.chmod(0o755)
        self.plan = self.root / "plan"

    def compiled(self, root, filename, *, owner=None, source=None, modular=False, symbol="another_probe"):
        target = root / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(symbol + "\n")
        source = self.linux / (source or Path(filename).with_suffix(".c"))
        source.parent.mkdir(parents=True, exist_ok=True)
        source.touch()
        t = Path(owner or filename).with_suffix("")
        cmd = ["clang", f'-DKBUILD_MODNAME="{t.name}"', *(["-DMODULE"] if modular else [f'-DKBUILD_MODFILE="{t}"']),
               "-c", "-o", filename, str(source)]
        target.with_name(f".{target.name}.cmd").write_text(f"savedcmd_{filename} := {shlex.join(cmd)}\nsource_{filename} := {source}\n")

    def link(self, root, builtins, modules):
        archive = root / "vmlinux.a"
        archive.unlink(missing_ok=True)
        subprocess.run([self.ar, "rcST", "vmlinux.a", *builtins], cwd=root, check=True)
        (root / ".vmlinux.o.cmd").write_text("savedcmd_vmlinux.o := ld -r -o vmlinux.o --whole-archive vmlinux.a --no-whole-archive --start-group --end-group\n")
        (root / "modules.order").write_text("".join(f"{name}\n" for name in modules))
        for name, parts in modules.items():
            (root / name).with_suffix(".mod").write_text("".join(f"{part}\n" for part in parts))

    def call(self, action, *args, check=True):
        return subprocess.run([sys.executable, "-I", CAPTURE, action, "--linux", self.linux, "--campaign", self.campaign,
                               *args], text=True, capture_output=True, check=check)

    def prepare(self, *options, check=True):
        return self.call("prepare", "--cc", self.cc, "--plugin", self.plugin, "--config", self.base,
                         "--ar", self.ar, "--discovery", self.discovery, "--obj", self.obj, *options, check=check)

    def coverage(self):
        return self.call("coverage", "--obj", self.obj, "--ar", self.ar, "--nm", self.nm, "--arch", "riscv")

    def validate_plan(self, *, arch="riscv", check=True):
        return self.call("validate-plan", "--plan", self.plan, "--arch", arch, check=check)

    def scope(self):
        return DATA["read_scope"](self.campaign / "scope.tsv")

    def test_prepare_numbers_only_actual_owned_objects(self):
        self.compiled(self.discovery, "drivers/stale.o", owner="drivers/foo.o")
        self.prepare()
        scope = self.scope()
        self.assertEqual([(u.object, u.source, u.owners) for u in scope.units], [
            ("drivers/bar.o", "drivers/bar.c", ("CONFIG_BAR",)), ("drivers/foo.o", "drivers/foo.c", ("CONFIG_FOO",))])
        self.assertEqual((self.campaign / "baseline.config").read_bytes(), self.base.read_bytes())
        self.assertIn("#define KCFG_COUNT 2\n", (self.campaign / "bridge-config.h").read_text())
        name = DATA["probe_symbol"](DATA["read_campaign_id"](self.campaign))
        self.assertIn(f'#define KCFG_LINK_NAME "{name}"\n', (self.campaign / "bridge-config.h").read_text())
        self.assertLessEqual(len(name), 55)

    def test_policy_does_not_filter_observations(self):
        for policy in ("keep", "drop"):
            with self.subTest(policy=policy):
                self.campaign = self.root / policy
                self.prepare("--default-policy", policy)
                self.assertEqual({s: g.policy for s, g in self.scope().groups.items()}, {"CONFIG_FOO": policy, "CONFIG_BAR": policy})

    def test_no_external_observation_selectors(self):
        for flag, value in (("--scope", "units.tsv"), ("--drop", "CONFIG_FOO"), ("--defer", "CONFIG_BAR")):
            with self.subTest(flag=flag):
                self.assertIn(f"unrecognized arguments: {flag}", self.prepare(flag, value, check=False).stderr)
                self.assertFalse(self.campaign.exists())

    def test_versioned_scope_round_trip_for_shared_unobservable_units(self):
        manifest = self.root / "scope.tsv"
        header = "KCFG-SCOPE\t2\n"
        body = ("unit\t1\tshared.o\t-\nowner\t1\tCONFIG_FOO\tfoo\tdefer\n"
                "owner\t1\tCONFIG_BAR\tbar\tauto\nincomplete\tCONFIG_PARTIAL\n")
        manifest.write_text(header + body)
        scope = DATA["read_scope"](manifest)
        self.assertEqual(scope.units[0].owners, ("CONFIG_BAR", "CONFIG_FOO"))
        self.assertEqual(scope.groups["CONFIG_FOO"].module, "-")
        scope.write(manifest)
        self.assertEqual(DATA["read_scope"](manifest), scope)
        for extra in ("\n", "# comment\n", "owner\t1\tCONFIG_BAR\tbar\tauto\n", "unit\t2\tshared.o\t-\n"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                manifest.write_text(header + body + extra)
                DATA["read_scope"](manifest)

    def test_requires_profile_settings_and_same_first_pass_configuration(self):
        (self.obj / ".config").write_text("CONFIG_MODULES=y\n")
        self.assertIn("effective configuration", self.prepare(check=False).stderr)
        (self.obj / ".config").write_bytes(self.base.read_bytes())
        (self.discovery / ".config").write_text("CONFIG_MODULES=y\n")
        self.assertIn("effective configuration", self.prepare(check=False).stderr)
        self.base.write_text("CONFIG_MODULES=y\n")
        self.assertIn("CONFIG_TRACEPOINTS=y", self.prepare(check=False).stderr)
        self.assertFalse(self.campaign.exists())

    def test_btrfs_members_and_conditional_members_in_each_linkage(self):
        fs = self.linux / "fs"; directory = fs / "btrfs"; directory.mkdir(parents=True)
        (fs / "Makefile").write_text("obj-$(CONFIG_BTRFS_FS) += btrfs/\n")
        (directory / "Makefile").write_text("obj-$(CONFIG_BTRFS_FS) := btrfs.o\nbtrfs-y += super.o ctree.o\n"
                                            "btrfs-$(CONFIG_BTRFS_FS_POSIX_ACL) += acl.o\n")
        base = self.base.read_text()
        target = "fs/btrfs/btrfs.o"
        for setting, acl in (("m", True), ("y", True), ("m", False)):
            with self.subTest(linkage=setting, acl=acl):
                self.campaign = self.root / f"btrfs-{setting}-{acl}"
                self.base.write_text(base + f"CONFIG_BTRFS_FS={setting}\nCONFIG_BTRFS_FS_POSIX_ACL={'y' if acl else 'n'}\n")
                parts = [f"fs/btrfs/{p}.o" for p in ("ctree", "super", "acl") if p != "acl" or acl]
                for root in (self.discovery, self.obj):
                    (root / ".config").write_bytes(self.base.read_bytes())
                    for p in parts:
                        self.compiled(root, p, owner=target, modular=setting == "m")
                    self.link(root, ["drivers/foo.o"] + (parts if setting == "y" else []),
                              {"drivers/bar.o": ["drivers/bar.o"]} | ({target: parts} if setting == "m" else {}))
                self.prepare(); self.coverage()
                scope = self.scope()
                self.assertEqual({u.object for u in scope.units if "CONFIG_BTRFS_FS" in u.owners}, set(parts))
                self.assertNotIn("CONFIG_BTRFS_FS", scope.incomplete)
                self.assertEqual(scope.groups["CONFIG_BTRFS_FS"].module, "btrfs")
                record = (self.campaign / "membership.tsv").read_text()
                self.assertEqual("\tfs/btrfs/acl.c\tCONFIG_BTRFS_FS\tCONFIG_BTRFS_FS_POSIX_ACL\n" in record, acl)

    def test_wrapper_keys_on_actual_output_and_main_input(self):
        self.compiled(self.discovery, "drivers/bar.o", source="drivers/foo.c", modular=True)
        self.prepare()
        def invoke(src, *args):
            return subprocess.check_output([self.campaign / "clang", *args, self.linux / src], cwd=self.obj, text=True).splitlines()
        for i, target in enumerate(("bar.o", "foo.o"), 1):
            selected = invoke("drivers/foo.c", "-c", "-o", "drivers/" + target)
            self.assertIn(f"-fplugin-arg-kcfgtrace-id={i}", selected)
            self.assertIn(f"-fplugin-arg-kcfgtrace-receipt={self.campaign}/receipts/{i}", selected)
        for args in (("drivers/bar.c", "-c", "-o", "drivers/foo.o"), ("drivers/foo.c", "-E"),
                     ("drivers/foo.c", "-S", "-o", "foo.s"), ("drivers/foo.c", "-c", "-o", "outside/foo.o")):
            self.assertFalse(any(arg.startswith("-fplugin") for arg in invoke(*args)))
        self.assertTrue(invoke("init/init_task.c", "-E")[-1].endswith("/driver/bridge.c"))

    def test_bad_campaign_ids_do_not_name_probes(self):
        self.campaign.mkdir(); key = b"0a" * 32
        for raw in (key, key + b"\r\n", key.upper() + b"\n", key[1:] + b"\n"):
            (self.campaign / "campaign.id").write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "campaign.id"):
                DATA["read_campaign_id"](self.campaign)

    def test_effective_coverage_requires_source_receipt_and_probe_symbol(self):
        self.prepare()
        probe = DATA["probe_symbol"](DATA["read_campaign_id"](self.campaign))
        self.compiled(self.obj, "drivers/bar.o", modular=True, symbol=probe)
        (self.campaign / "receipts/2").write_text("8\n")
        self.coverage()
        self.assertEqual((self.campaign / "coverage.tsv").read_text(), "1\t0\n2\t0\n")
        (self.campaign / "receipts/1").write_text("3\n")
        self.compiled(self.obj, "drivers/foo.o", symbol=probe, source="drivers/alternate.c")
        self.coverage()
        self.assertEqual((self.campaign / "coverage.tsv").read_text(), "1\t3\n2\t0\n")
        self.assertIn("CONFIG_FOO", self.scope().incomplete)
        self.compiled(self.obj, "drivers/foo.o", symbol=probe)
        self.coverage()
        self.assertEqual((self.campaign / "coverage.tsv").read_text(), "1\t3\n2\t8\n")
        self.assertNotIn("CONFIG_FOO", self.scope().incomplete)
        self.assertEqual(json.loads((self.campaign / "build.json").read_text())["release"], "test-profile")

    def test_one_object_contributes_to_both_directory_and_target_selectors(self):
        (self.linux / "Kbuild").write_text("obj-$(CONFIG_BUS) += drivers/\n")
        self.base.write_text(self.base.read_text() + "CONFIG_BUS=y\n")
        for tree in (self.discovery, self.obj):
            (tree / ".config").write_bytes(self.base.read_bytes())
        self.reviewed()
        scope = self.scope()
        self.assertEqual([u.owners for u in scope.units], [("CONFIG_BAR", "CONFIG_BUS"), ("CONFIG_BUS", "CONFIG_FOO")])
        self.assertTrue(all(g.module == "-" for g in scope.groups.values()))
        (self.plan / "modules-load.late").write_text("")
        (self.campaign / "receipts/1").unlink()
        self.coverage()
        for symbol, before in (("CONFIG_BAR", "m"), ("CONFIG_BUS", "y"), ("CONFIG_FOO", "y")):
            with self.subTest(symbol=symbol):
                (self.plan / "changes.tsv").write_text(f"{symbol}\t{before}\tn\n")
                result = self.validate_plan(check=False)
                if symbol == "CONFIG_FOO":
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertIn(f"unauthorized configuration change: {symbol}", result.stderr)

    def test_second_pass_added_member_vetoes_group_not_other_verified_sites(self):
        self.prepare()
        probe = DATA["probe_symbol"](DATA["read_campaign_id"](self.campaign))
        self.compiled(self.obj, "drivers/bar.o", modular=True, symbol=probe)
        (self.campaign / "receipts/1").write_text("3\n")
        self.compiled(self.obj, "drivers/extra.o", owner="drivers/bar.o", modular=True)
        self.coverage()
        self.assertNotIn("CONFIG_BAR", self.scope().incomplete)  # Stale, not linked.
        (self.obj / "drivers/bar.mod").write_text("drivers/bar.o\ndrivers/extra.o\n")
        self.coverage()
        self.assertIn("CONFIG_BAR", self.scope().incomplete)
        self.assertIn("drivers/extra.o", (self.campaign / "coverage-gaps.tsv").read_text())
        self.assertEqual((self.campaign / "coverage.tsv").read_text(), "1\t3\n2\t0\n")

    def test_external_config_reference_is_a_veto_not_an_owner(self):
        self.prepare("--default-policy", "keep")
        cmd = self.obj / "drivers/.bar.o.cmd"; command = cmd.read_text()
        for key in ("FOO", "foo.h"):
            with self.subTest(key=key):
                cmd.write_text(command + f"deps_drivers/bar.o := $(wildcard include/config/{key})\n")
                self.coverage()
                self.assertIn("drivers/bar.o", (self.campaign / "coverage-gaps.tsv").read_text())
                self.assertIn("CONFIG_FOO", self.scope().incomplete)
                self.assertEqual(self.scope().units[0].owners, ("CONFIG_BAR",))
        cmd.write_text(command + "deps_drivers/bar.o := $(wildcard include/config/FOO_OTHER)\n")
        self.coverage()
        self.assertNotIn("CONFIG_FOO", self.scope().incomplete)

    def reviewed(self):
        self.prepare()
        probe = DATA["probe_symbol"](DATA["read_campaign_id"](self.campaign))
        for i, name in enumerate(("bar", "foo"), 1):
            self.compiled(self.obj, f"drivers/{name}.o", modular=name == "bar", symbol=probe)
            (self.campaign / "receipts" / str(i)).write_text("1\n")
        self.coverage()
        self.plan.mkdir()
        shutil.copyfile(self.campaign / "campaign.id", self.plan / "campaign.id")
        (self.plan / "changes.tsv").write_text("CONFIG_BAR\tm\tn\nCONFIG_FOO\ty\tm\n")
        (self.plan / "modules-load.late").write_text("foo\n")

    def test_plan_validation_uses_reviewed_metadata_only(self):
        self.reviewed(); self.validate_plan()
        (self.plan / "requested.config").write_text('CONFIG_MODULES=n\nCONFIG_FOO=n\nCONFIG_NAME="other"\n')
        self.validate_plan()
        (self.plan / "changes.tsv").write_text("CONFIG_BAR\ty\tn\nCONFIG_FOO\ty\tm\n")
        self.assertIn("unauthorized configuration change: CONFIG_BAR", self.validate_plan(check=False).stderr)

    def test_candidate_honors_archived_policies_and_only_defers_named_modules(self):
        self.reviewed()
        manifest = self.campaign / "scope.tsv"
        current = "1\tCONFIG_BAR\tbar\tauto\tdrivers/bar.c\n2\tCONFIG_FOO\tfoo\tauto\tdrivers/foo.c\n"
        manifest.write_text(current.replace("\tbar\tauto\t", "\tbar\tdrop\t").replace("\tfoo\tauto\t", "\tfoo\tdefer\t"))
        self.validate_plan()
        for name, rule in (("foo", "drop"), ("foo", "keep"), ("bar", "defer"), ("bar", "keep")):
            with self.subTest(name=name, rule=rule):
                manifest.write_text(current.replace(f"\t{name}\tauto\t", f"\t{name}\t{rule}\t"))
                self.assertIn(f"unauthorized configuration change: CONFIG_{name.upper()}", self.validate_plan(check=False).stderr)
        manifest.write_text(current.replace("\tfoo\tauto\t", "\t-\tauto\t"))
        self.assertIn("unauthorized configuration change: CONFIG_FOO", self.validate_plan(check=False).stderr)

    def test_candidate_preserves_capture_attribution_and_board_policy(self):
        self.reviewed()
        self.assertIn("target architecture", self.validate_plan(arch="arm64", check=False).stderr)
        (self.plan / "campaign.id").write_text("0" * 64 + "\n")
        self.assertIn("different capture", self.validate_plan(check=False).stderr)
        shutil.copyfile(self.campaign / "campaign.id", self.plan / "campaign.id")
        (self.campaign / "coverage.tsv").write_text("1\t1\n")
        self.assertIn("unauthorized configuration change: CONFIG_FOO", self.validate_plan(check=False).stderr)
        (self.plan / "changes.tsv").write_text("CONFIG_BAR\tm\tn\nCONFIG_NAME\ty\tn\n")
        self.assertIn("unauthorized configuration change: CONFIG_NAME", self.validate_plan(check=False).stderr)
        (self.plan / "changes.tsv").write_text("CONFIG_BAR\tm\tn\n")
        f = self.campaign / "scope.tsv"; f.write_text(f.read_text() + "incomplete\tCONFIG_BAR\n")
        self.assertIn("unauthorized configuration change: CONFIG_BAR", self.validate_plan(check=False).stderr)

    def test_manual_and_forced_edits_can_override_policy(self):
        self.reviewed(); changes = self.plan / "changes.tsv"
        changes.write_text("CONFIG_BAR\tm\ty\nCONFIG_FOO\ty\tm\nCONFIG_EXTRA\tn\ty\n")
        (self.plan / "overrides.tsv").write_text("CONFIG_BAR\ty\tmanual\nCONFIG_FOO\tm\tforced\n"
                                                "CONFIG_MODULES\ty\tforced\nCONFIG_EXTRA\ty\tmanual\n")
        self.assertIn("invalid deferred-module list", self.validate_plan(check=False).stderr)
        (self.plan / "modules-load.late").write_text(""); self.validate_plan()
        changes.write_text("CONFIG_BAR\tm\ty\nCONFIG_FOO\ty\tm\n")
        self.assertIn("explicit setting missing from reviewed changes: CONFIG_EXTRA=y", self.validate_plan(check=False).stderr)

    def test_automatic_deferral_requires_module_support_in_reviewed_plan(self):
        self.reviewed(); changes = self.plan / "changes.tsv"
        (self.plan / "overrides.tsv").write_text("CONFIG_MODULES\tn\tforced\n")
        changes.write_text(changes.read_text() + "CONFIG_MODULES\ty\tn\n")
        self.assertIn("unauthorized configuration change: CONFIG_FOO", self.validate_plan(check=False).stderr)
        changes.write_text("CONFIG_BAR\tm\tn\nCONFIG_MODULES\ty\tn\n")
        self.assertIn("invalid deferred-module list", self.validate_plan(check=False).stderr)
        (self.plan / "modules-load.late").write_text(""); self.validate_plan()

    def test_candidate_requires_consistent_tristate_overrides_and_unique_deltas(self):
        self.reviewed(); overrides = self.plan / "overrides.tsv"
        for row, error in (("bad\tm\tmanual", "invalid explicit setting"), ("CONFIG_FOO\tm\tauto", "invalid explicit setting"),
                           ("CONFIG_NAME\tn\tforced", "invalid explicit setting"), ("CONFIG_FOO\tx\tforced", "invalid explicit setting"),
                           ("CONFIG_FOO\ty\tforced\nCONFIG_FOO\ty\tmanual", "invalid explicit setting"),
                           ("CONFIG_FOO\tn\tmanual", "unauthorized configuration change"),
                           ("CONFIG_EXTRA\ty\tforced", "explicit setting missing")):
            with self.subTest(row=row):
                overrides.write_text(row + "\n"); self.assertIn(error, self.validate_plan(check=False).stderr)
        overrides.write_text("CONFIG_EXTRA\tn\tforced\n"); self.validate_plan()
        delta = self.plan / "changes.tsv"; delta.write_text(delta.read_text() + "CONFIG_BAR\tm\tn\n")
        self.assertIn("unauthorized configuration change: CONFIG_BAR", self.validate_plan(check=False).stderr)

    def test_candidate_requires_the_reviewed_deferred_modules(self):
        self.reviewed()
        for late in ("", "other\n", "foo\nfoo\n", "foo\nother\n"):
            with self.subTest(late=late):
                (self.plan / "modules-load.late").write_text(late)
                self.assertIn("invalid deferred-module list", self.validate_plan(check=False).stderr)


if __name__ == "__main__":
    unittest.main()
