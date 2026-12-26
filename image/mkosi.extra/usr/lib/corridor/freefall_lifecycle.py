"""Do not leave a permission window or terminal group behind if Home exits."""
import ctypes
import os
import signal


def bind_to_parent(*, group=False):
    parent = os.getppid()

    def terminate(*_):
        if group and os.getpgrp() == os.getpid():
            os.killpg(os.getpid(), signal.SIGKILL)
        os._exit(143)

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), "parent-death signal")
    if os.getppid() != parent or parent == 1:
        terminate()
