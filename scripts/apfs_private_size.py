#!/usr/bin/env python3
"""Measure APFS allocated and unshared bytes for directory trees, and the container's free space.

Unshared ("private") size comes from getattrlist(ATTR_CMNEXT_PRIVATESIZE). Blocks shared by APFS clones are
excluded from it, so a tree's unshared total is the space that deleting the tree frees; its allocated total is
the upper bound that `du` reports. A file whose unshared size cannot be read is counted at its allocated size
and reported separately as unknown.

Usage:
    apfs_private_size.py PATH [PATH ...]      one line per path, then JSON
    apfs_private_size.py PATHS.txt            one path per line
"""
from __future__ import annotations

import ctypes
import ctypes.util
from dataclasses import asdict, dataclass
import json
import os
import plistlib
import stat
import struct
import subprocess
import sys
import time

ATTR_CMN_RETURNED_ATTRS = 0x80000000
ATTR_CMNEXT_PRIVATESIZE = 0x00000008
FSOPT_NOFOLLOW = 0x1
FSOPT_ATTR_CMN_EXTENDED = 0x20
ATTRIBUTE_BUFFER_BYTES = 64
RETURNED_FORK_ATTRIBUTES_OFFSET = 4 + 16         # length word, then four of the five returned attribute groups
PRIVATE_SIZE_OFFSET = 4 + 20                     # length word, then the whole returned attribute set
GIB = 1024 ** 3


class AttributeList(ctypes.Structure):
    _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_uint16),
                ("commonattr", ctypes.c_uint32), ("volattr", ctypes.c_uint32),
                ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32),
                ("forkattr", ctypes.c_uint32)]


@dataclass
class TreeMeasurement:
    """Totals for one tree. `newest_change` is the latest modification or status change of any entry."""
    allocated_bytes: int = 0
    private_bytes: int = 0
    unknown_bytes: int = 0
    files: int = 0
    newest_change: float = 0.0
    special_files: int = 0                        # sockets, pipes and devices: evidence of a live owner
    partial: bool = False                         # the deadline passed or a directory could not be read


class PrivateSizeReader:
    """Reads one file's unshared size. On a system without getattrlist it reports every size as unknown."""
    def __init__(self):
        self.attributes = AttributeList(5, 0, ATTR_CMN_RETURNED_ATTRS, 0, 0, 0, ATTR_CMNEXT_PRIVATESIZE)
        self.buffer = ctypes.create_string_buffer(ATTRIBUTE_BUFFER_BYTES)
        try:
            self.getattrlist = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True).getattrlist
        except (OSError, AttributeError, TypeError):
            self.getattrlist = None

    def read(self, path):
        if self.getattrlist is None:
            return None
        result = self.getattrlist(os.fsencode(path), ctypes.byref(self.attributes), self.buffer,
                                  ATTRIBUTE_BUFFER_BYTES, FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED)
        if result != 0:
            return None
        returned = struct.unpack_from("<I", self.buffer.raw, RETURNED_FORK_ATTRIBUTES_OFFSET)[0]
        if not returned & ATTR_CMNEXT_PRIVATESIZE:
            return None
        return struct.unpack_from("<q", self.buffer.raw, PRIVATE_SIZE_OFFSET)[0]


def measure_tree(root, *, reader=None, deadline=None, excluded=None, clock=time.monotonic):
    """Sum a file or directory tree without following links or leaving its volume.

    `excluded` is called with each directory path before it is opened; a true result skips it unread, which
    is how privacy-protected directories are never touched. A hard-linked file is counted once.
    """
    reader = reader or PrivateSizeReader()
    total = TreeMeasurement()
    try:
        origin = os.lstat(root)
    except OSError:
        total.partial = True
        return total
    linked = set()

    def count(path, details):
        total.newest_change = max(total.newest_change, details.st_mtime, details.st_ctime)
        if stat.S_ISREG(details.st_mode):
            if details.st_nlink > 1:
                if details.st_ino in linked:
                    return
                linked.add(details.st_ino)
            allocated = details.st_blocks * 512
            private = reader.read(path)
            total.files += 1
            total.allocated_bytes += allocated
            if private is None:
                total.unknown_bytes += allocated
                total.private_bytes += allocated
            else:
                total.private_bytes += min(private, allocated)
        elif not (stat.S_ISDIR(details.st_mode) or stat.S_ISLNK(details.st_mode)):
            total.special_files += 1

    count(os.fspath(root), origin)
    if not stat.S_ISDIR(origin.st_mode):
        return total
    pending = [os.fspath(root)]
    while pending:
        directory = pending.pop()
        if deadline is not None and clock() >= deadline:
            total.partial = True
            return total
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        details = entry.stat(follow_symlinks=False)
                    except OSError:
                        total.partial = True
                        continue
                    if stat.S_ISDIR(details.st_mode):
                        if details.st_dev != origin.st_dev or (excluded and excluded(entry.path)):
                            continue
                        total.newest_change = max(total.newest_change, details.st_mtime, details.st_ctime)
                        pending.append(entry.path)
                    else:
                        count(entry.path, details)
        except OSError:
            total.partial = True
    return total


def container_space(volume="/", run=subprocess.run):
    """(total bytes, free bytes, source) of the APFS container holding `volume`.

    `diskutil info` reports the container's current free space; `df` and statvfs trail it for minutes after a
    deletion because APFS frees space asynchronously, so they are only the fallback.
    """
    try:
        result = run(["/usr/sbin/diskutil", "info", "-plist", volume], capture_output=True, check=True, timeout=30)
        information = plistlib.loads(result.stdout)
        total, free = information["APFSContainerSize"], information["APFSContainerFree"]
        if type(total) is int and type(free) is int and 0 <= free <= total and total > 0:
            return total, free, "diskutil"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        pass
    details = os.statvfs(volume)
    return details.f_blocks * details.f_frsize, details.f_bavail * details.f_frsize, "statvfs"


def main(arguments):
    if not arguments or arguments[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if arguments else 2
    if len(arguments) == 1 and arguments[0].endswith(".txt"):
        with open(arguments[0], encoding="utf-8") as handle:
            roots = [line.rstrip("\n") for line in handle if line.strip()]
    else:
        roots = arguments
    reader, report = PrivateSizeReader(), {}
    for root in roots:
        measurement = measure_tree(root, reader=reader)
        report[root] = asdict(measurement)
        print(f"{measurement.allocated_bytes / GIB:8.2f} allocated  {measurement.private_bytes / GIB:8.2f} unshared  "
              f"{measurement.unknown_bytes / GIB:6.2f} unknown  {root}", file=sys.stderr, flush=True)
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
