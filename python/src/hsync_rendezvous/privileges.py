"""Keep a root-written identity readable by the service that owns its directory.

The packaged units run the node as a systemd ``DynamicUser`` while an operator
runs ``sudo hsync-rendezvous identity rotate``. Written as root, the new
identity would belong to root (mode 0600) and the service could no longer read
it. Switching to the service user first is not an option: its state directory
lives under ``/var/lib/private`` (mode 0700, root), which only the service's own
mount namespace can traverse. The command therefore writes as root and then
hands the file to the owner of its directory.
"""

from __future__ import annotations

import os
from pathlib import Path


def give_to_directory_owner(path: Path) -> None:
    """Make *path* belong to the owner of its directory when root wrote it.

    No-op off POSIX, when not running as root, or when the directory belongs to
    root (a root-run node keeps a root-owned identity).
    """
    if os.name != "posix" or os.geteuid() != 0:
        return
    st = path.parent.stat()
    if st.st_uid == 0:
        return
    os.chown(path, st.st_uid, st.st_gid, follow_symlinks=False)
