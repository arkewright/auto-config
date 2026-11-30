.PHONY: olddefconfig bzImage

olddefconfig:
	@cd "$(O)" && "$(CONF)" --olddefconfig "$(CURDIR)/Kconfig"

# Record the build input in place of an image so the host package can be inspected.
bzImage:
	@mkdir -p "$(O)/include/config" "$(O)/arch/x86/boot"
	@printf '%s\n' '1.0$(LOCALVERSION)' > "$(O)/include/config/kernel.release"
	@cp "$(O)/.config" "$(O)/arch/x86/boot/bzImage"
