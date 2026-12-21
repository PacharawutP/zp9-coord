#!/usr/bin/env python3
"""Install the two runtime scripts in a NEW directory; never register or start a service."""
import argparse
import os
from pathlib import Path
import shutil
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True, help="a new private installation directory")
    args = parser.parse_args()
    if os.geteuid() == 0 or os.geteuid() != os.getuid() or not sys.platform.startswith("linux"):
        parser.error("requires non-root Linux")
    if sys.version_info < (3, 8):
        parser.error("requires Python 3.8 or newer")
    os.umask(0o077)
    src = Path(__file__).resolve().parent
    dst = args.prefix.expanduser().absolute()
    try:
        dst = Path.home().resolve() / dst.relative_to(Path.home())
    except ValueError:
        pass
    if dst.resolve() != dst:
        parser.error("install prefix cannot be a symlink or contain traversal")
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        dst.mkdir(mode=0o700)
        dst.chmod(0o700)
    except FileExistsError:
        parser.error("prefix exists; install into a new directory")
    made = []
    try:
        for name in ("zp9-coord", "zp9_coord_daemon.py"):
            with (src / name).open("rb") as source, (dst / name).open("xb") as target:
                made.append(dst / name)
                shutil.copyfileobj(source, target)
            (dst / name).chmod(0o700)
    except BaseException:
        for path in reversed(made):
            path.unlink()
        dst.rmdir()
        raise
    print("Installed. No service started. Run", dst / "zp9-coord", "self-test")


if __name__ == "__main__":
    main()
