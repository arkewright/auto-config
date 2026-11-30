import runpy
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

inspect_build = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/build_objects.py"))["inspect_build"]
AR = shutil.which("llvm-ar") or shutil.which("ar")


@unittest.skipUnless(AR, "requires an archiver with thin archive support")
class BuildObjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="build objects ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.linux = self.root / "source"
        self.obj = self.root / "output"
        self.linux.mkdir()
        self.obj.mkdir()
        self.write("modules.order", "")

    def write(self, relative, data="", *, root=None):
        path = (root or self.obj) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        return path

    def compiled(self, output, source, *, owner=None, modname=None, dependencies=(), legacy=False):
        target = self.write(output, "object bytes")
        source = shlex.quote(str(source))
        flags = []
        for key, value in (("KBUILD_MODFILE", owner), ("KBUILD_MODNAME", modname)):
            if value is not None:
                flags.append(shlex.quote(f'-D{key}="{value}"'))
        tag = "cmd" if legacy else "savedcmd"
        cmd = f"{tag}_{output} := clang {' '.join(flags)} -DCONFIG_NOT_A_REBUILD_CUE -c -o {output} {source}\n"
        cmd += f"source_{output} := {shlex.split(source)[0]}\n\ndeps_{output} := \\\n"
        for dependency in dependencies:
            cmd += f"    $(wildcard include/config/{dependency}) \\\n"
        cmd += "\nother_target: $(wildcard include/config/NOT_A_REBUILD_CUE)\n"
        target.with_name(f".{target.name}.cmd").write_text(cmd)
        return target

    def archive(self, name, *objects):
        path = self.obj / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        subprocess.run([AR, "rcPST", name, *objects], cwd=self.obj, check=True, capture_output=True)

    def linked(self, archive="vmlinux.a", *libraries, output="vmlinux.o"):
        self.write(f".{output}.cmd", f"savedcmd_{output} := ld -r -o {output} --whole-archive {archive} "
                                    f"--no-whole-archive --start-group {' '.join(libraries)} --end-group\n")

    def inspect(self):
        return inspect_build(self.linux, self.obj, AR)

    def test_only_final_members_with_path_qualified_builtin_owners(self):
        files = {
            "drivers/left/core.o": ("left/main.c", "drivers/left/driver-name"),
            "drivers/left/enabled.o": ("left/optional.c", "drivers/left/driver-name"),
            "drivers/left/old.o": ("left/stale.c", "drivers/left/driver-name"),
            "drivers/right/core.o": ("right/main.c", "drivers/right/driver_name"),
            "drivers/left/shared.o": ("left/shared.c", "drivers/left/driver-name drivers/left/second"),
            "init/default.o": ("init/default.c", "init/default"),
        }
        for output, (src, owner) in files.items():
            self.compiled(output, self.write(src, root=self.linux), owner=owner, modname="driver_name")
        self.archive("drivers/left/built-in.a", "drivers/left/core.o", "drivers/left/enabled.o", "drivers/left/shared.o")
        self.archive("vmlinux.a", "drivers/left/built-in.a", "drivers/right/core.o", "init/default.o")
        self.archive("drivers/spare/lib.a", "drivers/left/old.o")
        self.write("drivers/left/old.mod", "drivers/left/old.o\n")
        self.linked()

        result = self.inspect()
        self.assertEqual(result.modules, set())
        self.assertEqual(result.unresolved, set())
        self.assertEqual(result.members, {
            "drivers/left/driver-name.o": {"drivers/left/core.o", "drivers/left/enabled.o", "drivers/left/shared.o"},
            "drivers/left/second.o": {"drivers/left/shared.o"},
            "drivers/right/driver_name.o": {"drivers/right/core.o"},
            "init/default.o": {"init/default.o"},
        })
        self.assertEqual(result.sources, {output: src for output, (src, _) in files.items() if not output.endswith("old.o")})

    def test_module_manifests_override_modname_and_can_share_objects(self):
        self.compiled("kernel/base.o", self.write("kernel/base.c", root=self.linux), owner="kernel/base")
        self.compiled("m/shared.o", self.write("m/shared.c", root=self.linux), modname="first:second:driver")
        self.compiled("m/on.o", self.write("m/on.c", root=self.linux), modname="first")
        self.compiled("m/off.o", self.write("m/off.c", root=self.linux), modname="first")
        self.compiled("z/driver.o", self.write("z/driver.c", root=self.linux), modname="driver", legacy=True)
        self.write("modules.order", "m/first.o\n./m/second.ko\nz/driver.o\n")
        self.write("m/first.mod", "m/shared.o\nm/on.o\n")
        self.write("m/second.mod", "m/shared.o\nundefined_symbol _other_symbol\n")
        self.write("z/driver.mod", "z/driver.o\n")
        self.archive("vmlinux.a", "kernel/base.o", "m/shared.o")
        self.linked()

        result = self.inspect()
        self.assertEqual(result.modules, {"m/first.o", "m/second.o", "z/driver.o"})
        self.assertEqual(result.members, {
            "kernel/base.o": {"kernel/base.o"},
            "m/first.o": {"m/shared.o", "m/on.o"},
            "m/second.o": {"m/shared.o"},
            "m/shared.o": {"m/shared.o"},
            "z/driver.o": {"z/driver.o"},
        })
        self.assertNotIn("m/off.o", result.sources)
        self.assertEqual(result.unresolved, {"m/shared.o"})

    def test_sources_and_rebuild_cues_require_matching_records(self):
        self.compiled("built/different.o", self.write("src/exact.c", root=self.linux), owner="built/different",
                      dependencies=("FEATURE", "old/style.h"))
        self.compiled("built/generated.o", self.write("built/generated.c"), owner="built/generated")
        self.compiled("built/asm.o", self.write("src/exact.S", root=self.linux), owner="built/asm")
        self.compiled("built/outside.o", self.write("out.c", root=self.root), owner="built/outside")
        self.compiled("built/unproven.o", self.write("built/unproven.c", root=self.linux), modname="unproven")
        self.write("built/.unproven.o.cmd", "savedcmd_built/other.o := clang -c -o built/other.o /wrong.c\n")
        self.write("built/no-command.o", "object bytes")
        self.write("built/no-command.c", root=self.linux)
        self.compiled("built/missing.o", self.write("src/missing.c", root=self.linux), owner="built/missing")
        self.compiled("built/relative.o", "../source/src/exact.c", owner="built/relative")
        paths = ("built/different.o", "built/generated.o", "built/asm.o", "built/outside.o", "built/unproven.o",
                 "built/no-command.o", "built/missing.o", "built/relative.o")
        self.archive("vmlinux.a", *paths)
        self.linked()
        (self.obj / "built/missing.o").unlink()

        result = self.inspect()
        expected = dict.fromkeys(paths)
        expected.update({"built/different.o": "src/exact.c", "built/relative.o": "src/exact.c"})
        self.assertEqual(result.sources, expected)
        self.assertEqual(result.references, {path: set() for path in paths} |
                         {"built/different.o": {"CONFIG_FEATURE", "CONFIG_OLD_STYLE"}})
        self.assertEqual(result.unresolved, {"built/no-command.o", "built/unproven.o"})
        for path in result.unresolved:
            self.assertEqual(result.members[path], {path})

    def test_explicit_legacy_link_archives_and_disabled_modules(self):
        self.compiled("drivers/default.o", self.write("drivers/default.c", root=self.linux), owner="drivers/default")
        self.compiled("extras/sub/lib.o", self.write("unrelated/name.c", root=self.linux), owner="extras/sub/lib")
        self.archive("drivers/built-in.a", "drivers/default.o")
        self.archive("extras/lib.a", "extras/sub/lib.o")
        self.linked("drivers/built-in.a", "extras/lib.a", output="vmlinux")
        self.write(".config", "# CONFIG_MODULES is not set\n")
        self.write("modules.order", "stale/mod.ko\n")

        result = self.inspect()
        self.assertEqual(result.modules, set())
        self.assertEqual(result.sources, {"drivers/default.o": "drivers/default.c", "extras/sub/lib.o": "unrelated/name.c"})
        (self.obj / "modules.order").unlink()
        self.assertEqual(self.inspect(), result)

    def test_nested_standalone_flags_cannot_prove_a_different_parent(self):
        output = "lib/crypto/x86/blake2s-core.o"
        source = self.write("lib/crypto/x86/blake2s-core.c", root=self.linux)
        self.compiled(output, source, owner="lib/crypto/blake2s-core", modname="blake2s_core")
        self.archive("vmlinux.a", output)
        self.linked()

        result = self.inspect()
        self.assertEqual(result.members, {output: {output}})
        self.assertEqual(result.unresolved, {output})

    def test_in_tree_generated_c_is_not_a_source_unit(self):
        self.obj = self.linux
        self.write("modules.order")
        generated = self.write("drivers/built/generated.c")
        self.write("drivers/built/.generated.c.cmd", "savedcmd_drivers/built/generated.c := tools/generator\n")
        self.compiled("drivers/built/generated.o", generated, owner="drivers/built/generated")
        self.archive("vmlinux.a", "drivers/built/generated.o")
        self.linked()
        self.assertEqual(self.inspect().sources, {"drivers/built/generated.o": None})

    def test_incomplete_roots_fail_closed(self):
        self.write("kernel/base.o", "object bytes")
        self.archive("vmlinux.a", "kernel/base.o")
        with self.assertRaisesRegex(ValueError, "missing final archive inputs"):
            self.inspect()
        self.linked("vmlinux.a", "missing/lib.a")
        with self.assertRaisesRegex(ValueError, "cannot list linked archive"):
            self.inspect()
        self.linked()
        (self.obj / "modules.order").unlink()
        with self.assertRaisesRegex(ValueError, "modules.order"):
            self.inspect()
        self.write("modules.order", "m/missing.o\n")
        with self.assertRaisesRegex(ValueError, "missing.mod"):
            self.inspect()
        self.write("m/missing.mod", "")
        with self.assertRaisesRegex(ValueError, "empty module membership"):
            self.inspect()
        self.write("m/missing.mod", "../../outside.o\n")
        with self.assertRaisesRegex(ValueError, "invalid .o input"):
            self.inspect()


if __name__ == "__main__":
    unittest.main()
