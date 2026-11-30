import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / ".env.example").read_text()


class PublicEntryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.work = self.base / "trial"
        self.deps = self.base / "sources"
        self.host = self.base / "host"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.file = self.base / "my settings.env"
        self.log = self.base / "calls"
        self.env = {"HOME": str(self.base), "PATH": f"{self.bin}:{os.environ['PATH']}",
                    "GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_NOSYSTEM": "1", "LOG": str(self.log)}

    def settings(self, **values):
        values = {"DEPS": self.deps, "WORK": self.work, "HOST_BUILD": self.host, "PYTHON": sys.executable, **values}
        content = TEMPLATE
        for name, value in values.items():
            setting = ("(" + shlex.join(value) + ")") if isinstance(value, list) else shlex.quote(str(value))
            content, count = re.subn(rf"^{name}=.*$", lambda _, line=f"{name}={setting}": line, content, flags=re.MULTILINE)
            self.assertEqual(count, 1, name)
        self.file.write_text(content)

    def cli(self, *args, settings=True, entry=ROOT / "kcfg", success=True):
        result = subprocess.run([entry, *(["--env", self.file.name] if settings else []), *args], cwd=self.base,
                                env=self.env, text=True, capture_output=True, check=False)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    @staticmethod
    def executable(path, code):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code)
        path.chmod(0o755)

    def sdk(self):
        prefix = self.deps / "llvm"
        for name in ("clang", "clang++", "ld.lld", "llvm-config"):
            self.executable(prefix / "bin" / name, f'#!/bin/sh\nprintf "%s\\n" "{prefix}/lib/cmake/llvm"\n')
        return prefix

    def test_copy_template_and_fetch_to_chosen_paths_without_exporting(self):
        project = self.base / "project"
        project.mkdir()
        entry = project / "kcfg"
        shutil.copy2(ROOT / "kcfg", entry)
        self.assertIn("--build-kernel", self.cli("--help", settings=False, entry=entry).stdout)
        self.assertIn(".env.example", self.cli("--init-deps", settings=False, entry=entry, success=False).stderr)
        origin = self.base / "upstream"
        origin.mkdir()
        def git(*args):
            subprocess.run(["git", *args], cwd=origin, env=self.env, capture_output=True, check=True)
        git("init", "-b", "board")
        (origin / "llvm").mkdir()
        for name in ("Makefile", "llvm/CMakeLists.txt", "CMakeLists.txt"):
            (origin / name).touch()
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture")
        dest = self.base / "board sources" / "linux"
        def configure(ref):
            self.settings(LINUX_SRC=dest, LINUX_URL=origin.as_uri(), LLVM_URL=origin.as_uri(), FTXUI_URL=origin.as_uri(),
                          LINUX_REF=ref, LLVM_REF=ref, FTXUI_REF=ref)
            shutil.copy2(self.file, project / ".env")
        configure("board")
        self.cli("--init-deps", entry=entry, settings=False)
        for file in (dest / "Makefile", self.deps / "llvm-project/llvm/CMakeLists.txt", self.deps / "ftxui/CMakeLists.txt"):
            self.assertTrue(file.is_file())
        (dest / ".git").rename(self.base / "git-metadata")
        (dest / "Makefile").write_text("local edits\n")
        configure("does-not-exist")
        self.cli("--init-deps", entry=entry, settings=False)
        self.assertEqual((dest / "Makefile").read_text(), "local edits\n")

    def test_toolchain_build_or_reuse_and_cmake_argument_boundaries(self):
        prefix = self.sdk()
        cmakedir = prefix / "lib/cmake/llvm"
        self.executable(self.bin / "cmake", f'''#!{sys.executable} -I
import json, os, sys
from pathlib import Path
with open(os.environ['LOG'], 'a') as stream:
    print(json.dumps(sys.argv[1:]), file=stream)
if '--build' in sys.argv and 'install' in sys.argv:
    path = Path({str(prefix / 'bin/llvm-config')!r})
    if not path.exists(): path.symlink_to('clang')
''')
        tui = self.base / "installed tui"
        sysroot = self.base / "sysroot"
        self.settings(LLVM_PREFIX=os.path.relpath(prefix, ROOT), FTXUI_DIR=tui, SYSROOT=sysroot,
                      TOOLS_CMAKE_ARGS=["-DFLAG=two words"])
        self.cli("--build-tools")
        cfg, build = [json.loads(line) for line in self.log.read_text().splitlines()]
        for arg in (f"-Dftxui_DIR={tui}", "-DFTXUI_SOURCE_DIR=", f"-DLLVM_DIR={cmakedir}", "-DFLAG=two words",
                    f"-DCMAKE_SYSROOT={sysroot}", f"-DCMAKE_CXX_COMPILER={prefix}/bin/clang++"):
            self.assertIn(arg, cfg)
        self.assertEqual(build[:2], ["--build", str(self.host)])
        (prefix / "bin/llvm-config").unlink()
        self.log.unlink()
        source = self.base / "custom llvm"
        self.settings(LLVM_SRC=source, JOBS=3, LLVM_CMAKE_ARGS=["-DCUSTOM=list;with;semicolons"])
        self.cli("--build-tools")
        bootstrap, install, host, _ = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertIn(str(source / "llvm"), bootstrap)
        self.assertIn("-DCUSTOM=list;with;semicolons", bootstrap)
        self.assertIn(f"-DCMAKE_INSTALL_PREFIX={prefix}", bootstrap)
        self.assertEqual(install[-4:], ["--parallel", "3", "--target", "install"])
        self.assertIn(f"-DFTXUI_SOURCE_DIR={self.deps}/ftxui", host)
        self.assertFalse((self.deps / "llvm-project").exists())

    def kernel_source(self):
        linux = self.deps / "linux"
        (linux / "arch/riscv/boot/dts").mkdir(parents=True)
        (linux / "Makefile").write_text('''SRCARCH := $(if $(filter x86_64 i386,$(ARCH)),x86,$(ARCH))
allyesconfig:
\t@test "$(origin KCONFIG_ALLCONFIG)" = undefined && test ! -f "$(O)/.config"
\t@printf '%s\\n' CONFIG_TRIM_UNUSED_KSYMS=y CONFIG_BOARD=y > "$(O)/.config"
olddefconfig:
\t@test -f "$(O)/.config"
\t@printf '%s\\n' CONFIG_NORMALIZED=y >> "$(O)/.config"
bzImage Image vmlinuz.efi:
\t@mkdir -p "$(O)/arch/$(SRCARCH)/boot" "$(O)/include/config"
\t@printf '%s\\n' "$(KCFLAGS)" > "$(O)/arch/$(SRCARCH)/boot/$@"
\t@printf '6.12%s\\n' "$(LOCALVERSION)" > "$(O)/include/config/kernel.release"
modules dtbs:
\t@printf '%s\\n' $@ >> "$(LOG)"
\t@if test "$@" = modules && test -x scripts/profile-build; then \\
\t    scripts/profile-build "$(O)" "$(CC)" "$(LLVM)llvm-ar" "$(ARCH)" "$(KCFLAGS)" "$(MAKECMDGOALS)" "$(M)" "$(MO)"; \\
\tfi
modules_install:
\t@mkdir -p "$(MODLIB)"; touch "$(MODLIB)/modules.order"
dtbs_install:
\t@mkdir -p "$(INSTALL_DTBS_PATH)/board"; touch "$(INSTALL_DTBS_PATH)/board/test.dtb"
''')
        self.executable(linux / "scripts/config", f'''#!{sys.executable} -I
import sys
from pathlib import Path
_, _, name, *args = sys.argv
p = Path(name)
lines = p.read_text().splitlines()
for opt, key in zip(args[::2], args[1::2]):
    lines = [line for line in lines if not line.startswith('CONFIG_' + key + '=')]
    lines.append('CONFIG_' + key + '=y' if opt == '-e' else '# CONFIG_' + key + ' is not set')
p.write_text('\\n'.join(lines) + '\\n')
''')

    def test_native_config_edits_and_default_targets_in_one_archive(self):
        self.sdk()
        self.kernel_source()
        self.env["KCONFIG_ALLCONFIG"] = "ambient-fragment"
        self.settings(CONFIG_OPTIONS=["--disable", "BOARD"], KBUILD_ARGS=["KCFLAGS=-O2 -g0"])
        self.cli("--build-kernel", "baseline")
        out = self.work / "baseline"
        self.assertIn("CONFIG_TRIM_UNUSED_KSYMS=y", (out / "allyes.config").read_text())
        config = (out / ".config").read_text().splitlines()
        for item in ("CONFIG_MODULES=y", "CONFIG_TRACEPOINTS=y", "# CONFIG_TRIM_UNUSED_KSYMS is not set",
                     "# CONFIG_BOARD is not set", "CONFIG_NORMALIZED=y"):
            self.assertIn(item, config)
        with tarfile.open(self.work / "packages/kernel-baseline.tar.gz") as bundle:
            root, release = "kernel-baseline", "6.12-kcfg-baseline"
            self.assertFalse(any("/dtbs/" in n for n in bundle.getnames()))
            self.assertIn(f"{root}/lib/modules/{release}/modules.order", bundle.getnames())
            self.assertEqual(bundle.extractfile(f"{root}/boot/vmlinuz-{release}").read(), b"-O2 -g0\n")
        self.assertTrue((out / "kernel/arch/x86/boot/bzImage").is_file())
        self.assertEqual(self.log.read_text().splitlines(), ["modules"])

    def profile_source(self):
        self.kernel_source()
        llvm = self.sdk()
        ar = shutil.which("llvm-ar") or shutil.which("ar")
        (llvm / "bin/llvm-ar").symlink_to(ar)
        self.executable(llvm / "bin/clang", f'''#!{sys.executable} -I
import sys
from pathlib import Path
args = sys.argv[1:]
if '-c' in args:
    target = Path(args[args.index('-o') + 1])
    receipt = next((a.partition('=')[2] for a in args if a.startswith('-fplugin-arg-kcfgtrace-receipt=')), None)
    if receipt:
        header = Path(args[args.index('-include') + 1])
        probe = header.read_text().splitlines()[-1].split()[-1]
        Path(receipt).write_text('2\\n')
        target.write_text('profiled ' + probe)
    else:
        target.write_text('plain')
''')
        self.executable(llvm / "bin/llvm-nm", f'''#!{sys.executable} -I
import sys
from pathlib import Path
assert sys.argv[1:3] == ['--undefined-only', '--print-file-name']
for target in sys.argv[3:]:
    kind, _, probe = Path(target).read_text().partition(' ')
    if kind == 'profiled':
        print(f'{{target}}: U {{probe}}')
''')
        drivers = self.deps / "linux/drivers"
        drivers.mkdir()
        for name in ("left", "right", "stale"):
            (drivers / f"{name}.c").write_text(f"void {name}(void) {{}}\n")
        (drivers / "Kbuild").write_text("""obj-$(CONFIG_LEFT) += left.o
obj-$(CONFIG_RIGHT) += right.o
obj-$(CONFIG_STALE) += stale.o
""")
        seed = self.base / "profile.config"
        seed.write_text("CONFIG_MODULES=y\nCONFIG_TRACEPOINTS=y\nCONFIG_LEFT=y\nCONFIG_RIGHT=m\nCONFIG_STALE=y\n")
        self.profile_log = self.base / "profile-calls"
        self.env["PROFILE_LOG"] = str(self.profile_log)
        self.executable(drivers.parent / "scripts/profile-build", f'''#!{sys.executable} -I
import json, os, shlex, subprocess, sys
from pathlib import Path
obj, cc, ar, arch, flags, goals, ext, extout = sys.argv[1:]
obj = Path(obj)
config = (obj / '.config').read_text()
cache = obj / 'mock-cache'
with open(os.environ['PROFILE_LOG'], 'a') as log:
    print(json.dumps([str(obj), cc, arch, flags, goals, ext, extout, config,
                      cache.read_text() if cache.exists() else None]), file=log)
if ext:
    sys.exit(0)
cache.write_text('built natively')
(obj / 'drivers').mkdir(exist_ok=True)
for name in ('left', 'right', 'stale'):
    target = f'drivers/{{name}}.o'
    source = Path.cwd() / f'drivers/{{name}}.c'
    owner = f'-DKBUILD_MODNAME="{{name}}"'
    mode = '-DMODULE' if name == 'right' else f'-DKBUILD_MODFILE="drivers/{{name}}"'
    command = [cc, owner, mode, '-c', '-o', target, str(source)]
    subprocess.run(command, cwd=obj, check=True)
    (obj / f'drivers/.{{name}}.o.cmd').write_text(f'savedcmd_{{target}} := {{shlex.join(command)}}\\n')
subprocess.run([ar, 'rcST', 'vmlinux.a', 'drivers/left.o'], cwd=obj, check=True)
(obj / 'vmlinux.o').write_text('linked')
(obj / '.vmlinux.o.cmd').write_text('savedcmd_vmlinux.o := ld -r -o vmlinux.o --whole-archive '
                                     'vmlinux.a --no-whole-archive --start-group --end-group\\n')
(obj / 'modules.order').write_text('drivers/right.o\\n')
(obj / 'drivers/right.mod').write_text('drivers/right.o\\n')
(obj / 'drivers/right.ko').write_text('module')
''')
        return llvm, seed

    def profile_calls(self):
        return [json.loads(line) for line in self.profile_log.read_text().splitlines()]

    def test_profile_entry_builds_and_instruments_only_linked_units(self):
        llvm, seed = self.profile_source()
        self.settings(KERNEL_CONFIG=seed, INVENTORY_POLICY="keep", KBUILD_ARGS=["KCFLAGS=-O2 -g0"])
        self.cli("--build-kernel", "profile")
        profile = self.work / "profile"
        discovery, kernel, campaign = (profile / name for name in ("discovery", "kernel", "campaign"))
        config = seed.read_text() + "CONFIG_NORMALIZED=y\n"
        first, second, collector = self.profile_calls()
        native = str(llvm / "bin/clang")
        settings = ["x86_64", "-O2 -g0", "bzImage modules", "", "", config, None]
        self.assertEqual(first, [str(discovery), native, *settings])
        self.assertEqual(second, [str(kernel), str(campaign / "clang"), *settings])
        self.assertEqual(collector[:8], [str(kernel), native, "x86_64", "-O2 -g0", "modules",
                                          str(ROOT / "driver"), str(profile / "driver"), config])
        self.assertEqual((campaign / "scope.tsv").read_text().splitlines(), [
            "KCFG-SCOPE\t2",
            "unit\t1\tdrivers/left.o\tdrivers/left.c", "owner\t1\tCONFIG_LEFT\tleft\tkeep",
            "unit\t2\tdrivers/right.o\tdrivers/right.c", "owner\t2\tCONFIG_RIGHT\tright\tkeep",
            "incomplete\tCONFIG_STALE",
        ])
        self.assertEqual((campaign / "coverage.tsv").read_text(), "1\t2\n2\t2\n")
        for name in ("left", "right", "stale"):
            self.assertEqual((discovery / f"drivers/{name}.o").read_text(), "plain")
        self.assertEqual((kernel / "drivers/stale.o").read_text(), "plain")
        self.assertEqual([p.name for p in (self.work / "packages").iterdir()], ["kernel-profile.tar.gz"])
        release = (kernel / "include/config/kernel.release").read_text().strip()
        with tarfile.open(self.work / "packages/kernel-profile.tar.gz") as bundle:
            self.assertIn(f"kernel-profile/boot/vmlinuz-{release}", bundle.getnames())

    def test_profile_refreshes_only_a_proven_compatible_baseline_in_private(self):
        _, seed = self.profile_source()
        for case in ("compatible", "no provenance", "different native arguments", "different effective config"):
            with self.subTest(case=case):
                self.work = self.base / case.replace(" ", "-")
                self.profile_log.unlink(missing_ok=True)
                self.settings(KERNEL_CONFIG=seed)
                self.cli("--build-kernel", "baseline")
                baseline = self.work / "baseline/kernel"
                cache = baseline / "mock-cache"
                cache.write_text("existing baseline objects")
                if case == "no provenance":
                    (baseline.parent / ".kcfg-build-context").unlink()
                elif case == "different native arguments":
                    self.settings(KERNEL_CONFIG=seed, KBUILD_ARGS=["KCFLAGS=-O2 -g0"])
                elif case == "different effective config":
                    self.settings(KERNEL_CONFIG=seed, CONFIG_OPTIONS=["-e", "FIXTURE_EXTRA"])
                self.cli("--build-kernel", "profile")
                _, first, second, collector = self.profile_calls()
                discovery = self.work / "profile/discovery"
                self.assertEqual(first[0], str(discovery))
                self.assertEqual(first[-1], "existing baseline objects" if case == "compatible" else None)
                self.assertEqual(cache.read_text(), "existing baseline objects")
                self.assertEqual((discovery / cache.name).read_text(), "built natively")
                self.assertEqual(second[0], collector[0])
                self.assertNotEqual(second[0], first[0])

    def test_riscv_selects_image_and_device_trees_by_changing_arch_only(self):
        self.sdk()
        self.kernel_source()
        self.settings(ARCH="riscv")
        self.cli("--build-kernel", "baseline")
        self.assertTrue((self.work / "baseline/kernel/arch/riscv/boot/Image").is_file())
        self.assertEqual(set(self.log.read_text().splitlines()), {"modules", "dtbs"})
        with tarfile.open(self.work / "packages/kernel-baseline.tar.gz") as bundle:
            self.assertIn("kernel-baseline/boot/dtbs/6.12-kcfg-baseline/board/test.dtb", bundle.getnames())

    def test_supplied_config_only_uses_olddefconfig_and_selected_image(self):
        self.sdk()
        self.kernel_source()
        seed = self.base / "vendor.config"
        initial = b"CONFIG_BOARD=y\n# CONFIG_MODULES is not set\n"
        seed.write_bytes(initial)
        self.settings(KERNEL_CONFIG=seed, ARCH="arm64", KERNEL_TARGETS=["vmlinuz.efi"],
                      KERNEL_IMAGE="arch/arm64/boot/vmlinuz.efi", PACKAGE_DIR=self.base / "dist", PACKAGE_NAME="vendor")
        self.cli("--build-kernel", "baseline")
        self.assertFalse((self.work / "baseline/allyes.config").exists())
        self.assertEqual(seed.read_bytes(), initial)
        self.assertEqual((self.work / "baseline/.config").read_bytes(), initial + b"CONFIG_NORMALIZED=y\n")
        with tarfile.open(self.base / "dist/vendor-baseline.tar.gz") as bundle:
            self.assertFalse(any("/dtbs/" in n or "/modules/" in n for n in bundle.getnames()))
        self.assertFalse(self.log.exists())

    def test_editor_and_batch_use_supplied_graph_without_exporting(self):
        self.executable(self.host / "processor/kcfg-plan", '#!/bin/sh\nprintf "%s\\n" "$@"\n')
        for tool in ("uv", "make"):
            self.executable(self.bin / tool, '#!/bin/sh\nprintf "%s\\n" "$0" >> "$LOG"\nexit 72\n')
        other, graph, locks = (self.base / name for name in ("second trace.tsv", "board graph.tsv", "locked.config"))
        self.settings(EXTRA_TRACES=[str(other)], DEPENDENCY_GRAPH=os.path.relpath(graph, ROOT), FORCE_CONFIG=locks,
                      KERNEL_CC="missing-fixture-compiler")
        expected = [str(self.work / "profile/campaign"), str(self.work / "trace.tsv"), str(self.work / "plan"),
                    "--graph", str(graph), "--force", str(locks), "--also", str(other)]
        prefix = self.deps / "llvm/bin"
        native = ["--kbuild", "-s", "--no-print-directory", "-C", str(self.deps / "linux"), "-j8", "ARCH=x86_64",
                  f"LLVM={prefix}/", f"HOSTCC={prefix}/clang", f"HOSTCXX={prefix}/clang++", "KBUILD_ABS_SRCTREE=1",
                  "LOCALVERSION=-kcfg-candidate", "CC=missing-fixture-compiler"]
        for options in ([], ["--batch"], ["--check-normalization"], ["--batch", "--check-normalization"],
                        ["--check-normalization", "--batch"]):
            with self.subTest(options=options):
                proc = self.cli("--plan", *options)
                self.assertEqual(proc.stdout.splitlines(), [*expected, *options, *native])
                self.assertEqual("--review" in proc.stderr, "--batch" not in options)
        for options in (["--unknown"], ["--batch", "--batch"], ["--check-normalization", "--check-normalization"]):
            with self.subTest(options=options):
                self.assertEqual(self.cli("--plan", *options, success=False).returncode, 2)
        self.assertFalse(self.log.exists())

    def test_plan_exports_from_capture_environment_when_graph_is_unspecified(self):
        self.executable(self.host / "processor/kcfg-plan", '#!/bin/sh\nprintf "%s\\n" "$@"\n')
        self.executable(self.bin / "uv", f'''#!{sys.executable} -I
import json, os, sys
from pathlib import Path
Path(os.environ['LOG']).write_text(json.dumps([sys.argv[1:], [os.environ[k] for k in ('ARCH', 'CC', 'LD', 'KCFLAGS')]]))
''')
        ld = self.base / "custom linker"
        self.settings(ARCH="riscv", KBUILD_ARGS=[f"LD={ld}", "KCFLAGS=-O2 -g0"])
        campaign = self.work / "profile/campaign"
        graph = campaign / "dependencies.tsv"
        recorded = self.work / "profile/kernel/include/config/auto.conf.cmd"
        recorded.parent.mkdir(parents=True)
        recorded.touch()
        for native in (True, False):
            with self.subTest(native=native):
                argv = self.cli("--plan", "--batch").stdout.splitlines()
                expected = [str(campaign), str(self.work / "trace.tsv"), str(self.work / "plan"),
                            "--graph", str(graph), "--batch", "--kbuild"]
                self.assertEqual(argv[:len(expected)], expected)
                self.assertIn("ARCH=riscv", argv[len(expected):])
                args, env = json.loads(self.log.read_text())
                self.assertEqual(args, ["run", "--script", str(ROOT / "scripts/export_graph.py"),
                                        "--linux", str(self.deps / "linux"), "--config", str(campaign / "baseline.config"),
                                        "--arch", "riscv", "--output", str(graph),
                                        *(["--kbuild-env", str(recorded)] if native else [])])
                self.assertEqual(env, ["riscv", str(self.deps / "llvm/bin/clang"), str(ld), "-O2 -g0"])
            if native:
                recorded.unlink()

    def candidate_source(self, linux):
        (linux / "drivers").mkdir(parents=True)
        (linux / "drivers/late.c").touch()
        (linux / "Makefile").write_text('''define run_target
printf '%s\\n' $@ >> "$(LOG)"; test "$(FAIL_TARGET)" != "$@"
endef
allow_late = $(filter CONFIG_ALLOW_LATE=y,$(file <$(O)/.config))
olddefconfig:
	@$(run_target)
	@while IFS= read -r line; do \\
	    case "$$line:$(allow_late)" in \\
	        CONFIG_LATE=m:) printf '%s\\n' CONFIG_HIDDEN_DEFAULT=y '# CONFIG_LATE is not set' ;; \\
	        *) printf '%s\\n' "$$line" ;; \\
	    esac; \\
	done < "$(O)/.config" > "$(O)/.config.tmp"
	@mv "$(O)/.config.tmp" "$(O)/.config"
bzImage:
	@$(run_target)
	@mkdir -p "$(O)/arch/x86/boot" "$(O)/include/config"
	@cp "$(O)/.config" "$(O)/arch/x86/boot/bzImage"
	@printf '6.12%s\\n' "$(LOCALVERSION)" > "$(O)/include/config/kernel.release"
modules:
	@$(run_target)
modules_install:
	@$(run_target)
	@mkdir -p "$(MODLIB)"; touch "$(MODLIB)/modules.order"
''')

    def candidate_plan(self):
        campaign, plan = self.work / "profile/campaign", self.work / "plan"
        campaign.mkdir(parents=True)
        plan.mkdir()
        for path, content in (
            (campaign / "campaign.id", "1" * 64 + "\n"),
            (campaign / "build.json", '{"arch":"x86_64"}\n'),
            (campaign / "baseline.config", "CONFIG_MODULES=y\nCONFIG_LATE=y\n"),
            (campaign / "scope.tsv", "KCFG-SCOPE\t2\nunit\t1\tdrivers/late.o\tdrivers/late.c\nowner\t1\tCONFIG_LATE\tlate\tauto\n"),
            (campaign / "coverage.tsv", "1\t1\n"),
            (plan / "campaign.id", "1" * 64 + "\n"),
            (plan / "changes.tsv", "CONFIG_LATE\ty\tm\n"),
            (plan / "modules-load.late", "late\n"),
            (plan / "requested.config", "CONFIG_MODULES=y\nCONFIG_LATE=m\n"),
        ):
            path.write_text(content)
        return plan / "requested.config"

    def test_candidate_build_and_package_use_effective_config(self):
        llvm = self.sdk()
        linux, sysroot = (self.base / name for name in ("board sources", "host sysroot"))
        self.candidate_source(linux)
        requested = self.candidate_plan()
        initial = requested.read_bytes() + b"CONFIG_BOARD_SETTING=42\n"
        requested.write_bytes(initial)
        self.settings(LINUX_SRC=os.path.relpath(linux, ROOT), LLVM_PREFIX=os.path.relpath(llvm, ROOT),
                      SYSROOT=os.path.relpath(sysroot, ROOT), HOSTCC=os.path.relpath(llvm / "bin/clang", ROOT),
                      HOSTCXX="host-cxx", KERNEL_CC="fixture-clang", JOBS=1, RELEASE_SUFFIX="-board",
                      KBUILD_ARGS=["KCFLAGS=-O2 -g0", "CROSS_COMPILE=board-"], DEPENDENCY_GRAPH=self.base / "graph")
        (self.bin / "fixture-clang").symlink_to(llvm / "bin/clang")
        self.env["PATH"] = f"{os.path.relpath(self.bin, ROOT)}:{os.environ['PATH']}"
        ambient = ("MAKEFLAGS", "MFLAGS", "KCONFIG_ALLCONFIG", "KBUILD_OUTPUT", "KBUILD_EXTMOD", "KBUILD_EXTMOD_OUTPUT")
        self.env.update(dict.fromkeys(ambient, "ambient"))
        context = self.base / "context"
        self.env["CONTEXT"] = str(context)
        record = f'''#!{sys.executable} -I
import json, os, sys
with open(os.environ['CONTEXT'], 'a') as stream:
    print(json.dumps([sys.argv[1:], os.getcwd(), [os.environ.get(key) for key in {ambient!r} + ('PATH', 'LD_LIBRARY_PATH')]]), file=stream)
'''
        self.executable(self.host / "processor/kcfg-plan", record)
        make = shutil.which("make")
        self.executable(self.bin / "make", record + f"os.execv({make!r}, [{make!r}, *sys.argv[1:]])\n")

        self.cli("--plan", "--batch", "--check-normalization")
        self.cli("--build-kernel", "candidate")
        planner, normalize, *_ = [json.loads(line) for line in context.read_text().splitlines()]
        native = planner[0][planner[0].index("--kbuild") + 1:]
        self.assertEqual(native, ["-s", "--no-print-directory", "-C", str(linux), "-j1", "ARCH=x86_64",
                                  f"LLVM={llvm}/bin/", f"HOSTCC={llvm}/bin/clang", "HOSTCXX=host-cxx",
                                  *(f"{key}=--sysroot={sysroot}" for key in ("HOSTCFLAGS", "HOSTCXXFLAGS", "HOSTLDFLAGS")),
                                  "KCFLAGS=-O2 -g0", "CROSS_COMPILE=board-", "KBUILD_ABS_SRCTREE=1",
                                  "LOCALVERSION=-board-candidate", f"CC={ROOT}/{os.path.relpath(self.bin, ROOT)}/fixture-clang"])
        self.assertEqual(normalize[0], [*native, f"O={self.work}/candidate/kernel", "KCONFIG_CONFIG=.config", "olddefconfig"])
        self.assertEqual(planner[1:], normalize[1:])
        self.assertEqual(planner[1:], [str(ROOT), [None] * len(ambient) + [f"{llvm}/bin:{self.env['PATH']}", f"{llvm}/lib"]])
        self.assertEqual(self.log.read_text().splitlines(), ["olddefconfig", "bzImage", "modules", "modules_install"])
        effective = b"CONFIG_MODULES=y\nCONFIG_HIDDEN_DEFAULT=y\n# CONFIG_LATE is not set\nCONFIG_BOARD_SETTING=42\n"
        self.assertEqual(requested.read_bytes(), initial)
        self.assertEqual((self.work / "candidate/.config").read_bytes(), effective)
        with tarfile.open(self.work / "packages/kernel-candidate.tar.gz") as bundle:
            release = "6.12-board-candidate"
            self.assertEqual(bundle.extractfile(f"kernel-candidate/boot/config-{release}").read(), effective)
            self.assertEqual(bundle.extractfile(f"kernel-candidate/boot/vmlinuz-{release}").read(), effective)
            self.assertEqual(bundle.extractfile("kernel-candidate/modules-load.late").read(), b"")
        self.assertEqual(requested.with_name("modules-load.late").read_text(), "late\n")
        self.review([(2, None)], graph=self.base / "graph")
        reviewed = json.loads(context.read_text().splitlines()[-1])
        self.assertEqual(reviewed[0][:-3], native)
        self.assertEqual(reviewed[0][-2:], ["KCONFIG_CONFIG=.config", "olddefconfig"])
        self.assertEqual(reviewed[1:], normalize[1:])

    def test_candidate_rejects_invalid_plan_before_normalizing(self):
        self.sdk()
        self.candidate_source(self.deps / "linux")
        requested = self.candidate_plan()
        requested.with_name("modules-load.late").write_text("unreviewed\n")
        self.settings()
        for action in (("--build-kernel", "candidate"), ("--review",)):
            result = self.cli(*action, success=False)
            self.assertEqual(result.returncode, 1)
            self.assertIn("invalid deferred-module list", result.stderr)
            self.assertFalse(self.log.exists())

    def test_candidate_propagates_normalization_and_build_errors(self):
        self.sdk()
        self.candidate_source(self.deps / "linux")
        for target, expected in (("olddefconfig", ["olddefconfig"]), ("bzImage", ["olddefconfig", "bzImage"])):
            with self.subTest(target=target):
                self.work = self.base / target
                self.log.unlink(missing_ok=True)
                self.candidate_plan()
                self.settings(JOBS=1, KBUILD_ARGS=[f"FAIL_TARGET={target}"])
                self.assertEqual(self.cli("--build-kernel", "candidate", success=False).returncode, 2)
                self.assertEqual(self.log.read_text().splitlines(), expected)
                self.assertFalse((self.work / "packages/kernel-candidate.tar.gz").exists())

    def review(self, responses, *, graph=None, code=0):
        steps, screens = self.base / "responses", self.base / "screens"
        steps.write_text(json.dumps(responses))
        screens.write_text("")
        self.executable(self.host / "processor/kcfg-plan", f'''#!{sys.executable} -I
import json, os, sys
from pathlib import Path
mode, plan, request, effective, out, flag, graph = sys.argv[1:]
plan, request, effective, out = map(Path, (plan, request, effective, out))
assert (mode, flag) == ('--review', '--graph')
assert request.parent == effective.parent and request.name == 'requested.config' and effective.name == 'effective.config'
assert request.parent == (plan / 'review/current').resolve()
assert not out.exists()
with open({str(screens)!r}, 'a') as log:
    print(json.dumps([str(plan), graph, request.parent.name, request.read_text(), effective.read_text(), str(out)]), file=log)
steps = Path({str(steps)!r})
pending = json.loads(steps.read_text())
status, text, *redirect = pending.pop(0)
steps.write_text(json.dumps(pending))
if text is not None:
    out.write_text(text)
if redirect:
    link = out.parent / 'competing-review'
    link.symlink_to(redirect[0])
    os.replace(link, plan / 'review/current')
sys.exit(status)
''')
        proc = self.cli("--review", success=False)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(steps.read_text()), [])
        shown = [json.loads(row) for row in screens.read_text().splitlines()]
        for plan, source, *_ in shown:
            self.assertEqual(Path(plan), self.work / "plan")
            self.assertEqual(Path(source), graph or self.work / "profile/campaign/dependencies.tsv")
        return shown

    def test_review_rounds_resume_submitted_requests_and_build_the_displayed_result(self):
        self.sdk()
        self.candidate_source(self.deps / "linux")
        plan = self.candidate_plan().parent
        initial = {p.name: p.read_bytes() for p in plan.iterdir()}
        graph = self.base / "custom graph.tsv"
        self.settings(DEPENDENCY_GRAPH=graph, JOBS=1)
        original = initial["requested.config"].decode()
        edited = original + "CONFIG_REVIEW_SETTING=y\n"
        closed = self.review([(3, edited), (3, None), (2, None)], graph=graph)
        self.assertEqual([r[3] for r in closed], [original, edited, edited])
        self.assertEqual(len({r[2] for r in closed}), 3)
        self.assertEqual(len({r[5] for r in closed}), 3)
        first, last = closed[0][2], closed[-1][2]
        self.assertNotIn("CONFIG_LATE=m", closed[-1][4])
        review = plan / "review"
        self.assertEqual((review / "current").readlink(), Path(last))
        self.assertEqual({p.name for p in review.iterdir()}, {r[2] for r in closed} | {"current"})
        self.assertFalse((self.work / "candidate").exists())
        self.assertEqual(self.log.read_text().splitlines(), ["olddefconfig"] * 3)

        # Another open session selects a different round while this one chooses Build.
        reopened = self.review([(0, None, first)], graph=graph)
        self.assertEqual(reopened[0][2:5], closed[-1][2:5])
        self.assertEqual((review / "current").readlink(), Path(first))
        self.assertEqual(self.log.read_text().splitlines(), ["olddefconfig"] * 3 + ["bzImage", "modules", "modules_install"])
        with tarfile.open(self.work / "packages/kernel-candidate.tar.gz") as bundle:
            for prefix in ("config", "vmlinuz"):
                payload = bundle.extractfile(f"kernel-candidate/boot/{prefix}-6.12-kcfg-candidate").read()
                self.assertEqual(payload, closed[-1][4].encode())
            self.assertEqual(bundle.extractfile("kernel-candidate/modules-load.late").read(), b"")
        self.assertEqual({name: (plan / name).read_bytes() for name in initial}, initial)

    def test_review_build_with_edits_normalizes_once_and_keeps_effective_modules(self):
        self.sdk()
        self.candidate_source(self.deps / "linux")
        requested = self.candidate_plan()
        campaign = self.work / "profile/campaign"
        for index, name in enumerate(("KEEP_EARLY", "NOW_BUILTIN"), 2):
            for path, extra in ((campaign / "baseline.config", f"CONFIG_{name}=m\n"), (requested, f"CONFIG_{name}=m\n"),
                                (campaign / "coverage.tsv", f"{index}\t3\n"), (campaign / "scope.tsv",
                                 f"unit\t{index}\t{name}.o\t{name}.c\nowner\t{index}\tCONFIG_{name}\t{name.lower()}\tauto\n")):
                with path.open("a") as stream:
                    stream.write(extra)
        requested.with_name("modules-load.late").write_text("late\nnow_builtin\n")
        self.settings(JOBS=1)
        edited = requested.read_text().replace("CONFIG_NOW_BUILTIN=m", "CONFIG_NOW_BUILTIN=y") + "CONFIG_ALLOW_LATE=y\n"
        opened = self.review([(0, edited)])
        current = requested.parent / "review/current"
        self.assertNotEqual(current.readlink(), Path(opened[0][2]))
        self.assertEqual((current / "requested.config").read_text(), edited)
        self.assertEqual((current / "effective.config").read_text(), edited)
        self.assertEqual((self.work / "candidate/.config").read_text(), edited)
        with tarfile.open(self.work / "packages/kernel-candidate.tar.gz") as bundle:
            self.assertEqual(bundle.extractfile("kernel-candidate/modules-load.late").read(), b"late\n")
        self.assertEqual(self.log.read_text().splitlines(), ["olddefconfig"] * 2 + ["bzImage", "modules", "modules_install"])

    def test_review_failures_leave_previous_pass_buildable_noninteractively(self):
        self.sdk()
        self.candidate_source(self.deps / "linux")
        requested = self.candidate_plan()
        review = requested.parent / "review"
        self.settings(KBUILD_ARGS=["FAIL_TARGET=olddefconfig"], JOBS=1)
        self.review([], code=2)
        self.assertEqual(list(review.iterdir()), [])
        self.settings(JOBS=1)
        first = self.review([(2, None)])[0]
        self.settings(KBUILD_ARGS=["FAIL_TARGET=olddefconfig"], JOBS=1)
        self.review([(3, requested.read_text() + "CONFIG_EDIT=y\n")], code=2)
        self.review([(1, None)], code=1)
        self.assertEqual({p.name for p in review.iterdir()}, {"current", first[2]})
        self.assertEqual((review / "current").readlink(), Path(first[2]))
        self.assertFalse((self.work / "candidate").exists())
        self.log.unlink()
        self.cli("--build-kernel", "candidate")
        self.assertEqual(self.log.read_text().splitlines(), ["bzImage", "modules", "modules_install"])
        self.assertEqual((self.work / "candidate/.config").read_text(), first[4])

    def test_only_effective_deferred_modules_require_modules_build_target(self):
        self.sdk()
        self.candidate_source(self.deps / "linux")
        self.settings(KERNEL_TARGETS=["bzImage"])
        result = self.cli("--build-kernel", success=False)
        self.assertIn("modules", result.stderr)
        for mode in ("off", "builtin", "modular", "modules disabled"):
            with self.subTest(mode=mode):
                self.work = self.base / mode
                self.log.unlink(missing_ok=True)
                requested = self.candidate_plan()
                submitted = requested.read_text()
                if mode == "builtin":
                    submitted = submitted.replace("CONFIG_LATE=m", "CONFIG_LATE=y")
                elif mode in {"modular", "modules disabled"}:
                    submitted += "CONFIG_ALLOW_LATE=y\n"
                if mode == "modules disabled":
                    submitted = submitted.replace("CONFIG_MODULES=y", "# CONFIG_MODULES is not set")
                self.settings(KERNEL_TARGETS=["bzImage"])
                self.review([(0, submitted)], code=int(mode == "modular"))
                if mode == "modular":
                    self.assertEqual(self.log.read_text().splitlines(), ["olddefconfig", "olddefconfig"])
                    self.assertFalse((self.work / "candidate/kernel").exists())
                    self.assertFalse((self.work / "packages/kernel-candidate.tar.gz").exists())
                    self.settings(KERNEL_TARGETS=["bzImage", "modules"])
                    self.cli("--build-kernel", "candidate")
                    self.assertEqual((self.work / "candidate/modules-load.late").read_text(), "late\n")
                else:
                    self.assertEqual(self.log.read_text().splitlines(), ["olddefconfig", "olddefconfig", "bzImage"])
                    with tarfile.open(self.work / "packages/kernel-candidate.tar.gz") as bundle:
                        self.assertEqual(bundle.extractfile("kernel-candidate/modules-load.late").read(), b"")


if __name__ == "__main__":
    unittest.main()
