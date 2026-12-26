#!/bin/bash
# The r3 image ships no camera driver (mkosi.conf drops /drivers/media). Load the Fedora-signed
# modules for exactly this kernel; the kernel itself refuses anything without a valid signature.
modprobe -n uvcvideo 2>/dev/null && [ -e "/lib/modules/$(uname -r)/kernel/drivers/media/usb/uvc/uvcvideo.ko.xz" ] && exec sudo -n modprobe uvcvideo
D=$(dirname "$0")/$(uname -r); [ -d "$D" ] || { echo "no camera modules for $(uname -r)"; exit 0; }
for m in mc videodev videobuf2-common videobuf2-v4l2 videobuf2-memops videobuf2-vmalloc uvc uvcvideo; do
  [ -d "/sys/module/${m//-/_}" ] || sudo -n insmod "$D/$m.ko.xz" || exit 1
done
