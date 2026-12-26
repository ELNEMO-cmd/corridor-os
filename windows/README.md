# Adopt the Windows door on Corridor

Run the import on the laptop in Zorin after a normal Windows shutdown through
the original launcher. Keep the Windows device-encryption recovery key
available. The imported TPM, Secure Boot firmware and variables, SMBIOS UUID
and disk preserve the installed identity. The VFIO GPU and virtual PCI layout
change at handoff, which can still trigger Windows recovery or activation
checks.

1. With the original checkout, run `windows/zorin-door.sh stop` and confirm
   `windows/zorin-door.sh status` reports `Running: no (exited)`. Leave the
   stopped Docker container available. The import takes the exact Secure Boot
   OVMF code from that container.
2. As root in Zorin, identify the Corridor ext4 partition from
   `lsblk -o NAME,FSTYPE,PARTLABEL,PARTUUID,MOUNTPOINTS`. Use the same PARTUUID
   configured in the Corridor UKI and set `CORRIDOR_PARTUUID` to that value. Mount it read-write and import from this
   checkout.

   ```sh
   mkdir -p /mnt/corridor
   mount "/dev/disk/by-partuuid/$CORRIDOR_PARTUUID" /mnt/corridor
   bash windows/import-door.sh /mnt/corridor
   umount /mnt/corridor
   ```

   The script locks the original launcher, checks for a clean exit and records
   the unique `corridor-windows` partition's PARTUUID. It publishes the
   complete identity as `state/windows/` in a single rename. The old source
   state remains a point-in-time backup. For any future handoff, preserve the
   current disk, TPM and firmware variables together. Keep the original
   launcher stopped after import.
3. Boot the rebuilt Corridor UKI. In a root host shell, start the Windows
   door. The eGPU is optional. Verification uses the guest agent even before
   the Windows Looking Glass host application is installed.

   ```sh
   corridor start windows
   corridor status
   for attempt in $(seq 1 30); do
       if timeout 4 corridor-windows-guest qga /run/corridor/windows.qga ping; then break; fi
       sleep 2
   done
   corridor-windows-guest qga /run/corridor/windows.qga ps '
   $ErrorActionPreference = "Stop"
   Get-Content -LiteralPath C:\Corridor\firstlogon.done
   (Get-CimInstance Win32_ComputerSystemProduct).UUID
   Get-Tpm | Select-Object TpmPresent,TpmReady
   Confirm-SecureBootUEFI
   ' 30
   cat /run/corridor/windows/smbios.uuid
   ```

   Compare UUIDs case-insensitively and confirm the first-logon marker, TPM
   readiness and Secure Boot status against the source. If QGA stays
   unavailable, check `journalctl -b -u corridord` before proceeding. A recovery
   prompt can precede guest-agent startup. Preserve the imported state while
   resolving any boot issue.
