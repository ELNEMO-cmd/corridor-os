# Bluetooth gamepads for the Windows door

A future bridge could keep pairing and reconnection on the Corridor host through
BlueZ. A Bluetooth controller appears as host HID input, so Windows needs a
virtual controller endpoint. The bridge would select the paired controller by
identity and capabilities and read its buttons, axes and hats through evdev.
A model-specific bridge could instead read HID reports and use Linux UHID to
normalize them into a virtual HID device on the host.

UHID alone creates a Linux HID device. The guest-facing side still needs a
QEMU transport, such as a virtual USB HID gamepad that Windows can enumerate on
the door's xHCI bus. An evdev-based virtio-input transport would also need a
Windows driver that exposes gamepad axes and buttons to games. Validate guest
enumeration and input in Windows before choosing that transport. Rumble, LEDs
and controller-specific features would require a return path for guest output
and feature reports, including translation between USB and Bluetooth report
formats where they differ.

Corridord would start the bridge for an enabled, running Windows door, release
it on stop or disconnect, and clear the guest's button and axis state when the
source disappears. The host can keep its Bluetooth adapter and other paired
peripherals throughout.
