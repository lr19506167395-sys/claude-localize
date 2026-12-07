"""安装流程的失败回滚。

重点是 locale：安装会先写 `zh-CN`（防止 Claude 启动时把配置写回 en-US），
但之后任何一步失败，都必须把每份配置恢复到安装前的原值。
历史上出现过「配置要求中文、app 却是旧版/英文」的不一致状态，
以及回滚时一律写 en-US 覆盖掉用户原本设置的问题。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import make_app

from claude_localize import backup, discover, installer


class LocaleSnapshotTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)
        self.addCleanup(self._td.cleanup)

        self.cfg_dir = self.base / "Application Support" / "Claude-3p"
        self.cfg_dir.mkdir(parents=True)
        self.cfg = self.cfg_dir / "config.json"
        self.cfg.write_text(
            json.dumps({"locale": "en-US", "keep": 1}), encoding="utf-8"
        )
        self.app = make_app(self.base)
        self.inst = discover.ClaudeInstall(
            self.app, "18.0.0", "en-US", config_paths=[self.cfg]
        )

    def _read(self) -> dict:
        return json.loads(self.cfg.read_text(encoding="utf-8"))

    def test_snapshot_then_restore_returns_original(self):
        snap = self.inst.read_locale_snapshot()
        self.inst.write_locale("zh-CN")
        self.assertEqual(self._read()["locale"], "zh-CN")

        self.inst.restore_locale_snapshot(snap, written="zh-CN")
        self.assertEqual(self._read()["locale"], "en-US")
        self.assertEqual(self._read()["keep"], 1, "其他配置项不能丢")

    def test_restore_does_not_force_en_us(self):
        """用户原本设的是 ja-JP，回滚必须回到 ja-JP，不是 en-US。"""
        self.cfg.write_text(json.dumps({"locale": "ja-JP"}), encoding="utf-8")
        snap = self.inst.read_locale_snapshot()
        self.inst.write_locale("zh-CN")
        self.inst.restore_locale_snapshot(snap, written="zh-CN")
        self.assertEqual(self._read()["locale"], "ja-JP")

    def test_restore_keeps_value_changed_by_someone_else(self):
        """回滚只撤销我们自己写的那次。

        如果期间用户或 Claude 把 locale 改成了别的值，回滚就是覆盖别人的
        修改——比留下「配置与 app 不一致」更糟。
        """
        snap = self.inst.read_locale_snapshot()
        self.inst.write_locale("zh-CN")
        # 模拟失败窗口里用户自己改了设置
        self.cfg.write_text(
            json.dumps({"locale": "ja-JP", "keep": 1}), encoding="utf-8"
        )
        self.inst.restore_locale_snapshot(snap, written="zh-CN")
        self.assertEqual(self._read()["locale"], "ja-JP", "不能覆盖用户中途的修改")
        self.assertEqual(self._read()["keep"], 1)

    def test_unreadable_config_is_never_overwritten(self):
        """配置解析失败时，write_locale 必须整个跳过。

        旧实现用 ``cfg = {}`` 重写文件，会把用户原有的全部设置
        （主题、快捷键、窗口状态…）抹掉，而且不可恢复。
        """
        original = "{ 不是 JSON，但里面有用户的重要设置"
        self.cfg.write_text(original, encoding="utf-8")
        snap = self.inst.read_locale_snapshot()
        self.assertIsNone(snap[self.cfg], "读不出来要记为 None，回滚时不碰")

        self.inst.write_locale("zh-CN")
        self.assertEqual(
            self.cfg.read_text(encoding="utf-8"),
            original,
            "无法解析的配置绝不能被覆盖",
        )

        self.inst.restore_locale_snapshot(snap, written="zh-CN")
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), original)

    def test_non_object_config_is_never_overwritten(self):
        """顶层不是 JSON 对象时同样跳过，不能用 {} 重写。"""
        original = '["数组形态"]'
        self.cfg.write_text(original, encoding="utf-8")
        self.inst.write_locale("zh-CN")
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), original)

    def test_config_without_locale_key_removes_it_on_rollback(self):
        """原本没有 locale 键的配置，回滚必须把这个键删掉。

        旧实现用 None 同时表示「键不存在」和「读不到」，回滚时一律 continue，
        结果安装失败后永远留着 locale=zh-CN：app 是英文、配置却要求中文。
        """
        self.cfg.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
        snap = self.inst.read_locale_snapshot()
        self.assertIs(snap[self.cfg], discover.MISSING)

        self.inst.write_locale("zh-CN")
        self.assertEqual(self._read()["locale"], "zh-CN")

        self.inst.restore_locale_snapshot(snap, written="zh-CN")
        data = self._read()
        self.assertNotIn("locale", data, "原本没有的键要删掉")
        self.assertEqual(data["theme"], "dark", "其他设置必须保留")

    def test_missing_config_file_is_not_created_by_rollback(self):
        """配置原本不存在时，回滚不能凭空创建文件。"""
        missing = self.base / "Claude" / "config.json"
        (self.base / "Claude").mkdir()
        inst = discover.ClaudeInstall(
            self.app, "18.0.0", "en-US", config_paths=[missing]
        )
        snap = inst.read_locale_snapshot()
        inst.write_locale("zh-CN")
        inst.restore_locale_snapshot(snap, written="zh-CN")
        self.assertFalse(missing.exists())

    def test_write_locale_preserves_other_keys(self):
        self.inst.write_locale("zh-CN")
        data = self._read()
        self.assertEqual(data["locale"], "zh-CN")
        self.assertEqual(data["keep"], 1)


class InstallRollbackTests(unittest.TestCase):
    """install() 在写入 locale 之后失败时，必须回滚配置。"""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)
        self.addCleanup(self._td.cleanup)

        self.cfg_dir = self.base / "Application Support" / "Claude-3p"
        self.cfg_dir.mkdir(parents=True)
        self.cfg = self.cfg_dir / "config.json"
        self.cfg.write_text(json.dumps({"locale": "en-US"}), encoding="utf-8")
        self.app = make_app(self.base)
        self.inst = discover.ClaudeInstall(
            self.app, "18.0.0", "en-US", config_paths=[self.cfg]
        )

    def _locale(self) -> str:
        return json.loads(self.cfg.read_text(encoding="utf-8"))["locale"]

    def _patches(self, **extra):
        base = {
            "is_running": mock.Mock(return_value=False),
            "write_locale": mock.Mock(),
            "launch": mock.Mock(),
        }
        base.update(extra)
        return base

    def test_incomplete_backup_rolls_back_locale(self):
        """备份不完整中止时，locale 不能停在 zh-CN。"""
        writes: list[str] = []
        self.inst.write_locale = lambda loc: (
            writes.append(loc),
            self.cfg.write_text(json.dumps({"locale": loc}), encoding="utf-8"),
        )
        self.inst.is_running = mock.Mock(return_value=False)
        self.inst.launch = mock.Mock()

        with mock.patch.object(discover, "detect", return_value=self.inst), \
                mock.patch.object(discover, "is_patched", return_value=False), \
                mock.patch.object(installer, "_ditto"), \
                mock.patch.object(installer, "patch_tree"), \
                mock.patch.object(installer, "_verify_tree"), \
                mock.patch.object(backup, "is_officially_signed", return_value=True), \
                mock.patch.object(backup, "create_backup", return_value=self.base / "b.app"), \
                mock.patch.object(backup, "is_complete_backup", return_value=False):
            with self.assertRaises(SystemExit):
                installer.install(launch=False, verbose=False)

        self.assertEqual(self._locale(), "en-US", "备份不完整时必须回滚 locale")

    def test_create_backup_failure_rolls_back_locale(self):
        """create_backup 抛错（目标已存在等）同样要回滚。"""
        def write(loc):
            self.cfg.write_text(json.dumps({"locale": loc}), encoding="utf-8")

        self.inst.write_locale = write
        self.inst.is_running = mock.Mock(return_value=False)
        self.inst.launch = mock.Mock()

        with mock.patch.object(discover, "detect", return_value=self.inst), \
                mock.patch.object(discover, "is_patched", return_value=False), \
                mock.patch.object(installer, "_ditto"), \
                mock.patch.object(installer, "patch_tree"), \
                mock.patch.object(installer, "_verify_tree"), \
                mock.patch.object(backup, "is_officially_signed", return_value=True), \
                mock.patch.object(
                    backup, "create_backup",
                    side_effect=SystemExit("备份目标已存在"),
                ):
            with self.assertRaises(SystemExit):
                installer.install(launch=False, verbose=False)

        self.assertEqual(self._locale(), "en-US", "create_backup 失败必须回滚 locale")

    def test_swap_failure_rolls_back_locale(self):
        """交换失败时回滚，且不能一律写 en-US。"""
        self.cfg.write_text(json.dumps({"locale": "ja-JP"}), encoding="utf-8")

        def write(loc):
            self.cfg.write_text(json.dumps({"locale": loc}), encoding="utf-8")

        self.inst.write_locale = write
        self.inst.is_running = mock.Mock(return_value=False)
        self.inst.launch = mock.Mock()
        b = self.base / "Claude.backup-before-zh-x.app"
        b.mkdir()

        with mock.patch.object(discover, "detect", return_value=self.inst), \
                mock.patch.object(discover, "is_patched", return_value=False), \
                mock.patch.object(installer, "_ditto"), \
                mock.patch.object(installer, "patch_tree"), \
                mock.patch.object(installer, "_verify_tree"), \
                mock.patch.object(backup, "is_officially_signed", return_value=True), \
                mock.patch.object(backup, "create_backup", return_value=b), \
                mock.patch.object(backup, "is_complete_backup", return_value=True), \
                mock.patch.object(
                    backup, "swap_in", side_effect=OSError("swap failed")
                ):
            with self.assertRaises(SystemExit):
                installer.install(launch=False, verbose=False)

        self.assertEqual(self._locale(), "ja-JP", "必须回到用户原值，不是 en-US")
        self.assertTrue(b.exists(), "备份不能被消耗")


if __name__ == "__main__":
    unittest.main()
