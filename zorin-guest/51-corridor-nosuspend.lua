-- WirePlumber 0.4: keep emulated ALSA playback active and allow for DMA pointer jitter.
table.insert(alsa_monitor.rules, {
  matches = {
    { { "node.name", "matches", "alsa_output.*" } },
  },
  apply_properties = {
    ["session.suspend-timeout-seconds"] = 0,
    ["api.alsa.headroom"] = 2048,
    ["api.alsa.period-size"] = 1024,
  },
})
