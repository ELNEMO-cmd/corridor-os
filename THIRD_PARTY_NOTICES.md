# Corridor Home shell references

Corridor's GTK widgets, CSS, scripts and Waybar configuration were written for this repository. The following projects were consulted for interaction and design ideas. No source code, CSS or assets were incorporated from these references.

| Reference | License | What informed the design |
| --- | --- | --- |
| [DankMaterialShell](https://github.com/AvengeMedia/DankMaterialShell) | MIT | Control Center tiles, hardware-level OSD and distinct spacing, rounding and motion roles |
| [Noctalia](https://github.com/noctalia-dev/noctalia) | MIT | In-place controls for radios and levels, battery actions and notification history |
| [HyprPanel](https://github.com/Jas-SinghFSU/HyprPanel) | MIT | Compact bar modules, month calendar, grouped control surfaces |
| [Caelestia Shell](https://github.com/caelestia-dots/shell) | GPL-3.0 | A media capsule that appears when needed and a short-lived volume or brightness overlay |
| [end-4 dots-hyprland](https://github.com/end-4/dots-hyprland) | GPL-3.0 | Wallpaper-linked accents, readable numbers, and shape changes that identify activity |

## Wallpaper photography

The image ships 1920 × 1200 crops and smaller previews of the same photographs. Both versions use the credits and terms below.

| Installed photograph | Credit | Source | Licence |
| --- | --- | --- | --- |
| `atlas-aurora.jpg` | U.S. National Park Service | [GLAC_Aurora_NPS](https://npgallery.nps.gov/AssetDetail/0D18DAD7-1DD8-B71B-0BA2394F5A8D3FF8) | Public domain, per the source |
| `atlas-earthset.jpg` | NASA | [Earthset From the Lunar Far Side](https://science.nasa.gov/earth/earth-observatory/earthset-from-the-lunar-far-side/) | [U.S. public domain](https://www.nasa.gov/nasa-brand-center/images-and-media/) |
| `atlas-eclipse.jpg` | NASA | [Artemis II in Eclipse](https://www.nasa.gov/news-release/nasas-artemis-ii-crew-beams-official-moon-flyby-photos-to-earth/) | [U.S. public domain](https://www.nasa.gov/nasa-brand-center/images-and-media/) |
| `atlas-night-sky.jpg` | U.S. National Park Service | [Night Sky](https://npgallery.nps.gov/AssetDetail/cc311a3f-fea8-4835-b3a5-f6a2b877e5f4) | Public domain, per the source |
| `atlas-sombrero.jpg` | ESA/Hubble & NASA, K. Noll | [Sombrero Galaxy](https://esahubble.org/images/heic2506a/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| `north-cascade.jpg` | Joel Swick | [Cascade Mist](https://unsplash.com/photos/a-forest-filled-with-lots-of-trees-covered-in-fog-OXMs_I2R2DE) | [Unsplash License](https://unsplash.com/license) |
| `north-glacial-flow.jpg` | Danny Rienecker | [Glacial Runoff](https://unsplash.com/photos/aerial-view-of-glacial-river-patterns-in-iceland-LSauIsrXas8) | [Unsplash License](https://unsplash.com/license) |
| `north-moonlight.jpg` | Hanna Lazar | [Moonlit Lake](https://unsplash.com/photos/moonlight-over-dark-mountain-lake-sqllfAnX0T0) | [Unsplash License](https://unsplash.com/license) |
| `north-namib.jpg` | NIR HIMI | [Namib Dusk](https://unsplash.com/photos/golden-sand-dune-against-dark-mountains-at-dusk-vEAFs5C4Lkk) | [Unsplash License](https://unsplash.com/license) |
| `north-sand-atlantic.jpg` | Balazs Busznyak | [Black Sand Atlantic](https://unsplash.com/photos/aerial-view-of-beach-shore-T5MCCh70zYE) | [Unsplash License](https://unsplash.com/license) |
| `north-vestrahorn.jpg` | Luca Micheli | [Vestrahorn](https://unsplash.com/photos/vestrahorn-mountain-reflected-on-icelandic-beach-ruWkmt3nU58) | [Unsplash License](https://unsplash.com/license) |

## Oh My Zsh

The bootstrapping script, selected libraries, Git plugin and Robby Russell theme in `image/mkosi.extra/usr/share/corridor/oh-my-zsh/` come from [Oh My Zsh revision 8e3f188](https://github.com/ohmyzsh/ohmyzsh/tree/8e3f188f0163b652e8c899bc47aae5ba66cfce45). The directory includes the upstream MIT licence. Autosuggestions and syntax highlighting load from the Fedora packages.
# Freefall integration

The optional Corridor screen runner uses Freefall by walidboulanouar and contributors,
under the MIT license: https://github.com/walidboulanouar/freefall/blob/main/LICENSE.
The upstream revision is recorded in `FREEFALL_UPSTREAM`; its installer preserves the
upstream license with the user runtime. Freefall source and model weights are not
vendored into the system image. The Wayland helpers implement the public virtual
keyboard and wlr virtual pointer protocols using the system Wayland/XKB libraries.

## Linux kernel patch

`kernel/asus-wmi-fullspeed/0001-asus-wmi-um5606wa-fullspeed.patch` changes the Linux kernel driver `asus-wmi.c` and is therefore distributed under the kernel's licence, the GNU General Public License version 2, not under this repository's MIT licence.
