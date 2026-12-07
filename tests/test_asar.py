from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT  # noqa: F401

from claude_localize import asar, frontend_bundle


class HeaderTests(unittest.TestCase):
    def test_roundtrip(self):
        header = {"files": {"a.txt": {"size": 3, "offset": "0"}}}
        import json

        s = json.dumps(header, separators=(",", ":"))
        blob, _off = asar.header_area(s)
        _hs, back, parsed = asar.read_header(blob + b"\x00" * 8)
        self.assertEqual(back, s)
        self.assertEqual(parsed, header)

    def test_align4(self):
        for n in (0, 1, 3, 4, 5, 8):
            self.assertEqual(asar.align4(n) % 4, 0)
            self.assertGreaterEqual(asar.align4(n), n)


class BuildExtractTests(unittest.TestCase):
    def _make_source(self, root: Path) -> None:
        (root / "i18n").mkdir(parents=True)
        (root / "i18n" / "en-US.json").write_text('{"a":"Hello"}', encoding="utf-8")
        (root / "assets" / "v1").mkdir(parents=True)
        (root / "assets" / "v1" / "index-abc.js").write_text("console.log(1)", encoding="utf-8")
        # 两个内容完全相同的文件（asar 里会共享同一段数据）
        (root / "assets" / "v1" / "same1.bin").write_bytes(b"X" * 4096)
        (root / "assets" / "v1" / "same2.bin").write_bytes(b"X" * 4096)
        # unpacked 条目
        (root / "native.node").write_bytes(b"\x7fELF")

    def test_build_extract_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            self._make_source(src)
            out = base / "ion-dist.asar"
            frontend_bundle.build(src, out, unpacked={"native.node"})

            hs, _s, header = asar.read_header_file(out)
            entries = {p: e for p, e in asar.walk(header)}
            self.assertIn("i18n/en-US.json", entries)
            self.assertTrue(entries["native.node"].get("unpacked"))
            # 同内容共享 offset
            self.assertEqual(entries["assets/v1/same1.bin"]["offset"],
                             entries["assets/v1/same2.bin"]["offset"])
            # 每个非 unpacked 条目都有正确的 integrity
            data, _hs, _h = asar.load(out)
            for p, e in entries.items():
                if e.get("unpacked"):
                    continue
                body = asar.read_file(data, hs, e)
                self.assertEqual(e["integrity"]["hash"], hashlib.sha256(body).hexdigest(), p)

            dest = base / "back"
            extracted = frontend_bundle.extract(out, dest)
            self.assertEqual(extracted, {"native.node"})
            self.assertEqual((dest / "i18n" / "en-US.json").read_text(), '{"a":"Hello"}')
            self.assertEqual((dest / "assets/v1/same2.bin").read_bytes(), b"X" * 4096)
            # 普通文件保持原内容与权限；unpacked 内容和目录仍在包外保留。
            self.assertEqual((dest / "native.node").read_bytes(), b"\x7fELF")
            self.assertEqual(
                (Path(str(out) + ".unpacked") / "native.node").read_bytes(), b"\x7fELF"
            )
            self.assertFalse(extracted.executable)
            _hs, _s, rebuilt = asar.read_header_file(out)
            self.assertNotIn("executable", asar.find_entry(rebuilt, "i18n/en-US.json"))

    def test_executable_flag_survives_roundtrip(self):
        """executable 只认 asar 头里的原标记，不拿目录执行位反推。

        官方包里 unpacked 条目磁盘是 0755 但头里 executable=false
        （spawn-helper、github-mcp-server 等），用权限推断会把它们误标。
        """
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            src.mkdir()
            (src / "plain.txt").write_bytes(b"plain")
            tool = src / "tool.sh"
            tool.write_bytes(b"#!/bin/sh\n")
            tool.chmod(0o755)
            native = src / "native.node"
            native.write_bytes(b"native")
            native.chmod(0o755)

            first = base / "first.asar"
            frontend_bundle.build(src, first, unpacked={"native.node"})
            first_entries = dict(asar.walk(asar.read_header_file(first)[2]))
            # 直接 build 不带元数据：即使磁盘有执行位，也不写 executable
            self.assertNotIn("executable", first_entries["tool.sh"])
            self.assertNotIn("executable", first_entries["native.node"])
            self.assertNotIn("executable", first_entries["plain.txt"])

            # 造一个「头里标记为可执行」的包，验证往返保留
            marked = base / "marked.asar"
            dest0 = base / "seed"
            dest0.mkdir()
            (dest0 / "tool.sh").write_bytes(b"#!/bin/sh\n")
            (dest0 / "plain.txt").write_bytes(b"plain")
            meta = frontend_bundle.ExtractedAsar()
            meta.executable.add("tool.sh")
            frontend_bundle.build(dest0, marked, unpacked=meta)
            seeded = dict(asar.walk(asar.read_header_file(marked)[2]))
            self.assertTrue(seeded["tool.sh"]["executable"])
            self.assertNotIn("executable", seeded["plain.txt"])

            dest = base / "back"
            extracted = frontend_bundle.extract(marked, dest)
            self.assertEqual(extracted.executable, {"tool.sh"})
            self.assertTrue((dest / "tool.sh").stat().st_mode & 0o100)
            self.assertFalse((dest / "plain.txt").stat().st_mode & 0o111)

            second = base / "second.asar"
            frontend_bundle.build(dest, second, extracted)
            second_entries = dict(asar.walk(asar.read_header_file(second)[2]))
            self.assertTrue(second_entries["tool.sh"]["executable"])
            self.assertNotIn("executable", second_entries["plain.txt"])

    def test_unpacked_disk_mode_does_not_become_executable(self):
        """官方包的真实形态：unpacked 磁盘 0755，但头里没有 executable。"""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            src.mkdir()
            helper = src / "spawn-helper"
            helper.write_bytes(b"binary")
            helper.chmod(0o755)

            first = base / "first.asar"
            meta = frontend_bundle.ExtractedAsar()
            meta.unpacked.add("spawn-helper")
            frontend_bundle.build(src, first, unpacked=meta)
            entries = dict(asar.walk(asar.read_header_file(first)[2]))
            self.assertTrue(entries["spawn-helper"]["unpacked"])
            self.assertNotIn("executable", entries["spawn-helper"])

            dest = base / "back"
            extracted = frontend_bundle.extract(first, dest)
            self.assertEqual(extracted.executable, set())
            self.assertEqual(extracted.unpacked, {"spawn-helper"})

            second = base / "second.asar"
            frontend_bundle.build(dest, second, extracted)
            again = dict(asar.walk(asar.read_header_file(second)[2]))
            self.assertNotIn("executable", again["spawn-helper"])

    def test_extracted_equality_compares_executable(self):
        """__eq__ 必须连 executable 一起比。

        只比 unpacked 的话，「标记丢了」的往返断言会静默通过——
        两个 executable 不同的对象仍然相等。
        """
        a = frontend_bundle.ExtractedAsar()
        a.executable.add("x")
        b = frontend_bundle.ExtractedAsar()
        self.assertNotEqual(a, b, "executable 不同必须不相等")
        self.assertNotEqual(a, set(), "带 executable 不能等于空集合")

        c = frontend_bundle.ExtractedAsar()
        c.executable.add("x")
        self.assertEqual(a, c)

        d = frontend_bundle.ExtractedAsar()
        self.assertEqual(d, set(), "无 executable 且无 unpacked 等于空集合")

    def test_read_entry_file_only_reads_slice(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            self._make_source(src)
            out = base / "x.asar"
            frontend_bundle.build(src, out)
            self.assertEqual(
                asar.read_entry_file(out, "i18n/en-US.json"), b'{"a":"Hello"}'
            )
            self.assertIsNone(asar.read_entry_file(out, "nope"))
            self.assertTrue(asar.has_entry(out, "assets/v1/index-abc.js"))

    def test_verify_structure_rejects_missing_index(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            (src / "i18n").mkdir(parents=True)
            (src / "i18n" / "en-US.json").write_text("{}", encoding="utf-8")
            out = base / "x.asar"
            frontend_bundle.build(src, out)
            with self.assertRaises(SystemExit):
                frontend_bundle.verify_structure(out)


if __name__ == "__main__":
    unittest.main()