#!/usr/bin/env python3
"""Independent schedule runner. Invoked by system cron every minute."""
import fcntl
import os
import sys

os.environ.setdefault("M7A_DATA_DIR", "/vol1/@appdata/m7a")
os.environ.setdefault("M7A_APP_DEST", "/vol1/@appcenter/m7a")
sys.path.insert(0, "/vol1/@appcenter/m7a/panel")

import panel  # noqa: E402


def main():
    lock_path = panel.DATA / "scheduler.lock"
    with open(lock_path, "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        panel.scheduler_tick()


if __name__ == "__main__":
    main()
