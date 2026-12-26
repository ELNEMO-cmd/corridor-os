# Door audio

Windows and Zorin use the emulated Intel HD Audio controller with QEMU's
`hda-micro` codec. It advertises speakers and a microphone jack. Zorin uses its
built-in `snd-hda-intel` driver and needs no additional package. Windows uses
its built-in HD Audio driver. [QEMU codec definitions](https://fuchsia.googlesource.com/third_party/qemu/+/refs/tags/v10.1.3/hw/audio/hda-codec-common.h)

The PulseAudio backend requests 20 ms of latency in both directions. It leaves
the device names unset so WirePlumber can route playback and capture to the
host defaults and move streams when those defaults change, such as when a
headset becomes the default source. [WirePlumber routing settings](https://pipewire.pages.freedesktop.org/wireplumber/daemon/configuration/settings.html#linking-follow-default-target)

Leave the guest playback volumes at 100% and use the laptop's volume keys to
adjust the host output in 5% steps. The mute key toggles the host output and
the mic-mute key toggles the host default input. Mako shows the resulting
level or mute state.

The kiosk home is on the image's tmpfs overlay. WirePlumber reports an 80%
volume for routes without a saved level, including on each fresh boot. Changes
made during a boot can be restored during that boot. The boot configuration
does not persist kiosk audio preferences across reboots.

## Microphone privacy follow-up

A running background door can still capture the host microphone. To prevent
capture in both guests, mute the host default source with the mic-mute key.
Foreground-only capture needs per-door stream identification and a gate that
starts closed. A focus hook can update the desired policy, but it must also
cover streams created after focus changes, connections recreated by the
audio server, and focus returning to Home.
