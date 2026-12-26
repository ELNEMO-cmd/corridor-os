# Geliştirici notları (ilk dönem, İngilizce)

> Bu sayfa projenin ilk README'sidir; güncel tanıtım [ana README](../README.md)'dedir.


Two operating systems running side by side on one laptop as equals, switched like Alt+Tab.
A minimal Linux + KVM "corridor" sits underneath and hands out cores, RAM and GPUs.

## Config compiler

A single Rust binary (`compiler-rs/`, needs only libc), so the RAM-resident corridor image carries no Python.

```sh
cd compiler-rs
cargo build --release            # -> target/release/corridor (~650 KB)

# snapshot this machine's CPU clusters, SMT siblings, IOMMU groups and RAM
target/release/corridor host-snapshot > host.json

# validate a door config and print per-door QEMU argv, vCPU pinning and the corridor kernel cmdline
target/release/corridor compile ../examples/um5606.toml --host host.json
```

Invalid configs (overlapping CPUs, split SMT siblings, incomplete IOMMU groups, too much RAM) exit with code 2 and list every problem.

Tests: `cd compiler-rs && cargo test` (unit tests + golden outputs in `tests/golden/`).

## Home assistant

Laya handles quick Home commands; Goose coordinates multi-step tasks with Freefall screen control and an approved local terminal executor. See [setup, architecture and validation](freefall-integration.md).

## Claude Code on the host

Open **Claude Code** in Home → **Apps** or run `claude` from a host terminal. Home starts it in your home directory, and you can pin it to the dock from Apps. The image provides the executable and Fedora's `rg` and Git. Claude Code keeps its settings and session data under `~/.claude` on the persistent `noexec` home. Corridor updates the executable through signed image builds.

To update the build pin, look up the stable release and its Linux x86-64 checksum from the build machine with `curl` and `jq`.

```sh
releases=https://downloads.claude.ai/claude-code-releases
version=$(curl -fsSL "$releases/stable")
printf '%s\n' "$version"
curl -fsSL "$releases/$version/manifest.json" |
    jq -e --arg version "$version" 'select(.version == $version) | .platforms["linux-x64"]'
```

Confirm `binary` is `claude`, then update `claude_version` and `claude_sha256` together in `image/mkosi.build.chroot`. Run `sudo -n mkosi -C image -f build` and `python3 image/test-claude-code.py --root image/mkosi.output/corridor`. Compare the old and new `root.erofs` sizes and check that the new image and its verity tree fit alongside the rollback copy and host state before signing and deploying. In the booted image, run `claude --version` and `claude doctor` as the kiosk user. The doctor should report `/usr/bin/rg` under Search and show that auto-updates are disabled. [Claude Code environment variables](https://code.claude.com/docs/en/env-vars) · [Claude Code setup verification](https://code.claude.com/docs/en/setup#verify-the-installation)

## Updating the Zorin guest helpers

Open a terminal inside Zorin. Run the following command from the updated Corridor OS checkout.

```sh
sudo ./zorin-guest/install.sh
```

The installer updates `corridor-miner`, `corridor-gpu-release` and `corridor-guest-release` and preserves the service configured in `/etc/corridor-guest/miner.conf`.

When Windows requests the RTX, Corridor first tries to release it from the running Zorin guest. If a desktop session, application, or driver still holds the device, or if the release helper fails, Corridor shuts down Zorin before starting Windows. It tries ACPI shutdown first and force-stops the VM after the shutdown timeout if necessary. Save Zorin work before starting Windows. Zorin starts again with the RTX when Windows stops. The miner follows the configured service and the per-boot `corridor-miner off` setting.

## Host desktop applications and workbench

The Fedora host image includes pinned ChatGPT (Codex), Claude Desktop, Antigravity and Antigravity IDE launchers in Home → Apps. Their payloads are verified during the image build; updates come through new images. Offline tests: `python3 image/test-desktop-apps.py`.

The example sudo rule for the desktop user is in `image/workbench.sudoers` and asks for a password; adapt it to your machine. Home remains `noexec`: use a private directory created with `mktemp -d /tmp/workbench.XXXXXXXX` for compiled programs, virtual environments and native Node modules. `/tmp` is temporary; keep source and important results in the persistent home.
