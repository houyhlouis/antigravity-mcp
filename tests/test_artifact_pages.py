"""Exact v1 artifact pages and underlying stream byte counts."""
import asyncio
import base64
import ctypes
import hashlib
import io
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from antigravity_local_mcp import lifecycle
from antigravity_local_mcp.deferred_files import DeferredFiles
from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.security import private_file
from antigravity_local_mcp.store import Store
from tests.helpers import Files, Harness


class CountingStream:
    def __init__(self, stream, after_read=None):
        self.stream = stream
        self.count = 0
        self.after_read = after_read

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def read(self, *args):
        data = self.stream.read(*args)
        if not self.count and self.after_read:
            self.after_read()
        self.count += len(data)
        return data

    def readinto(self, buffer):
        count = self.stream.readinto(buffer)
        self.count += count
        return count


class ArtifactPages(Files, unittest.TestCase):
    def setUp(self):
        self.files()
        self.store = self.open_store()
        self.tid = self.owner()

    def open_store(self):
        store = Store(self.config.state_dir)
        self.addCleanup(store.close)
        return store

    def owner(self):
        task = lifecycle.new_task(self.store.project(self.work), {}, [])
        lifecycle.closed(task)
        self.store.save_task(task)
        return task["task_id"]

    def page(self, digest, offset, limit, tid=None, after_read=None):
        path = self.store.artifact_path(tid or self.tid, digest)
        with os.fdopen(private_file(path, os.O_RDONLY, share_delete=True), "rb") as stream:
            reader = CountingStream(stream, after_read)
            return self.store.artifact_page(reader, digest, offset, limit), reader.count

    def check_pages(self, data, encoding):
        text = data.decode() if encoding == "utf-8" else base64.b64encode(data).decode("ascii")
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(self.store.artifact(self.tid, data),
                         {"artifact_id": digest, "sha256": digest, "size_bytes": len(data)})

        def check(offset, limit):
            end = min(offset + limit, len(text))
            page, _ = self.page(digest, offset, limit)
            self.assertEqual(page, {"artifact_id": digest, "sha256": digest, "encoding": encoding,
                                    "content": text[offset:end], "offset": offset, "total_chars": len(text),
                                    "next_offset": end if end < len(text) else None})
            return page

        parts, offset = [], 0
        for size in (1, 2, 3, 4, 5, 65535, 65536, 65537):
            if offset is None:
                break
            page = check(offset, size)
            parts.append(page["content"])
            offset = page["next_offset"]
        while offset is not None:
            page = check(offset, 1048576)
            parts.append(page["content"])
            offset = page["next_offset"]
        joined = "".join(parts)
        self.assertEqual(joined.encode() if encoding == "utf-8" else base64.b64decode(joined, validate=True), data)
        for offset in (2**63-1, len(text), max(len(text)-1, 0), len(text)//2, 0):
            check(offset, 1)

    def test_utf8_exact_pages_and_character_offsets(self):
        for data in (b"", b"\t\r\n\x7f token=synthetic\r\n", "é💡漢e\u0301".encode(),
                     b"x"*65535 + "💡漢éa".encode()*110000 + b"end"):
            with self.subTest(length=len(data)):
                self.check_pages(data, "utf-8")

    def test_base64_control_invalid_utf8_and_padding(self):
        for data in (b"\x00", b"\x0b\x0c", b"\x08\x0e\x1f", b"\xc0\xaf", b"\xed\xa0\x80",
                     b"y"*65535 + b"\xf0\x9f", b"a"*65536 + b"\x00", bytes(range(256))*513):
            with self.subTest(length=len(data), prefix=data[:3]):
                self.check_pages(data, "base64")

    def test_one_full_verification_then_bounded_reads(self):
        for data, offset, limit, pages, budget in (
            (b"a"*(4 << 20), 0, 65536, 2, 65536),
            (b"b"*(2 << 20), 0, 1, 3, 32768),
            ("a漢💡é".encode()*220000, 765431, 1, 3, 65536),
            (b"\x00"*(2 << 20), 1999997, 5, 3, 65536),
        ):
            with self.subTest(length=len(data), offset=offset, limit=limit):
                digest = self.store.artifact(self.tid, data)["artifact_id"]
                counts = [self.page(digest, offset + i*limit, limit)[1] for i in range(pages)]
                self.assertGreaterEqual(counts[0], len(data))
                self.assertLessEqual(sum(counts), len(data) + pages*budget, counts)
                for count in counts[1:]:
                    self.assertGreater(count, 0)
                    self.assertLessEqual(count, budget)

    def test_full_digest_checked_after_restart_same_size_change_and_replacement(self):
        data = b"evidence" * 65536
        digest = self.store.artifact(self.tid, data)["artifact_id"]
        self.page(digest, 0, 1)
        self.store.close()
        self.store = self.open_store()
        self.assertGreaterEqual(self.page(digest, 0, 1)[1], len(data))
        path = self.store.artifact_path(self.tid, digest)
        for replace in (False, True):
            with self.subTest(replace=replace):
                old = path.stat()
                target = path.with_name("replacement") if replace else path
                with os.fdopen(private_file(target, os.O_CREAT | os.O_WRONLY | os.O_TRUNC), "wb") as stream:
                    stream.write(data[:-1] + b"!")
                os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))
                if replace:
                    os.replace(target, path)
                with self.assertRaises(BridgeError) as caught:
                    self.page(digest, 0, 1)
                self.assertEqual(caught.exception.code, "state_invalid")
                path.write_bytes(data)
                self.assertEqual(self.page(digest, 0, 1)[0]["content"], "e")

    def test_edit_during_scan_or_cached_read_and_unlink_during_read(self):
        for warm in (False, True):
            data = (b"old" if warm else b"new") * 65536
            digest = self.store.artifact(self.tid, data)["artifact_id"]
            path = self.store.artifact_path(self.tid, digest)
            if warm:
                self.page(digest, 0, 1)

            def edit():
                old = path.stat()
                path.write_bytes(b"?" + data[1:])
                os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 10**9))

            with self.subTest(warm=warm):
                with self.assertRaises(BridgeError) as caught:
                    self.page(digest, 0, 1, after_read=edit)
                self.assertEqual(caught.exception.code, "state_invalid")

        digest = self.store.artifact(self.tid, b"exact" * 20000)["artifact_id"]
        self.page(digest, 0, 1)
        page, _ = self.page(digest, 0, 5, after_read=lambda: self.store.forget(self.tid))
        self.assertEqual(page["content"], "exact")

    def test_unavailable_identity_requires_full_verification(self):
        data = b"x" * 65536
        digest = self.store.artifact(self.tid, data)["artifact_id"]
        self.page(digest, 0, 1)
        for _ in range(2):
            reader = CountingStream(io.BytesIO(data))
            self.store.artifact_page(reader, digest, 0, 1)
            self.assertEqual(reader.count, len(data))
        with self.assertRaises(BridgeError) as caught:
            self.store.artifact_page(io.BytesIO(data[:-1] + b"?"), digest, 0, 1)
        self.assertEqual(caught.exception.code, "state_invalid")

    def test_failed_block_invalidates_the_whole_generation_until_repaired(self):
        data = b"x" * 16384
        digest = self.store.artifact(self.tid, data)["artifact_id"]
        path = self.store.artifact_path(self.tid, digest)
        with patch("antigravity_local_mcp.artifact_pages._identity", return_value=(1, 1, len(data), 1, 1)):
            self.page(digest, 0, 1)
            path.write_bytes(data[:-1] + b"!")
            for offset in (len(data) - 1, 0, len(data)):
                with self.subTest(offset=offset):
                    with self.assertRaises(BridgeError) as caught:
                        self.page(digest, offset, 1)
                    self.assertEqual(caught.exception.code, "state_invalid")
            path.write_bytes(data)
            self.assertEqual(self.page(digest, 0, 1)[1], len(data))
            self.assertLess(self.page(digest, 0, 1)[1], len(data))

    def test_inflight_scan_cannot_republish_a_generation_rejected_by_another_reader(self):
        data = b"x" * 16384
        digest = self.store.artifact(self.tid, data)["artifact_id"]
        path = self.store.artifact_path(self.tid, digest)

        def reject():
            # The outer scan has already read block zero. A second reader
            # finishes its scan first and then detects damage in that block.
            self.page(digest, 0, 1)
            path.write_bytes(b"!" + data[1:])
            with self.assertRaises(BridgeError) as caught:
                self.page(digest, 0, 1)
            self.assertEqual(caught.exception.code, "state_invalid")

        with patch("antigravity_local_mcp.artifact_pages._identity", return_value=(1, 1, len(data), 1, 1)):
            with self.assertRaises(BridgeError) as caught:
                self.page(digest, 0, 1, after_read=reject)
            self.assertEqual(caught.exception.code, "state_invalid")
            with self.assertRaises(BridgeError) as caught:
                self.page(digest, len(data) - 1, 1)
            self.assertEqual(caught.exception.code, "state_invalid")

    def test_windows_change_time_uses_the_open_handle_and_falls_back_if_denied(self):
        from antigravity_local_mcp import artifact_pages, windows

        data = b"12345" * 20000
        digest = self.store.artifact(self.tid, data)["artifact_id"]
        changed = 123

        def basic(handle, kind, output, length):
            self.assertEqual((handle, kind, length), (333, 0, ctypes.sizeof(windows.FileBasicInfo)))
            if changed is None:
                raise PermissionError
            ctypes.cast(output, ctypes.POINTER(windows.FileBasicInfo)).contents.changed = changed
            return True

        api = SimpleNamespace(kernel=SimpleNamespace(GetFileInformationByHandleEx=basic), check=self.assertTrue)
        path = self.store.artifact_path(self.tid, digest)
        with os.fdopen(private_file(path, os.O_RDONLY), "rb") as stream:
            with patch.object(artifact_pages, "sys", SimpleNamespace(platform="win32")), \
                 patch.dict(sys.modules, msvcrt=SimpleNamespace(get_osfhandle=lambda fd: 333)), \
                 patch.object(windows, "api", return_value=api):
                def count():
                    reader = CountingStream(stream)
                    self.store.artifact_page(reader, digest, 0, 1)
                    return reader.count

                self.assertEqual(count(), len(data))
                self.assertLess(count(), len(data))
                changed = 456
                self.assertEqual(count(), len(data))
                changed = None
                self.assertEqual(count(), len(data))

    def test_cache_and_index_limits_fall_back_to_correct_streaming_pages(self):
        from antigravity_local_mcp import artifact_pages
        with patch.multiple(artifact_pages, _MAX_ENTRIES=2, _MAX_BLOCKS=2):
            digests = [self.store.artifact(self.tid, bytes([letter]) * 80000)["artifact_id"] for letter in b"abc"]
            for digest in digests:
                self.page(digest, 1000, 1)
            self.assertEqual(self.page(digests[0], 0, 1)[1], 80000)
            self.check_pages("é💡".encode() * 30000, "utf-8")
            self.check_pages(b"\x00" * 180000, "base64")

    def test_deferred_shared_and_forgotten_ownership(self):
        other, stranger = self.owner(), self.owner()
        text = "exact private 東京" * 10000
        digest = self.store.stage_artifact(self.tid, "turn-1", text)["artifact_id"]
        with self.assertRaises(BridgeError) as waiting:
            self.page(digest, 0, 1)
        self.assertEqual(waiting.exception.code, "state_conflict")
        self.store.close()
        self.store = self.open_store()
        DeferredFiles(self.store, lambda: None).retry()
        self.assertEqual(self.page(digest, 0, 5)[0]["content"], "exact")
        self.store.artifact(other, text)
        self.store.forget(self.tid)
        for tid in (stranger, self.tid):
            with self.assertRaises(BridgeError) as caught:
                self.page(digest, 0, 1, tid)
            self.assertEqual(caught.exception.code, "not_found")
        path = self.store.artifact_path(other, digest)
        with os.fdopen(private_file(path, os.O_RDONLY, share_delete=True), "rb") as stream:
            self.store.forget(other)
            self.assertEqual(self.store.artifact_page(stream, digest, 0, 5)["content"], "exact")
        self.assertFalse(path.exists())


class ConcurrentArtifactPages(Harness):
    async def test_verified_reads_run_off_loop_and_still_check_each_private_open(self):
        task = lifecycle.new_task(self.store.project(self.work), {}, [])
        lifecycle.closed(task)
        self.store.save_task(task)
        tid = task["task_id"]
        text = "漢é💡x" * 40000
        digest = self.store.artifact(tid, text)["artifact_id"]
        args = {"task_id": tid, "view": "artifact", "artifact_id": digest}
        owner = threading.get_ident()
        ready = threading.Barrier(2, timeout=5)
        read = self.store.artifact_page

        def together(*args):
            self.assertNotEqual(threading.get_ident(), owner)
            ready.wait()
            return read(*args)

        with patch.object(self.store, "artifact_page", together):
            for _ in range(2):
                left, right = await asyncio.gather(self.call("get", **args), self.call("get", **args, offset=65536))
                self.assertEqual(left["content"] + right["content"], text[:131072])
        with self.assert_code("invalid_arguments"):
            await self.call("get", **args, limit=1048577)
        path = self.store.artifact_path(tid, digest)
        path.with_name("another-link").hardlink_to(path)
        with self.assert_code("invalid_arguments"):
            await self.call("get", **args)
