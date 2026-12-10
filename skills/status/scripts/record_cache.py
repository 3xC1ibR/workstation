"""Parsed inbox records, kept while the file on disk is unchanged.

Report and delivery versions are published as immutable directories, yet the review list
reread and revalidated every manifest and report document on every request. A cached value
is reused only while the file's inode, modification time, size and mode are unchanged, so a
replaced or rewritten file is always read again. Read failures are never cached.
"""
from __future__ import annotations

from collections import OrderedDict
import os
import threading


class RecordCache:
    def __init__(self, capacity=8192):
        self.capacity = capacity
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    @staticmethod
    def signature(path):
        try:
            metadata = os.stat(path, follow_symlinks=False)
        except OSError:
            return None
        return (metadata.st_ino, metadata.st_mtime_ns, metadata.st_size, metadata.st_mode)

    def load(self, path, parse):
        """parse(path) for a changed or new file; the retained value for an unchanged one."""
        key, signature = os.fspath(path), self.signature(path)
        if signature is not None:
            with self.lock:
                entry = self.entries.get(key)
                if entry is not None and entry[0] == signature:
                    self.entries.move_to_end(key)
                    return entry[1]
        value = parse(path)
        if signature is not None and self.signature(path) == signature:     # unchanged while it was read
            with self.lock:
                self.entries[key] = (signature, value)
                self.entries.move_to_end(key)
                while len(self.entries) > self.capacity:
                    self.entries.popitem(last=False)
        return value
