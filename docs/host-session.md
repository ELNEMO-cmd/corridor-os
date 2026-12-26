# Host session

Alacritty and zsh configuration, imported fonts, and Brave profiles use the kiosk account's normal home directory. The signed initrd creates a private directory for that account under `state/home/` on the Corridor data partition and publishes it as a writable bind. After systemd creates the account, `corridor-kiosk-home.service` mounts that directory at the account's normal home before tmpfiles and user sessions. The main view of the data partition stays read-only, and the bind inherits its `nosuid,nodev,noexec` protection. Each kiosk account name has its own directory. If system UID or GID allocation changes with an image update, the service repairs entries owned by the previous UID or GID before user sessions start. With a read-only data device, the kiosk uses an ephemeral home for that boot.

Home sends Appearance changes to corridord through the group-restricted settings socket. Corridord validates the selection and atomically replaces `state/appearance/preferences.json` through the bind at `/run/corridor-display/appearance`. The kiosk group has read access, so the wallpaper session can watch the file and update the background immediately. Managed values take precedence over packaged defaults, `/etc/corridor-ascii.toml`, and the legacy user configuration at `$HOME/.config/corridor/wallpaper.toml`. When the data device is read-only, the settings page reports that it cannot save. Power & Fan settings use the private `state/power` bind on the same partition.

The image seeds Alacritty and the Robby Russell zsh setup when those files are missing. `Ctrl+Alt+F` opens Alacritty with zsh. The default shell loads the Oh My Zsh Git plugin and Fedora's autosuggestions and syntax-highlighting packages. Corridor updates the packaged shell files with the image.

## Import from Zorin

In Home, open **Settings → Import from Zorin**. Shut down the Zorin door completely and close Brave on Corridor. Select **Import from Zorin**. Corridor finds the Zorin home automatically and asks you to choose an account if it finds several. The result lists what moved and whether Corridor archived any previous files.

Corridord prevents Zorin from starting during the import. It reads the configured door's composite disk through a read-only loop device and mounts ext4 privately with journal replay disabled. If Zorin needs journal recovery, boot it and shut it down normally before retrying. The disk view is released before the kiosk account installs any files. This flow expects the account's home under `/home` on the Zorin root filesystem.

For an offline export, close Brave on both systems before copying its files. Copy the following desired files or folders from the Zorin home into a private directory, preserving relative paths and dotfiles.

- `.config/alacritty` and `.zshrc`
- `.oh-my-zsh/custom`
- `.local/share/fonts`, `.fonts`, or a `fonts` directory in the export
- `.config/BraveSoftware/Brave-Browser`

Use an Alacritty TOML configuration. Alacritty 0.13 and newer can migrate a legacy YAML file in Zorin with `alacritty migrate` before the copy. Imported paths and commands inside the configurations may need to be adapted for the host.

Run this in the Corridor terminal as the kiosk user.

```sh
/usr/lib/corridor/import-from-zorin /path/to/your/export
```

To select a separate Brave user-data directory or a profile directory such as `Default`, add `--brave-profile /path/to/the/profile` or use that flag without the terminal export directory. The same profile data directory receives the import every time. The importer stages eligible files before replacing existing configuration and browser data. Previous files are kept in a private archive under `$HOME/.local/state/corridor/imports`. Re-importing identical private files skips replacement and creates no additional archive.

The Fedora image fetches Brave from its stable RPM repository and checks package and repository metadata signatures against the release keyring pinned in the build tree. [Official RPM installation](https://brave.com/linux/) · [Published signing keys](https://brave.com/signing-keys/)

The browser import copies bookmarks, preferences, session data and installed extensions. Brave may require you to restore the previous session from its History menu, depending on the imported startup setting. The Zorin keyring encrypts its cookies and saved passwords, so the import leaves those databases out. Brave Sync offers a cleaner way to migrate passwords, tabs, extensions, settings and bookmarks. [Brave Sync help](https://support.brave.app/hc/en-us/articles/360021218111-How-do-I-set-up-Sync)

## Keyboard routing

`Alt+F4` closes the focused host application window or returns Settings to Home. The close handler identifies the focused toplevel by Sway container ID and protects the Home panel and both guest viewers. Fuzzel menus are layer-shell clients and handle their own `Alt+F4` cancel binding.

Corridord switches the viewer's focus and the Sway binding mode in one compositor IPC command. The guest mode has no `Alt+F4` binding. The physical key events go directly to the viewer, with no synthetic key re-injection. The host switch command restores the host mode in the same batch. For Waybar's native workspace buttons, corridord also handles the workspace-focus event and uses a compositor-side focus criterion so a delayed event cannot restore the binding over a guest. Guest door shortcuts, swipes, and hardware keys remain available in either mode.
