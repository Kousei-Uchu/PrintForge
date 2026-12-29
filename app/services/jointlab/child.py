"""The process Forge runs JointLab in. It ends when Forge does, however Forge ends."""
import os
import sys
import threading

import jointlab


def _watch_parent() -> None:
    sys.stdin.buffer.read()          # returns only when Forge's end of the pipe closes
    os._exit(0)


if __name__ == "__main__":
    threading.Thread(target=_watch_parent, daemon=True).start()
    jointlab.serve(open_browser=False, port=int(sys.argv[1]), home=sys.argv[2])
