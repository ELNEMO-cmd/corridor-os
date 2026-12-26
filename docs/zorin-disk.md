# Zorin door disk

At door start, the Corridor host builds a temporary GPT around the existing Zorin
partitions. The guest sees the original partition GUIDs and filesystem bytes, so
OVMF can boot Zorin through its existing shim and GRUB.

**The host must keep p1, p5, and p6 unmounted for the entire time the door runs.**
Disable host automounts for these partitions and keep host services from opening
them for writes. Confirm that the configured devices, sizes, and PARTUUIDs match
the host disk before opening the writable mapping. The planner uses the supplied
description and does not probe block devices.

Use `examples/zorin-disk.toml` as a starting point. The planner accepts TOML or
JSON. `disk_sectors` describes the source disk, `sector_size` must be 512, and
`disk_guid` identifies the generated GPT. The example uses a synthetic disk GUID.
List partitions in the desired guest order and give each its host block device
path or placeholder, host start and size in sectors, type and unique GUIDs, name,
and GPT attributes. Source starts must be 1 MiB aligned. GPT attributes can be
specified as an unsigned integer or a quoted hexadecimal value such as
`"0x8000000000000000"`. Device-mapper reads each partition device from sector
zero. Any padding between virtual partitions is mapped with the `zero` target.
Use a fresh output directory for each start. The planner refuses to overwrite
existing images or a table.

From the repository root, the host service can prepare the devices as follows.
Run the sequence with the privileges needed for loop devices and device-mapper.

```sh
set -eu
mkdir -p /run/corridor
plan_dir=$(mktemp -d /run/corridor/zorin-disk.XXXXXX)
corridor zorin-disk plan examples/zorin-disk.toml --out-dir "$plan_dir" \
    --head-device HEAD_LOOP --tail-device TAIL_LOOP
head_loop=$(losetup --find --show "$plan_dir/head.img")
tail_loop=$(losetup --find --show "$plan_dir/tail.img")
sed -e "s|linear HEAD_LOOP 0$|linear $head_loop 0|" \
    -e "s|linear TAIL_LOOP 0$|linear $tail_loop 0|" "$plan_dir/dm.table" > "$plan_dir/live.table"
dmsetup create zorin-disk < "$plan_dir/live.table"
```

Include the following drive in the door's QEMU arguments. It is read-write.

```sh
-drive file=/dev/mapper/zorin-disk,format=raw,cache=none,aio=native
```

On shutdown, wait for QEMU to exit, remove the mapping with
`dmsetup remove zorin-disk`, detach both loop devices with `losetup -d`, and
remove the temporary plan directory. Guest GPT writes land in the temporary
images. Writes within partitions go directly to the host partition devices.
