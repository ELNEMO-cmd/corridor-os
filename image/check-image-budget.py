#!/usr/bin/env python3
"""Read-only deployment size check: new artifacts + rollback artifacts + state reserve."""
import argparse
from pathlib import Path


def artifacts(directory):
    paths = [directory / name for name in ("root.erofs", "root.erofs.verity", "corridor.efi")]
    return sum(path.stat().st_size for path in paths)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--new", required=True, type=Path)
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument("--capacity-gib", type=float, default=4)
    parser.add_argument("--reserve-mib", type=float, default=256)
    args = parser.parse_args()
    if args.capacity_gib <= 0 or args.reserve_mib < 0:
        parser.error("capacity must be positive and reserve nonnegative")
    new, old = artifacts(args.new), artifacts(args.previous)
    total = new + old + int(args.reserve_mib * 2**20)
    capacity = int(args.capacity_gib * 2**30)
    print(f"new={new / 2**30:.3f} GiB previous={old / 2**30:.3f} GiB "
          f"reserve={args.reserve_mib:.0f} MiB total={total / 2**30:.3f}/{args.capacity_gib:.3f} GiB")
    if total > capacity:
        parser.exit(1, "Image and rollback exceed capacity; do not deploy.\n")


if __name__ == "__main__":
    main()
