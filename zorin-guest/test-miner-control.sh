#!/usr/bin/env bash
set -euo pipefail

src=$(cd -- "$(dirname -- "$0")" && pwd)
root=$(mktemp -d)
trap 'rm -rf -- "$root"' EXIT
export root
export PATH="$root/stubs:$PATH"
mkdir -p "$root"/{stubs,etc/corridor-guest,dev/nvidia-caps,sys/module,sys/bus/pci/drivers/nvidia/device}

# Isolate the installed entry points from the real /dev, /sys, /etc and /run.
sed -e 's@(( EUID != 0 ))@false@' \
    -e "s@/run/corridor-guest@$root/run/corridor-guest@g" \
    -e "s@/etc/corridor-guest@$root/etc/corridor-guest@g" \
    -e "s@/sys/@$root/sys/@g" \
    -e "s@/dev/nvidia@$root/dev/nvidia@g" \
    "$src/miner-control" > "$root/corridor-miner"
chmod +x "$root/corridor-miner"
for alias in corridor-gpu-release corridor-guest-release; do
    ln -s corridor-miner "$root/$alias"
done
ln -s /dev/null "$root/dev/nvidia0"
ln -s /dev/null "$root/dev/nvidia-caps/nvidia-cap1"
printf 'mining-gpu.service\n' > "$root/etc/corridor-guest/miner.conf"
printf '0x030000\n' > "$root/sys/bus/pci/drivers/nvidia/device/class"

cat > "$root/stubs/systemd-detect-virt" <<'STUB'
#!/usr/bin/env bash
exit 0
STUB
cat > "$root/stubs/systemctl" <<'STUB'
#!/usr/bin/env bash
set -eu
[[ ${*: -1} == mining-gpu.service ]]
case "$1" in
    show) printf 'loaded\n' ;;
    stop) printf 'stop miner\n' >> "$root/calls" ;;
    --no-block) [[ $2 == start ]]; printf 'start miner\n' >> "$root/calls" ;;
    *) exit 99 ;;
esac
STUB
cat > "$root/stubs/fuser" <<'STUB'
#!/usr/bin/env bash
set -eu
printf 'fuser\n' >> "$root/calls"
for arg in "$@"; do
    if [[ $arg == -- ]]; then
        printf 'No process specification given\nUsage: fuser [options] file\n' >&2
        exit 1
    fi
done
[[ $# == 3 && $1 == -v && $2 == "$root/dev/nvidia0" && $3 == "$root/dev/nvidia-caps/nvidia-cap1" ]] || exit 99
case "$PROBE" in
    clear) exit 1 ;;
    busy)
        printf '%s: 314 gnome-shell\n' "$2" >&2
        exit 0 ;;
    error)
        printf 'Cannot stat device\n' >&2
        exit 1 ;;
esac
STUB
cat > "$root/stubs/modprobe" <<'STUB'
#!/usr/bin/env bash
set -eu
if [[ $1 == -r ]]; then
    printf 'unload %s\n' "$2" >> "$root/calls"
    if [[ $2 == "${FAIL_UNLOAD:-}" ]]; then
        exit 1
    fi
    rmdir "$root/sys/module/$2"
else
    printf 'load %s\n' "$1" >> "$root/calls"
    mkdir "$root/sys/module/$1"
fi
STUB
chmod +x "$root/stubs/"*

expect_calls() {
    printf '%s\n' "$@" > "$root/expected"
    diff -u "$root/expected" "$root/calls"
    : > "$root/calls"
}

mkdir "$root/no-fuser"
for command in bash mkdir flock systemd-detect-virt systemctl modprobe; do
    ln -s "$(command -v "$command")" "$root/no-fuser/$command"
done
if PATH="$root/no-fuser" CORRIDOR_RELEASE_RUNNING=1 "$root/corridor-gpu-release" > "$root/output" 2>&1; then
    echo 'Release unexpectedly succeeded without fuser' >&2
    exit 1
fi
grep -Fq 'GPU release requires fuser' "$root/output"
[[ ! -e $root/calls ]]

for probe in busy error; do
    if PROBE=$probe timeout --kill-after=1s 4s "$root/corridor-guest-release" > "$root/output" 2>&1; then
        echo "Release unexpectedly succeeded ($probe)" >&2
        exit 1
    else
        [[ $? == 1 ]]
    fi
    expect_calls 'stop miner' fuser 'start miner'
    if [[ $probe == busy ]]; then
        grep -Fq 'NVIDIA devices are still in use' "$root/output"
        grep -Fq '314 gnome-shell' "$root/output"
    else
        grep -Fq 'Cannot check NVIDIA device holders' "$root/output"
        grep -Fq 'Cannot stat device' "$root/output"
    fi
done

mkdir "$root/sys/module/"{nvidia,nvidia_modeset,nvidia_uvm}
if FAIL_UNLOAD=nvidia_modeset PROBE=clear "$root/corridor-gpu-release" > "$root/output" 2>&1; then
    echo 'Release unexpectedly succeeded with a busy module' >&2
    exit 1
fi
grep -Fq 'Cannot unload NVIDIA module: nvidia_modeset' "$root/output"
expect_calls 'stop miner' fuser 'unload nvidia_uvm' 'unload nvidia_modeset' 'load nvidia_uvm' 'start miner'

PROBE=clear "$root/corridor-gpu-release" > "$root/output"
grep -Fq 'NVIDIA GPU released' "$root/output"
expect_calls 'stop miner' fuser 'unload nvidia_uvm' 'unload nvidia_modeset' 'unload nvidia'
"$root/corridor-miner" off
"$root/corridor-miner" resume
"$root/corridor-miner" event
[[ -f $root/run/corridor-guest/miner.off ]]
[[ ! -e $root/run/corridor-guest/nvidia-modules ]]
expect_calls 'stop miner' 'load nvidia' 'load nvidia_modeset' 'load nvidia_uvm'
"$root/corridor-miner" on
[[ ! -e $root/run/corridor-guest/miner.off ]]
expect_calls 'start miner'

"$root/corridor-miner" off
if PROBE=busy "$root/corridor-gpu-release" > "$root/output" 2>&1; then
    echo 'Release unexpectedly succeeded with miner.off and busy devices' >&2
    exit 1
fi
[[ -f $root/run/corridor-guest/miner.off ]]
expect_calls 'stop miner' 'stop miner' fuser

echo 'PASS: psmisc exit codes, holder reporting, release and rollback, miner.off'
