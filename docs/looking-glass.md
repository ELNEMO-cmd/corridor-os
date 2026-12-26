# Laptop panel

Start the doors from the root `corridor` CLI after preparing their disks and
starting Sway. The kiosk starts on the host workspace. Keep it there during the
first guest boots and Windows capture setup. Press **Ctrl+Super+F1** for Zorin,
**Ctrl+Super+F2** for Windows, or **Ctrl+Super+F3** for the host. A door that is
off starts when you press its key and comes forward once it is ready.
**Ctrl+Super+Shift+F1** or **Ctrl+Super+Shift+F2** powers that door down. Windows
opened while Zorin is off gets 16 threads (four of Zorin's cores) and 24 GiB; Zorin
then stays closed until Windows is restarted, because Windows cannot give cores or
pinned RAM back while it runs. For gaming: close Zorin, then close and reopen Windows. Sway assigns each
viewer a fullscreen workspace and sends physical input to the focused view. The
Copilot launcher key is still **Shift+Super+F23** when ultra apps are running.

Zorin uses Fedora's `qemu-ui-sdl` with OpenGL and Wayland. SDL imports the
virtio-gpu DMA-BUF and blits to its window. The daemon sets Mesa's swap interval
to zero for this QEMU process so it can submit frames while its workspace is
hidden. Root QEMU connects directly to the kiosk user's existing private
Wayland socket. [QEMU SDL display code](https://github.com/qemu/qemu/blob/master/ui/sdl2-gl.c) · [Mesa Wayland EGL](https://gitlab.freedesktop.org/mesa/mesa/-/blob/main/src/egl/drivers/dri2/platform_wayland.c)

Windows uses a 64 MiB IVSHMEM buffer on the host's runtime tmpfs. The image
builds the B7 Wayland client, and Sway launches it under the kiosk user. A local
SPICE Unix socket carries keyboard and pointer input. Its parent directory and
the frame file are accessible to root and the kiosk group. The guest control
sockets stay in the daemon's private directory. Stock IVSHMEM uses a client-side
upload and works under host Secure Boot. For a DMA-BUF path, build and sign B7
kvmfr for the deployed kernel, expose a kiosk-group-writable `/dev/kvmfr0` with
`static_size_mb=64`, and set the Windows display setting to
`"looking-glass-kvmfr"`. [Looking Glass IVSHMEM setup](https://looking-glass.io/docs/B7/install_libvirt/)

The UM5606 example enables `usb_gamepads = true` for both doors. Dedicated USB
controllers, including HID gamepads, wired and wireless Xbox 360 devices and
Xbox One/Series GIP controllers, go to Windows automatically when it runs.
Controller input can be handed to the host or Zorin from **Settings → Devices**.
Removable keyboards and pointers can also be moved explicitly. Built-in input
devices stay with the host and ordinary keyboard and pointer delivery continues
over the existing SPICE path.

An assignment lasts for the current USB connection. If its selected door is
off, the host keeps the device until that door starts. Switching a controller's
hardware mode can make it appear as a new device. **Fix / reconnect** refreshes
the connection for its current target and the row reports progress. Check
Windows Game Controllers (`joy.cpl`) for the device. Set `usb_gamepads = false`
for a door and restart corridord to disable its USB controller. Bluetooth
controllers use a separate [host-to-guest bridge](bluetooth-gamepads.md).

## Windows capture setup

After confirming the migrated guest answers QGA, use the matching **B7 Windows
Host** installer. The installer includes the IVSHMEM driver. The RTX output
needs an active sink for DXGI capture. Check the existing output or connect a
dummy plug if the GPU is headless. Check that Device Manager recognizes the
RTX, IVSHMEM and virtio keyboard/mouse. If the Windows capture service is
running without a picture, inspect its log under
`%ProgramData%\Looking Glass (host)`. [B7 host installation](https://looking-glass.io/docs/B7/install_host/)

When ready to install capture, run these as Corridor root. The first PowerShell
call downloads the B7 archive in Windows and reports the installer's Authenticode
status and signer. After verifying the installer, run the second call to install
it, then register recovery with the final call. For an existing B7 installation,
run the final call on its own. [B7 download](https://looking-glass.io/downloads)

```bash
corridor-windows-guest qga /run/corridor/windows.qga ping
corridor-windows-guest qga /run/corridor/windows.qga ps '
  $ErrorActionPreference = "Stop"
  $dir = "$env:ProgramData\LookingGlassB7"
  New-Item -ItemType Directory -Force $dir | Out-Null
  Invoke-WebRequest -UseBasicParsing https://looking-glass.io/artifact/B7/host -OutFile "$dir\host.zip"
  Expand-Archive "$dir\host.zip" "$dir\unpacked"
  $setup = Get-ChildItem "$dir\unpacked" -Recurse -Filter looking-glass-host-setup.exe | Select-Object -First 1
  if (!$setup) { throw "Looking Glass installer missing from B7 archive" }
  Get-AuthenticodeSignature $setup.FullName | Format-List Status, SignerCertificate
'
corridor-windows-guest qga /run/corridor/windows.qga ps '
  $ErrorActionPreference = "Stop"
  $setup = Get-ChildItem "$env:ProgramData\LookingGlassB7\unpacked" -Recurse -Filter looking-glass-host-setup.exe | Select-Object -First 1
  if (!$setup) { throw "Stage the Looking Glass installer first" }
  $result = Start-Process $setup.FullName -ArgumentList /S -PassThru -Wait
  exit $result.ExitCode
'
corridor-windows-guest qga /run/corridor/windows.qga ps \
  "$(cat /usr/share/corridor/windows/looking-glass-recovery.ps1)"
```

The recovery task checks once a minute and restarts the Looking Glass host
service if it has stopped and is set to Automatic. Configure the service as
Manual or Disabled to keep it stopped during maintenance.

Once both desktops are ready, switch while a Zorin graphics workload is
running. Verify it continues while hidden, then switch back. Hold a movement
key during a switch and verify it releases in the previous guest. Confirm
keyboard, pointer and touchpad follow each switch and observe the laptop from
UKI launch through Sway startup to check the panel stays graphical. Host
diagnostics use `journalctl` and the serial console.

## Headless RTX: virtual display

With no monitor on the eGPU, Windows needs a virtual display on the RTX for
Looking Glass to capture (otherwise the door view stays black once the debug
`-vga std` adapter is gone). Use the Virtual Display Driver (MttVDD, catalog
signed by SignPath Foundation, GlobalSign chain) with `nefconc` (Nefarius):

1. Check `Get-AuthenticodeSignature MttVDD.cat` is `Valid` and the signer is
   SignPath Foundation, then add that signer certificate to
   `LocalMachine\TrustedPublisher` (pnputil refuses the package otherwise).
2. In `C:\VirtualDisplayDriver\vdd_settings.xml` set `gpu/friendlyname` to the
   RTX name and put the panel's native mode (2880x1800) first.
3. `nefconc --create-device-node --hardware-id Root\MttVDD --class-name Display
   --class-guid 4d36e968-e325-11ce-bfc1-08002be10318` (only if no node exists),
   then `pnputil /add-driver MttVDD.inf /install`.

The Looking Glass host log then shows capture on the VDD output of the RTX.
QEMU's RTC is UTC, so the door also sets
`HKLM\SYSTEM\CurrentControlSet\Control\TimeZoneInformation\RealTimeIsUniversal=1`
(without it the Windows clock is off by the UTC offset).

## Windows stops booting after a different disk controller

If Windows was ever booted with its disk on another controller (for example
temporarily on SATA to repair it), Windows may set
`HKLM\SYSTEM\CurrentControlSet\Services\viostor\StartOverride\0 = 3`. The
virtio disk driver then no longer loads at boot. The door resets about 40 s in
and lands in "Automatic Repair": bugcheck 0x7B INACCESSIBLE_BOOT_DEVICE,
`\ArcName\multi(0)disk(0)rdisk(0)partition(3)`, status 0xC0000034. There is no
minidump because the dump disk is the missing one.

Fix: boot once with the disk on SATA (`-device ahci,id=ahci0 -device
ide-hd,drive=d0,bus=ahci0.0`), delete the `StartOverride` keys under
`viostor` and `vioscsi`, shut down, and start the door normally. To read
such crashes, add `hv-crash` to `-cpu` and `-action panic=pause`. The
crashing vCPU then shows the bugcheck code in R14, the status in RSI and
the bugcheck parameters on its stack.
