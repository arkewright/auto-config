import runpy
import tempfile
import unittest
from pathlib import Path

ownership = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/kbuild_rules.py"))["ownership"]


class KbuildRulesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="kbuild rules ")
        self.addCleanup(temp.cleanup)
        self.linux = Path(temp.name)

    def write(self, name, text):
        path = self.linux / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_btrfs_directory_target_and_acl_member(self):
        self.write("fs/Makefile", "obj-$(CONFIG_BTRFS_FS) += btrfs/\n")
        self.write("fs/btrfs/Makefile", """\
obj-$(CONFIG_BTRFS_FS) := btrfs.o
btrfs-y += super.o ctree.o \\
           extent-tree.o # continuation
btrfs-$(CONFIG_BTRFS_FS_POSIX_ACL) += acl.o
""")
        target = "fs/btrfs/btrfs.o"
        acl = "fs/btrfs/acl.o"
        result = ownership(self.linux, {"CONFIG_BTRFS_FS": "m", "CONFIG_BTRFS_FS_POSIX_ACL": "y"},
                           {target: {acl, "fs/btrfs/super.o", "fs/btrfs/ctree.o", "fs/btrfs/extent-tree.o"}}, set())
        self.assertEqual(result.owners, {target: {"CONFIG_BTRFS_FS"}})
        self.assertEqual(result.gates, {(target, acl): {"CONFIG_BTRFS_FS_POSIX_ACL"}})
        self.assertEqual(set(result.gaps), {"CONFIG_BTRFS_FS_POSIX_ACL"})
        self.assertEqual(result.direct_modules, {(target, "CONFIG_BTRFS_FS")})

    def test_inherited_owners_use_kbuild_and_literal_include(self):
        self.write("tree/Kbuild", "obj-$(CONFIG_TREE) += leaf/\n")
        self.write("tree/Makefile", "obj-y += leaf/\n")
        self.write("tree/leaf/Kbuild", "include $(src)/parts.mk\nobj-$(CONFIG_CHILD) += second.o\n")
        self.write("tree/leaf/parts.mk", "obj-y := first.o\nfirst-objs := generated.o\n")
        first, second = "tree/leaf/first.o", "tree/leaf/second.o"
        result = ownership(self.linux, {"CONFIG_TREE": "y", "CONFIG_CHILD": "y"},
                           {first: {"tree/leaf/generated.o"}, second: {second}}, set())
        self.assertEqual(result.owners, {first: {"CONFIG_TREE"}, second: {"CONFIG_TREE", "CONFIG_CHILD"}})
        self.assertEqual(result.direct_modules, {(second, "CONFIG_CHILD")})
        self.assertEqual(result.gaps, {})

    def test_conditions_list_replacement_and_library_targets(self):
        self.write("area/Kbuild", """\
obj-$(CONFIG_REPLACED) += replaced.o
ifeq ($(CONFIG_ACTIVE),y)
obj-y := active.o
else ifneq ($(CONFIG_FALLBACK),)
obj-y := fallback.o
else
obj-y := default.o
endif
ifndef CONFIG_DISABLED
obj-y += common.o
endif
lib-${CONFIG_LIBRARY} += library.o
""")
        target = "area/active.o"
        common = "area/common.o"
        library = "area/library.o"
        config = dict.fromkeys(("CONFIG_REPLACED", "CONFIG_ACTIVE", "CONFIG_FALLBACK"), "y")
        config.update(CONFIG_DISABLED="n", CONFIG_LIBRARY="m")
        result = ownership(self.linux, config, {p: {p} for p in (target, common, library)}, set())
        self.assertEqual(result.owners, {target: {"CONFIG_ACTIVE"}, library: {"CONFIG_LIBRARY"}})
        self.assertEqual(result.gaps, {})
        self.assertEqual(result.direct_modules, set())

    def test_tab_indented_object_rules_are_parsed_outside_recipes(self):
        self.write("Kbuild", """\
ifeq ($(CONFIG_ARCH),y)
\tobj-$(CONFIG_DRIVER) += real.o
endif
prepare:
\tobj-$(CONFIG_RECIPE) += real.o
""")
        result = ownership(self.linux, dict.fromkeys(("CONFIG_ARCH", "CONFIG_DRIVER", "CONFIG_RECIPE"), "y"),
                           {"real.o": {"real.o"}}, set())
        self.assertEqual(result.owners, {"real.o": {"CONFIG_ARCH", "CONFIG_DRIVER"}})
        self.assertEqual(result.gaps, {})

    def test_direct_module_requires_the_module_branch_to_select_target(self):
        self.write("Kbuild", """\
ifdef CONFIG_FLEX
obj-$(CONFIG_FLEX) += flexible.o
endif
ifeq "$(CONFIG_FIXED)" "y"
obj-$(CONFIG_FIXED) += fixed.o
endif
""")
        result = ownership(self.linux, {"CONFIG_FLEX": "y", "CONFIG_FIXED": "y"},
                           {p: {p} for p in ("flexible.o", "fixed.o")}, set())
        self.assertEqual(result.owners, {"flexible.o": {"CONFIG_FLEX"}, "fixed.o": {"CONFIG_FIXED"}})
        self.assertEqual(result.direct_modules, {("flexible.o", "CONFIG_FLEX")})

    def test_alternative_routes_do_not_prove_whole_target_ownership(self):
        self.write("Kbuild", """\
obj-$(CONFIG_PARENT) += dir/
""")
        self.write("dir/Kbuild", """\
obj-$(CONFIG_FIRST) += duplicate.o unique.o
obj-$(CONFIG_SECOND) += duplicate.o
ifeq ($(TOOLCHAIN),clang)
obj-$(CONFIG_FIRST) += conditional.o
else
obj-$(CONFIG_SECOND) += conditional.o
endif
ifeq ($(CONFIG_FIRST),y)
obj-y += fallback.o
else
obj-y += fallback.o
endif
""")
        paths = [f"dir/{name}.o" for name in ("duplicate", "unique", "conditional", "fallback")]
        result = ownership(self.linux, dict.fromkeys(("CONFIG_PARENT", "CONFIG_FIRST", "CONFIG_SECOND"), "y"),
                           {path: {path} for path in paths}, set())
        expected = {path: {"CONFIG_PARENT"} for path in paths}
        expected["dir/unique.o"].add("CONFIG_FIRST")
        self.assertEqual(result.owners, expected)
        self.assertEqual(set(result.gaps), {"CONFIG_FIRST", "CONFIG_SECOND"})

    def test_unconditional_directory_route_defeats_inherited_owner(self):
        self.write("Kbuild", "obj-$(CONFIG_PARENT) += dir/\nobj-y += dir/\n")
        self.write("dir/Kbuild", "obj-y := child.o\n")
        result = ownership(self.linux, {"CONFIG_PARENT": "m"}, {"dir/child.o": {"dir/child.o"}}, set())
        self.assertEqual(result.owners, {})
        self.assertEqual(set(result.gaps), {"CONFIG_PARENT"})

    def test_symbol_with_both_a_target_and_an_additional_member_is_partial(self):
        self.write("Kbuild", """\
obj-$(CONFIG_EXTRA) += extra.o
obj-$(CONFIG_PARENT) += group.o
group-objs := base.o
group-$(CONFIG_EXTRA) += optional.o
""")
        result = ownership(self.linux, {"CONFIG_EXTRA": "y", "CONFIG_PARENT": "m"},
                           {"extra.o": {"extra.o"}, "group.o": {"base.o", "optional.o"}}, set())
        self.assertEqual(result.owners, {"extra.o": {"CONFIG_EXTRA"}, "group.o": {"CONFIG_PARENT"}})
        self.assertEqual(result.gates, {("group.o", "optional.o"): {"CONFIG_EXTRA"}})
        self.assertEqual(set(result.gaps), {"CONFIG_EXTRA"})

    def test_opaque_composite_members_preserve_firm_parent_ownership(self):
        self.write("Kbuild", """\
obj-$(CONFIG_GROUP) += group.o
group-y += base.o $(call generated-members,$(ARCH))
group-$(CONFIG_OPTION) += $(call optional-members,opaque argument)
CFLAGS_base.o += $(CONFIG_FLAG)
ccflags-$(CONFIG_FLAG) += -DSOME_FLAG
""")
        result = ownership(self.linux, dict.fromkeys(("CONFIG_GROUP", "CONFIG_OPTION", "CONFIG_FLAG"), "y"),
                           {"group.o": {"base.o", "actual-generated.o"}}, set())
        self.assertEqual(result.owners, {"group.o": {"CONFIG_GROUP"}})
        self.assertEqual(result.gates, {})
        self.assertEqual(set(result.gaps), {"CONFIG_OPTION"})

    def test_unmatched_and_shared_objects_affect_only_related_symbols(self):
        self.write("one/Kbuild", """\
obj-$(CONFIG_INCOMPLETE) += part.o unknown.o
obj-$(CONFIG_SHARED) += aggregate.o
aggregate-y += shared.o
""")
        self.write("two/Kbuild", """\
obj-$(CONFIG_OTHER) += other.o
other-objs += ../one/shared.o
obj-$(CONFIG_COMPLETE) += complete.o
""")
        result = ownership(self.linux,
                           dict.fromkeys(("CONFIG_INCOMPLETE", "CONFIG_SHARED", "CONFIG_OTHER", "CONFIG_COMPLETE"), "y"),
                           {"one/part.o": {"one/part.o"}, "one/unknown.o": {"one/unknown.o"},
                            "one/aggregate.o": {"one/shared.o"}, "two/other.o": {"one/shared.o"},
                            "two/complete.o": {"two/complete.o"}}, {"one/unknown.o", "one/stray.o"})
        self.assertEqual(result.owners["two/complete.o"], {"CONFIG_COMPLETE"})
        self.assertEqual(set(result.gaps), {"CONFIG_INCOMPLETE", "CONFIG_SHARED", "CONFIG_OTHER"})

    def test_ambiguous_and_unresolved_members_do_not_invent_gates(self):
        self.write("Kbuild", """\
obj-y += bundle.o missing.o
bundle-y := base.o shared.o
bundle-$(CONFIG_OPTION) += shared.o absent.o
missing-$(CONFIG_OPTION) += unknown.o
obj-$(CONFIG_OPTION) += extra.o
""")
        result = ownership(self.linux, {"CONFIG_OPTION": "y"},
                           {"bundle.o": {"base.o", "shared.o"}, "unknown.o": {"unknown.o"},
                            "extra.o": {"extra.o"}}, {"unknown.o"})
        self.assertEqual(result.owners, {"extra.o": {"CONFIG_OPTION"}})
        self.assertEqual(result.gates, {})
        self.assertTrue(any("unknown.o" in reason for reason in result.gaps["CONFIG_OPTION"]))
        self.assertTrue(any("absent.o" in reason for reason in result.gaps["CONFIG_OPTION"]))


    def test_an_opaque_helper_marks_partial_coverage_across_directories(self):
        self.write("direct/Kbuild", "obj-$(CONFIG_EXTRA) += extra.o\n")
        self.write("group/Kbuild", """\
obj-$(CONFIG_GROUP) += combo.o
extra-$(CONFIG_EXTRA) := optional.o
helper := $(extra-y)
combo-y := base.o $(helper)
""")
        result = ownership(self.linux, {"CONFIG_EXTRA": "y", "CONFIG_GROUP": "y"},
                           {"direct/extra.o": {"direct/extra.o"}, "group/combo.o": {"group/base.o", "group/optional.o"}},
                           set())
        self.assertEqual(result.owners, {"direct/extra.o": {"CONFIG_EXTRA"}, "group/combo.o": {"CONFIG_GROUP"}})
        self.assertEqual(result.gates, {})
        self.assertEqual(set(result.gaps), {"CONFIG_EXTRA"})

    def test_unknown_guard_does_not_prove_module_transition(self):
        self.write("Kbuild", """\
ifeq ($(TOOLCHAIN),clang)
obj-$(CONFIG_DIRECTORY) += dir/
endif
""")
        self.write("dir/Kbuild", "obj-$(CONFIG_DRIVER) += driver.o\n")
        target = "dir/driver.o"
        result = ownership(self.linux, {"CONFIG_DIRECTORY": "y", "CONFIG_DRIVER": "y"}, {target: {target}}, set())
        self.assertEqual(result.owners, {target: {"CONFIG_DIRECTORY", "CONFIG_DRIVER"}})
        self.assertEqual(result.direct_modules, set())

    def test_unresolved_constituent_vetoes_firm_parent_attribution(self):
        self.write("Kbuild", """\
obj-$(CONFIG_GROUP) += combo.o
combo-y := base.o unknown.o
""")
        result = ownership(self.linux, {"CONFIG_GROUP": "y"},
                           {"combo.o": {"base.o"}, "unknown.o": {"unknown.o"}}, {"unknown.o"})
        self.assertEqual(result.owners, {"combo.o": {"CONFIG_GROUP"}})
        self.assertEqual(set(result.gaps), {"CONFIG_GROUP"})
        self.assertTrue(any("unknown.o" in reason for reason in result.gaps["CONFIG_GROUP"]))

    def test_inactive_replacements_can_remove_an_active_target_or_member(self):
        self.write("Kbuild", """\
obj-y += target.o
ifndef CONFIG_TARGET
obj-y := backup.o
endif
obj-y += bundle.o
bundle-y := base.o optional.o
ifndef CONFIG_MEMBER
bundle-y := base.o
endif
""")
        result = ownership(self.linux, {"CONFIG_TARGET": "y", "CONFIG_MEMBER": "y"},
                           {"target.o": {"target.o"}, "bundle.o": {"base.o", "optional.o"}}, set())
        self.assertEqual(result.owners, {"target.o": {"CONFIG_TARGET"}})
        self.assertEqual(result.gates, {("bundle.o", "optional.o"): {"CONFIG_MEMBER"}})
        self.assertEqual(set(result.gaps), {"CONFIG_MEMBER"})

    def test_built_in_precedence_disables_module_only_members(self):
        self.write("Kbuild", """\
obj-y += combo.o
obj-$(CONFIG_MODULE) += combo.o
combo-y := base.o
combo-$(CONFIG_OPTION) += module-only.o
""")
        result = ownership(self.linux, {"CONFIG_MODULE": "m", "CONFIG_OPTION": "m"},
                           {"combo.o": {"base.o"}}, set())
        self.assertEqual(result.owners, {})
        self.assertEqual(result.gates, {})
        self.assertEqual(set(result.gaps), {"CONFIG_MODULE"})


if __name__ == "__main__":
    unittest.main()
