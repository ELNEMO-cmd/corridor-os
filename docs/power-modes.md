# Host power and fan

Open **Settings → Power & Fan** to select Quiet, Balanced or Performance, choose the CPU fan policy, and set the battery's charge limit. Home shows the active firmware profile, package power in watts, the AMD Tctl control temperature and the available fan speeds in RPM. Sensor availability depends on the laptop. The GPU fan speed is displayed when available and controlled by firmware.

Corridord selects Performance on AC and Balanced on battery until a profile is selected. An explicit selection takes precedence during workspace and AC changes. Quiet uses the firmware's `quiet` profile when available, with `low-power` as the equivalent on other firmware. Corridord applies the profile through power-profiles-daemon if active. Otherwise it sets the kernel profile and manages door CPU energy preferences through its existing power policy.

The kiosk runs unprivileged. Its group can connect to `/run/corridor-display/settings.sock` for restricted power and USB commands. Corridord handles the hardware writes. The laptop's ASUS CPU fan Auto and Full speed modes use `pwm1_enable`, and the charge limit uses `BAT0/charge_control_end_threshold`.

**Follow Windows** is the default CPU fan policy. Corridord finds the hwmon device named `asus`, sets `pwm1_enable=0` while the Windows door is starting or running, and restores firmware Auto with `pwm1_enable=2` when Windows starts shutting down, stops or fails. The automatic writes run independently of door operations. Failures are logged and retried. Selecting **Auto** or **Full speed** explicitly overrides the Windows rule until **Follow Windows** is selected again.

The data partition's private `state/power` directory is mounted at `/run/corridor/power`. Corridord atomically saves `profile`, `cpu-fan` and `charge-limit` there and restores them on startup. The profile file is compatible with earlier installations. Without a saved threshold, corridord applies the limit in the host configuration. To restore defaults, an administrator can remove the corresponding file and reboot.
