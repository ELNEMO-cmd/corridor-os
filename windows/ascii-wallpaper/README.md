# Corridor ASCII for Lively Wallpaper

Run `.\install.ps1` from PowerShell after opening Lively Wallpaper once. The
script copies the two local wallpaper files into Lively's configured library.
Use `-Store` if both the desktop and Microsoft Store editions are installed.
If the Library is already open, quit Lively from its tray icon and reopen it
so it reloads the project. Select **Corridor ASCII** in the Library.

For a manual import, zip just `index.html` and `LivelyInfo.json` at the archive
root and drop the ZIP into the Library. In Lively's Performance settings set
fullscreen application playback to **Pause**. The project listens for
Lively's pause event and also stops the animation loop whenever Windows marks
the web view hidden. [Lively wallpaper package format](https://github.com/rocksdanister/lively/wiki/Lively-Wallpaper-File)
and [Lively playback events](https://github.com/rocksdanister/lively/wiki/Web-Guide-V-%3A-System-Data).

## Effect parity

The default rotation matches Corridor OS. Aurora, Eclipse, Dunes, Starfield
and Synthwave run for five minutes each at about 15 frames per second, in
Catppuccin Mocha at brightness 36. Aurora includes the distant curtain and
fading foreground streaks. Eclipse and Dunes share the three-speed star sky.
The corona and dune contours use the same quantized colors and four 8×8
density patterns as the Rust renderer.

The settings at the top of the installed HTML can select `matrix`, `plasma`,
`lava`, `snow`, `fireworks`, `aquarium`, or `dna` as well as a scene from the
rotation. Themes are `catppuccin-mocha`, `neon`, `green-terminal` and `mono`.
Reload the wallpaper after editing. The installer replaces the local project
files when rerun.

The page rasterizes character masks from the system monospace font. Font
shapes, viewport scaling, and particle paths can differ slightly from Linux.
Canvas2D paints changed tiles from a bounded bitmap and uploads the dirty
rectangle. Timing counts visible playback and freezes during pauses.
