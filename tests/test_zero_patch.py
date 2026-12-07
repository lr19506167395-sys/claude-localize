"""零改包模式：只写配置，让 Claude 用它自带的官方 zh-Hans 词库。

官方启动时读 ``userData/config.json``（macOS 上是 Claude-3p），locale 命中
``resources/i18n/zh-Hans.json`` 就直接加载官方简体中文 —— 不改任何 app 文件。

覆盖面只有 Electron 原生层（菜单、设置窗口、权限对话框）；主界面（聊天 UI）
和 artifact 外壳被官方硬编码语言表挡着，不改包拿不到。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from claude_localize import discover


class ZeroPatchTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)
        self.addCleanup(self._td.cleanup)

        # 官方实际读的是 Claude-3p（Ri() 会给 userData 加 "-3p" 后缀）
        self.cfg_dir = self.base / "Application Support" / "Claude-3p"
        self.cfg_dir.mkdir(parents=True)
        self.cfg = self.cfg_dir / "config.json"
        self.cfg.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
        self.inst = discover.ClaudeInstall(
            self.base / "Claude.app", "18.0.0", "en-US", config_paths=[self.cfg]
        )

    def _locale(self):
        return json.loads(self.cfg.read_text(encoding="utf-8")).get("locale")

    def test_official_locale_value_is_exact(self):
        """必须是 zh-Hans 这个大小写。

        官方按磁盘上真实存在的文件名精确匹配（EKe()），
        zh-CN / zh-hans 都不在文件名列表里，会被拒绝并回落英文。
        """
        self.assertEqual(discover.OFFICIAL_ZH_LOCALE, "zh-Hans")

    def test_enable_writes_official_locale(self):
        self.inst.enable_zero_patch()
        self.assertEqual(self._locale(), "zh-Hans")
        self.assertTrue(self.inst.zero_patch_active())

    def test_disable_writes_en_us_not_zh_cn(self):
        """退出时写 en-US，不能写 zh-CN。

        没有补丁时官方不认识 zh-CN，留着它只会让官方每次启动都拒绝并回落，
        配置与实际界面不符。
        """
        self.inst.enable_zero_patch()
        self.inst.disable_zero_patch()
        self.assertEqual(self._locale(), "en-US")
        self.assertFalse(self.inst.zero_patch_active())

    def test_toggle_preserves_other_settings(self):
        self.inst.enable_zero_patch()
        self.inst.disable_zero_patch()
        self.assertEqual(
            json.loads(self.cfg.read_text(encoding="utf-8")).get("theme"), "dark"
        )

    def test_inactive_by_default(self):
        self.assertFalse(self.inst.zero_patch_active())

    def test_patched_locale_is_not_zero_patch(self):
        """补丁模式写的 zh-CN 不算零改包。"""
        self.inst.write_locale(discover.PATCHED_ZH_LOCALE)
        self.assertEqual(self._locale(), "zh-CN")
        self.assertFalse(self.inst.zero_patch_active())

    def test_enable_does_not_touch_app_files(self):
        """零改包的核心承诺：不动任何 app 文件。"""
        app = self.base / "Claude.app"
        (app / "Contents" / "Resources").mkdir(parents=True)
        marker = app / "Contents" / "Resources" / "app.asar"
        marker.write_bytes(b"original")

        self.inst.enable_zero_patch()

        self.assertEqual(marker.read_bytes(), b"original")
        # 只有 config.json 被改
        self.assertEqual(self._locale(), "zh-Hans")


class ZeroPatchMenuTests(unittest.TestCase):
    """菜单文案必须说清覆盖面，不能让人以为主界面也会中文。"""

    def test_mode_label_states_native_only(self):
        # 不能 import menubar（需要 rumps，测试环境没装），直接读源码里的常量
        source = (
            Path(__file__).resolve().parent.parent
            / "claude_localize" / "menubar.py"
        ).read_text(encoding="utf-8")
        self.assertIn('MODE_ZERO = "零改包：仅原生菜单中文（不动任何 app 文件）"', source)
