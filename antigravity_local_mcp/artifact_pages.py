"""Page a private, already authorized artifact descriptor without retaining its bytes."""
import base64
import codecs
import hashlib
import os
import re
import sys
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from dataclasses import dataclass

from .errors import BridgeError


_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# At most 65,536 block hashes per store. Files over 256 MiB stream in
# bounded chunks with a fresh digest on every request.
_MAX_ENTRIES = 16
_MAX_BLOCKS = 4096
_MIN_BLOCK = 4096
_MAX_BLOCK = 65536


def encoded_content(data):
    """The same text or binary convention as artifact pages, for inline Git patches."""
    if not _CONTROL.search(data):
        try:
            return data.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            pass
    return base64.b64encode(data).decode("ascii"), "base64"


def _identity(stream):
    """Use the opened generation, even when its name has been unlinked or replaced."""
    try:
        fd = stream.fileno()
        info = os.fstat(fd)
        if sys.platform == "win32":
            import msvcrt
            from .windows import handle_change_time
            changed = handle_change_time(msvcrt.get_osfhandle(fd))
        else:
            changed = info.st_ctime_ns
        if info.st_ino and changed and info.st_nlink == 1:
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, changed
    except (AttributeError, OSError):
        pass  # Without a trustworthy identity every page needs full verification.
    return None


def _mismatch():
    return BridgeError("state_invalid", "Stored artifact does not match its SHA-256")


def _binary_range(offset, end):
    # A base64 character page may start and stop inside a four-character group.
    return offset // 4 * 3, (end + 3) // 4 * 3


def _binary_page(raw, offset, limit):
    start = offset % 4
    return base64.b64encode(raw)[start:start + limit].decode("ascii")


@dataclass(frozen=True)
class _Index:
    encoding: str
    total: int
    size: int
    block: int
    hashes: tuple[bytes, ...]
    positions: tuple[int, ...]
    characters: tuple[int, ...]

    def verified_range(self, stream, start, stop):
        first = start // self.block
        stream.seek(first * self.block)
        raw = bytearray()
        for i in range(first, (stop + self.block - 1) // self.block):
            data = stream.read(self.block)
            if hashlib.sha256(data).digest() != self.hashes[i]:
                raise _mismatch()
            raw.extend(data)
        return raw[start % self.block:stop - first * self.block]

    def content(self, stream, offset, limit):
        end = min(offset + limit, self.total)
        if offset >= end:
            return ""
        if self.encoding == "base64":
            start, stop = _binary_range(offset, end)
            raw = self.verified_range(stream, start, min(stop, self.size))
            return _binary_page(raw, offset, limit)
        first = bisect_right(self.characters, offset) - 1
        last = bisect_left(self.characters, end)
        raw = self.verified_range(stream, self.positions[first], self.positions[last])
        start = offset - self.characters[first]
        return raw.decode("utf-8")[start:start + limit]


def _scan(stream, digest, offset, limit, identity):
    """Hash the whole stream. Keep both possible pages until even the final byte is classified."""
    expected = identity[2] if identity else 0
    block = min(_MAX_BLOCK, max(_MIN_BLOCK, (expected + _MAX_BLOCKS - 1) // _MAX_BLOCKS))
    indexing = bool(identity) and expected <= block * _MAX_BLOCKS
    hashes, positions, characters = [], [0], [0]
    full = hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8")()
    start, stop = _binary_range(offset, offset + limit)
    binary, text = bytearray(), []
    size = total = 0
    stream.seek(0)
    while data := stream.read(block):
        full.update(data)
        binary.extend(data[max(0, start - size):max(0, stop - size)])
        size += len(data)
        if indexing and (size > expected or len(data) != block and size != expected):
            indexing = False
        if indexing:
            hashes.append(hashlib.sha256(data).digest())
        if decoder is not None:
            if _CONTROL.search(data):
                decoder = None
                continue
            try:
                part = decoder.decode(data)
            except UnicodeDecodeError:
                decoder = None
                continue
            if piece := part[max(0, offset - total):max(0, offset + limit - total)]:
                text.append(piece)
            total += len(part)
            if indexing:
                # A block can end up to three bytes into an incomplete code point.
                positions.append(size - len(decoder.getstate()[0]))
                characters.append(total)
    if full.hexdigest() != digest:
        raise _mismatch()
    if decoder is None or decoder.getstate()[0]:
        encoding = "base64"
        positions, characters = [], []
        total = (size + 2) // 3 * 4
        content = _binary_page(binary, offset, limit)
    else:
        encoding = "utf-8"
        content = "".join(text)
    if not indexing or size != expected:
        hashes = []
    return _Index(encoding, total, size, block, tuple(hashes), tuple(positions), tuple(characters)), content


@dataclass
class _Generation:
    """Concurrent first readers share a slot before any of them publishes an index."""
    index: _Index | None = None


class ArtifactPages:
    """Per-store metadata only. Workers never hold the cache lock across file I/O."""
    def __init__(self):
        self._lock = threading.Lock()
        self._indexes = OrderedDict()

    def _verified(self, stream, digest, offset, limit, identity):
        if identity is None:
            return _scan(stream, digest, offset, limit, None)
        key = digest, identity
        with self._lock:
            generation = self._indexes.get(key)
            if generation is None:
                generation = self._indexes[key] = _Generation()
                if len(self._indexes) > _MAX_ENTRIES:
                    self._indexes.popitem(last=False)
            else:
                self._indexes.move_to_end(key)
            index = generation.index
        try:
            if index is None:
                index, content = _scan(stream, digest, offset, limit, identity)
            else:
                content = index.content(stream, offset, limit)
            if _identity(stream) == identity:
                with self._lock:
                    # A failed block check invalidates even scans already in flight.
                    if self._indexes.get(key) is generation:
                        if index.hashes:
                            generation.index = index
                        return index, content
            # Discard any read-ahead. A concurrent forget may have unlinked
            # the file, so reverify the same open descriptor, never the name.
            stream.seek(0, os.SEEK_END)
            return _scan(stream, digest, offset, limit, None)
        except BridgeError:
            with self._lock:
                self._indexes.pop(key, None)
            raise

    def read(self, stream, digest, offset, limit):
        index, content = self._verified(stream, digest, offset, limit, _identity(stream))
        end = min(index.total, offset + limit)
        return {"artifact_id": digest, "sha256": digest, "encoding": index.encoding,
                "offset": offset, "content": content, "total_chars": index.total,
                "next_offset": end if end < index.total else None}
