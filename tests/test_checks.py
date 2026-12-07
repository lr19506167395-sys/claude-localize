"""状态统计与官方桌面词表读取。

回归背景：`status()` 曾经合并桌面层时不传 `official=`，只跟内置
`desktop.json`（约 1200 条）比，把官方自带的 `zh-Hans`（约 1900 条）
完全漏掉，于是实际约 97% 的桌面层被报成 47%。安装路径本身是对的，
错的只是统计口径——但它会让人误以为桌面层没汉化。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import make_app

from claude_localize import asar, checks, discover, merger


def _make_asar(path: Path, files: dict[str, bytes]) -> None:
    """造一个最小 asar：直接写 header + payload。"""
    offset = 0
    header = {"files": {}}
    payload = bytearray()
    for rel, body in files.items():
        node = header["files"]
        parts = rel.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {"files": {}})["files"]
        node[parts[-1]] = {"size": len(body), "offset": str(offset)}
        payload += body
        offset += len(body)

    header_string = json.dumps(header, separators=(",", ":"))
    blob = header_string.encode("utf-8")
    payload_size = asar.align4(4 + len(blob))
    header_size = 4 + payload_size
    import struct

    with path.open("wb") as f:
        f.write(struct.pack("<II", 4, header_size))
        f.write(struct.pack("<II", payload_size, len(blob)))
        f.write(blob)
        f.write(b"\x00" * (payload_size - 4 - len(blob)))
        f.write(payload)


class OfficialDesktopTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)
        self.app = make_app(self.base)
        self.inst = discover.ClaudeInstall(self.app, "18.0.0", "zh-CN")
        self.addCleanup(self._td.cleanup)

    def test_reads_official_zh_hans_from_asar(self):
        _make_asar(
            self.app / "Contents" / "Resources" / "app.asar",
            {"resources/i18n/zh-Hans.json": b'{"a":"\xe4\xb8\xad"}'},
        )
        self.assertEqual(checks.official_desktop(self.inst), {"a": "中"})

    def test_never_reads_our_own_zh_cn_as_official(self):
        """zh-CN 是我们自己装进去的产物，拿它当官方源会自反馈。"""
        _make_asar(
            self.app / "Contents" / "Resources" / "app.asar",
            {
                "resources/i18n/zh-Hans.json": b'{"a":"\xe5\xae\x98"}',
                "resources/i18n/zh-CN.json": b'{"a":"\xe6\x88\x91"}',
            },
        )
        self.assertEqual(checks.official_desktop(self.inst), {"a": "官"})

    def test_empty_when_no_official_pack(self):
        _make_asar(
            self.app / "Contents" / "Resources" / "app.asar",
            {"resources/i18n/en-US.json": b'{"a":"A"}'},
        )
        self.assertEqual(checks.official_desktop(self.inst), {})

    def test_prefers_unpacked_work_dir(self):
        work = self.base / "work"
        (work / "resources" / "i18n").mkdir(parents=True)
        (work / "resources" / "i18n" / "zh-Hans.json").write_text(
            '{"a":"解包"}', encoding="utf-8"
        )
        self.assertEqual(checks.official_desktop(self.inst, work), {"a": "解包"})


class StatusCountsOfficialTests(unittest.TestCase):
    """status() 的桌面层统计必须把官方词表算进去。"""

    def test_merge_with_official_beats_pack_only(self):
        en = {"a": "A", "b": "B"}
        pack = {"a": "甲"}
        official = {"b": "乙"}

        _, st_without, _ = merger.merge(en, pack)
        _, st_with, _ = merger.merge(en, pack, official=official)

        self.assertEqual(st_without.counts.get("english"), 1)
        self.assertEqual(st_with.counts.get("english", 0), 0)
        self.assertEqual(st_with.counts.get("official"), 1)
        self.assertGreater(
            st_with.coverage(),
            st_without.coverage(),
            "计入官方词表后覆盖率必须更高",
        )

    def test_status_passes_official_to_desktop_merge(self):
        """锁住调用点：漏传 official= 就是当初 47% 误报的根因。"""
        import inspect

        source = inspect.getsource(checks.status)
        self.assertIn("official=official_desktop(inst)", source)
