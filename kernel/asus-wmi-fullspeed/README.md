# ASUS Zenbook S 16 UM5606WA Full Speed preset

This source-only patch targets `drivers/platform/x86/asus-wmi.c` in Linux 7.3.8, including Fedora `7.3.8-300.fc45.x86_64`. It requires an exact DMI match for all three fields and the driver must have detected the Vivo thermal-policy WMI device.

| DMI field | Required value |
| --- | --- |
| System vendor | `ASUSTeK COMPUTER INC.` |
| Product name | `ASUS Zenbook S 16 UM5606WA_UM5606WA` |
| Board name | `UM5606WA` |

On that machine, `pwm1_enable=0` selects Vivo WMI device `0x00110019`, raw preset `3`. The driver checks the device-presence flag and low byte via DSTS. If the read-back fails, the driver returns the error and attempts to restore its normal platform profile. Writing `2` reapplies that profile through its existing Vivo mapping. Reading `pwm1_enable` reflects the firmware value, including after a platform-profile change. The normal profile attributes keep their existing Quiet, Balanced and Performance choices. Selecting one of them replaces the Full Speed preset. The stock `pwm2_enable` path and other models keep their existing behavior.

The supplied UM5606WA DSDT maps raw `3` to EC fan selector `0x10` and raw `2` to `0x04`. The corresponding ALIB parameter `0x2E` values are `0x6590` (26,000 mW) and `0x55F0` (22,000 mW). These are firmware table values. This patch changes the preset through the driver and leaves ALIB calls to the firmware. The read-back follows Jaroslav Hejtmanek’s December 10, 2026 proposal. The UM5606WA handles the regular CPU-fan WMI command, so this quirk chooses the Vivo preset directly instead of waiting for that command to fail. [Upstream discussion](https://lore.kernel.org/platform-driver-x86/20261210-asus-wmi-vivo-fullspeed-v1-1-e637b66da9ee@gmail.com/) · [DMI model and board report](https://img.unikoshardware.com/wp-content/uploads/2024/07/UM5606_Report.htm)

## Build on a separate Fedora system

Use matching kernel source and `kernel-devel`. The Fedora build uses GCC 16.2.1 and pahole 1.32. The Fedora SRPM contains the same ASUS driver files as upstream stable 7.3.8. The package's `patch-7.3-redhat.patch` does not touch either file. [Fedora package](https://packages.fedoraproject.org/pkgs/kernel/kernel/fedora-45-updates.html) · [Koji source RPM](https://kojipkgs.fedoraproject.org/packages/kernel/7.3.8/300.fc45/src/kernel-7.3.8-300.fc45.src.rpm) · [External module build documentation](https://docs.kernel.org/kbuild/modules.html)

From this directory, set `srpm` to the absolute path of the downloaded Fedora source RPM. The build directory must correspond to the kernel that would load the module.

```sh
kver=7.3.8-300.fc45.x86_64
kbuild="/usr/src/kernels/$kver"
patch_file="$PWD/0001-asus-wmi-um5606wa-fullspeed.patch"
work=$(mktemp -d)
(cd "$work" && rpm2cpio "$srpm" | cpio -id --quiet linux-7.3.8.tar.xz)
tar -C "$work" -xf "$work/linux-7.3.8.tar.xz" \
    linux-7.3.8/drivers/platform/x86/asus-wmi.c \
    linux-7.3.8/drivers/platform/x86/asus-wmi.h
src="$work/linux-7.3.8"
git -C "$src" apply --check "$patch_file"
git -C "$src" apply "$patch_file"
mkdir "$work/module"
cp "$src"/drivers/platform/x86/asus-wmi.[ch] "$work/module/"
printf '%s\n' 'obj-m := asus-wmi.o' > "$work/module/Makefile"
make -C "$kbuild" M="$work/module" W=1 modules
modinfo -F vermagic "$work/module/asus-wmi.ko"
```

## Secure Boot signing and MOK enrollment for a future deployment

Sign the final, uncompressed module on the build system with a module-signing key and certificate. Keep the private key in a private directory outside the source tree. Use an existing suitable enrolled key if available. The following commands show how to generate a dedicated key and check the signature metadata. [Kernel module signing](https://docs.kernel.org/admin-guide/module-signing.html) · [Red Hat MOK and signing guide](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/10/html/managing_monitoring_and_updating_the_kernel/signing-a-kernel-and-modules-for-secure-boot)

```sh
umask 077
keydir=$(mktemp -d)
openssl req -new -x509 -newkey rsa:3072 -sha256 -days 365 -noenc \
    -subj '/CN=Corridor ASUS WMI module signing/' \
    -outform DER -keyout "$keydir/module.key" -out "$keydir/module.der"
"$kbuild/scripts/sign-file" sha256 "$keydir/module.key" "$keydir/module.der" \
    "$work/module/asus-wmi.ko"
modinfo -F signer "$work/module/asus-wmi.ko"
```

For a future deployment using Fedora shim, securely copy only the public DER certificate to the target, run `sudo mokutil --import module.der`, reboot into MokManager, and approve enrollment at the console. Use `mokutil --test-key module.der` to check enrollment. The running kernel must trust that certificate for module verification, and the module must match its exact release and architecture. Any Corridor deployment would also require packaging the signed module into a newly verified image through the normal image build pipeline. Prepare a stock image for rollback before evaluating firmware behavior.
