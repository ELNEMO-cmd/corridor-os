"""Linux x86_64. Apply restrictions in a disposable, single-threaded launcher."""
import ctypes
import os
import struct
import sys


def restrict(goose, mcp, port):
    libc = ctypes.CDLL(None, use_errno=True)

    def check(rc):
        if rc < 0:
            raise OSError(ctypes.get_errno(), "Landlock")
        return rc

    # linux/landlock.h. ABI 10 includes pathname Unix sockets and UDP.
    if os.uname().machine != "x86_64" or check(libc.syscall(444, 0, 0, 1)) < 10:
        raise RuntimeError("Landlock ABI 10 gerekli")
    rules = struct.pack("=QQQ", (1 << 17) - 1, 15, 3)
    fd = check(libc.syscall(444, rules, len(rules), 0))

    def allow(path, mask):
        handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            check(libc.syscall(445, fd, 1, struct.pack("=Qi", mask, handle), 0))
        finally:
            os.close(handle)

    for path in (goose, "/usr/bin/python3", "/lib64/ld-linux-x86-64.so.2"):
        allow(path, 5)  # read and execute, no shell or file utilities
    for path in ("/usr/lib", "/usr/share/zoneinfo"):
        allow(path, 12)
    allow(mcp, 5)  # pinned Rust MCP executable: read + execute, no other commands
    allow("/etc/ssl/certs/ca-certificates.crt", 4)
    allow("/dev/urandom", 4)
    allow("/etc/ld.so.cache", 4)
    allow("/dev/null", 6)
    allow(".", sum(1 << i for i in (1, 2, 3, 4, 5, 7, 8, 9, 13, 14, 16)))
    check(libc.syscall(445, fd, 2, struct.pack("=QQ", 2, port), 0))
    check(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
    check(libc.syscall(446, fd, 0))
    os.close(fd)


if __name__ == "__main__":
    restrict(sys.argv[3], sys.argv[1], int(sys.argv[2]))
    os.execv(sys.argv[3], sys.argv[3:])
