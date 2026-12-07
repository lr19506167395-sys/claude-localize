"""检测 Claude 安装、版本、语言与资源路径。"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import asar, paths


class _Missing:
    """哨兵：配置存在且可读，但原本没有 locale 键。"""

    def __repr__(self) -> str:
        return "<MISSING>"


class _Absent:
    """哨兵：配置文件原本不存在（回滚时若是我们创建的，要删掉）。"""

    def __repr__(self) -> str:
        return "<ABSENT>"


MISSING = _Missing()
ABSENT = _Absent()

# 官方原版自带的简体中文词库 locale 值。必须是这个大小写：
# 官方按磁盘上真实存在的文件名精确匹配（resources/i18n/zh-Hans.json），
# zh-CN / zh-hans 都不在文件名列表里，会被拒绝并回落到英文。
OFFICIAL_ZH_LOCALE = "zh-Hans"
# 我们的补丁写进 asar 的是 zh-CN.json，所以补丁模式下用这个值。
PATCHED_ZH_LOCALE = "zh-CN"


@dataclass
class ClaudeInstall:
    app: Path
    version: str
    locale: str
    config_paths: list[Path] | None = None

    @property
    def resources(self) -> Path:
        return paths.resources_of(self.app)

    def frontend(self, locale: str | None = None) -> Path:
        return paths.frontend_json(self.app, locale or self.locale)

    def frontend_en(self) -> Path:
        return paths.frontend_json(self.app, "en-US")

    def frontend_dynamic(self, locale: str) -> Path:
        return paths.frontend_dynamic_json(self.app, locale)

    def desktop(self, locale: str | None = None) -> Path:
        return paths.desktop_json(self.app, locale or self.locale)

    def desktop_en(self) -> Path:
        return paths.desktop_json(self.app, "en-US")

    def assets(self) -> Path:
        return paths.assets_dir(self.app)

    def asar(self) -> Path:
        return paths.asar_path(self.app)

    def main_pids(self) -> list[int]:
        """Claude 主进程 PID（不含 Helper / 渲染 / GPU 等子进程）。

        不能用 ``pgrep -x Claude``：macOS 上 ``comm`` 回的是可执行文件完整路径
        （``/Applications/Claude.app/Contents/MacOS/Claude``），精确匹配进程名
        永远失败；``pgrep -f`` 对这条命令行同样匹配不到。后果很严重——
        ``is_running()`` 恒为 False，安装会跳过「退出 Claude」，
        磁盘上的 asar 被换掉但运行中的进程继续用内存里的旧版本。

        **不要用 ``text=True``**：它按 ``locale.getpreferredencoding()`` 解码，
        而 py2app 打包后从 Finder 启动的进程里这个值是 ASCII，``ps`` 输出
        只要含一个非 ASCII 路径（比如 ``/Applications/Claude汉化.app/...``）
        就抛 ``UnicodeDecodeError``，安装直接失败（实测 offset 45763）。
        这里自己按 UTF-8 解码，坏字节用 replace 兜底：进程名解错只会让
        某一行匹配不上，不该让整个安装崩掉。
        """
        try:
            r = subprocess.run(
                ["ps", "-ax", "-o", "pid=,comm="], capture_output=True, timeout=10
            )
        except (OSError, subprocess.SubprocessError):
            return []
        out = r.stdout.decode("utf-8", "replace")
        pids = []
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            pid, comm = parts
            path = Path(comm)
            # 主进程的可执行文件必须叫 Claude（不是 "Claude Helper"），
            # 且属于我们要操作的那个 .app，避免误伤别的 Claude 副本。
            if path.name != "Claude" or path.parent.name != "MacOS":
                continue
            if path.parent.parent.parent.name != self.app.name:
                continue
            pids.append(int(pid))
        return pids

    def is_running(self) -> bool:
        return bool(self.main_pids())

    def quit(self, wait: bool = True, timeout: float = 30.0) -> bool:
        """退出 Claude，并等待进程真正消失。

        只发退出信号不等待是危险的：旧进程可能在安装完成后才真正退出，
        退出时把内存里的旧配置刷盘，覆盖掉刚写入的 locale。
        """
        import time

        if not self.is_running():
            return True

        subprocess.run(
            ["osascript", "-e", 'tell application "Claude" to quit'],
            capture_output=True, timeout=15,
        )
        if not wait:
            return True

        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_running():
                # 多等一拍，确保它把配置写完再返回
                time.sleep(1.0)
                return True
            time.sleep(0.3)

        # 宽限期过了还在跑，强制结束（只杀主进程，别碰 Helper）
        for pid in self.main_pids():
            subprocess.run(["kill", "-TERM", str(pid)], capture_output=True)
        deadline = time.time() + 10
        while time.time() < deadline:
            if not self.is_running():
                time.sleep(1.0)
                return True
            time.sleep(0.3)
        return False

    def launch(self) -> None:
        subprocess.run(["open", "-a", str(self.app)], capture_output=True)

    def locale_config_paths(self) -> list[Path]:
        """所有现存的 Claude 配置；测试可注入临时目录，不碰真实用户配置。"""
        if self.config_paths is not None:
            return self.config_paths
        app_support = Path.home() / "Library" / "Application Support"
        targets = [
            app_support / "Claude" / "config.json",
            app_support / "Claude-3p" / "config.json",
        ]
        # 顺带覆盖任何现存的 Claude-<suffix> 目录
        for p in app_support.glob("Claude-*/config.json"):
            if p not in targets:
                targets.append(p)
        return targets

    def read_locale_from_config(self) -> str:
        """读取 Claude 实际使用的 locale（优先 Claude-3p，其次 Claude）。"""
        paths = self.locale_config_paths()
        p = next((p for p in paths if "Claude-3p" in p.parts and p.exists()), None)
        if p is None:
            p = next((p for p in paths if p.exists()), None)
        if p is None:
            return self.locale
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
            if cfg.get("locale"):
                return str(cfg["locale"])
        except Exception:
            pass
        return self.locale

    def read_locale_snapshot(self) -> dict[Path, object]:
        """交换前保存每个配置的 locale 原值。

        三种状态必须区分开，不能都用 ``None``：
          * ``str``    — 原本就是这个值
          * ``MISSING`` — 配置可读，但原本**没有** locale 键（回滚要删掉这个键）
          * ``None``   — 配置读不出来（回滚必须原样保留，不能覆盖）

        早期用 ``None`` 表示后两种，导致「原本没有 locale」的配置在安装失败后
        永远留着 ``locale: zh-CN``，app 是英文而配置要求中文。
        """
        snapshot: dict[Path, object] = {}
        for path in self.locale_config_paths():
            if not path.parent.exists():
                continue
            if not path.exists():
                snapshot[path] = ABSENT
                continue
            try:
                cfg = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                snapshot[path] = None      # 读不出来：回滚时不碰
                continue
            if not isinstance(cfg, dict):
                snapshot[path] = None
                continue
            snapshot[path] = (
                str(cfg["locale"]) if cfg.get("locale") is not None else MISSING
            )
        return snapshot

    def restore_locale_snapshot(
        self, snapshot: dict[Path, object], *, written: str | None = None
    ) -> None:
        """只回滚本次成功改过的配置；读不出来的原文件一律不碰。

        ``written`` 是我们这次写进去的值。回滚只在该配置仍是这个值时才动手：
        如果期间用户（或 Claude 自己）把它改成了别的，回滚就是覆盖别人的修改，
        比留下不一致更糟。
        """
        for path, old_value in snapshot.items():
            if old_value is None:
                continue      # 原值未知：宁可不一致，也不能写坏用户的配置
            try:
                if old_value is ABSENT:
                    # 文件原本不存在。write_locale 可能在目录已存在时创建了它，
                    # 里面只有我们写的 locale —— 那就删回去，不凭空留配置。
                    if not path.exists():
                        continue
                    try:
                        cfg = json.loads(path.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    if isinstance(cfg, dict) and set(cfg) == {"locale"} \
                            and cfg.get("locale") == written:
                        path.unlink()
                    continue
                if not path.exists():
                    continue
                try:
                    cfg = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(cfg, dict):
                    continue
                current = cfg.get("locale")
                if old_value is MISSING:
                    if "locale" not in cfg:
                        continue
                elif current == old_value:
                    continue
                if written is not None and current != written:
                    print(
                        f"提示：{path} 的 locale 已被改成 {current!r}，"
                        f"不覆盖（安装前为 {old_value!r}）"
                    )
                    continue
                if old_value is MISSING:
                    cfg.pop("locale", None)
                else:
                    cfg["locale"] = old_value
                path.write_text(
                    json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                path.chmod(0o600)
            except (OSError, ValueError) as exc:
                print(f"警告：未能恢复原 locale {old_value}：{path}（{exc}）")

    def write_locale(self, locale: str) -> None:
        """把 locale 写进所有 Claude 用户配置目录。

        Claude 有多套配置目录（Claude / Claude-3p 等），
        实际读哪个取决于启动参数 --user-data-dir。
        只写其中一个会导致首次启动语言不对，必须全部覆盖。
        """
        targets = self.locale_config_paths()

        for cfg_path in targets:
            # 目录不存在就跳过，不主动创建（避免凭空造出配置目录）
            if not cfg_path.parent.exists():
                continue
            cfg: dict = {}
            if cfg_path.exists():
                try:
                    loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                except Exception as exc:
                    # 解析失败时**绝不能**用空字典重写：那会把用户原有的全部
                    # 设置（主题、快捷键、窗口状态…）抹掉，而且不可恢复。
                    # 宁可这一份配置不写，Claude 保持英文，也不能毁数据。
                    print(
                        f"警告：{cfg_path} 无法解析，已跳过写入 locale（{exc}）。\n"
                        f"  请手动检查该文件；工具不会覆盖无法读取的配置。"
                    )
                    continue
                if not isinstance(loaded, dict):
                    print(f"警告：{cfg_path} 顶层不是 JSON 对象，已跳过写入 locale。")
                    continue
                cfg = loaded
            if cfg.get("locale") == locale:
                continue
            cfg["locale"] = locale
            cfg_path.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            try:
                cfg_path.chmod(0o600)
            except OSError:
                pass

    def zero_patch_active(self) -> bool:
        """当前是否处于「零改包」模式（只靠官方自带 zh-Hans 词库）。

        判据是配置里的 locale 正好等于 ``zh-Hans`` —— 官方按磁盘上真实
        存在的文件名精确匹配，只有这个值会让官方加载它自带的简体中文。
        """
        return self.read_locale_from_config() == OFFICIAL_ZH_LOCALE

    def enable_zero_patch(self) -> None:
        """切到零改包模式：只写配置，不碰任何 app 文件。

        官方启动时读 ``userData/config.json``（macOS 上是 Claude-3p），
        locale 命中 ``resources/i18n/zh-Hans.json`` 就直接加载官方中文。
        """
        self.write_locale(OFFICIAL_ZH_LOCALE)

    def disable_zero_patch(self) -> None:
        """退出零改包模式。

        写成 ``en-US`` 而不是 ``zh-CN``：没有补丁时官方不认识 ``zh-CN``，
        留着它只会让官方每次启动都拒绝并回落英文，配置与实际不符。
        """
        self.write_locale("en-US")


def active_config_path() -> Path | None:
    """Claude 实际在用的配置文件。

    4.x 用 ``--user-data-dir=.../Claude-3p`` 启动，所以优先读 Claude-3p；
    只读 Claude/config.json 会读到很久以前残留的 locale。
    """
    base = Path.home() / "Library" / "Application Support"
    for name in ("Claude-3p", "Claude"):
        p = base / name / "config.json"
        if p.exists():
            return p
    return None


def detect(app: Path | None = None, *, allow_missing: bool = False) -> ClaudeInstall:
    """定位 Claude 安装。

    ``allow_missing=True`` 用于还原路径：app 可能在替换中途被杀或被手工移走，
    此时仍要能定位到 ``/Applications`` 下那份官方备份。版本与 locale 读不到
    就退回占位值，由调用方（restorer）自己判断能不能用备份恢复。
    """
    app = app or paths.APP_PATH
    if not app.exists():
        if not allow_missing:
            raise SystemExit(f"找不到 Claude.app：{app}")
        return ClaudeInstall(app=app, version="0", locale="en-US")

    plist = app / "Contents" / "Info.plist"
    version = "0"
    if plist.is_file():
        try:
            version = subprocess.check_output(
                ["/usr/libexec/PlistBuddy", "-c",
                 "Print :CFBundleShortVersionString", str(plist)]
            ).decode("utf-8", "replace").strip()
        except (OSError, subprocess.SubprocessError):
            # 替换中途被杀会留下缺 Info.plist 的半截 app；PlistBuddy 失败
            # 会抛 CalledProcessError，不能让还原路径直接崩在 traceback 上。
            if not allow_missing:
                raise SystemExit(f"读取版本失败（{plist} 不完整）")
            version = "0"

    cfg_path = active_config_path()
    locale = "en-US"
    if cfg_path is not None and cfg_path.exists():
        try:
            locale = json.loads(cfg_path.read_text(encoding="utf-8")).get("locale", "en-US")
        except Exception:
            pass

    return ClaudeInstall(app=app, version=version, locale=locale)


def is_patched(inst: ClaudeInstall) -> bool:
    """判断当前 app 上是否**还有**我们的汉化内容。

    判据只看内容，不看签名：还原之后我们会重新签名，签名一定是 ad-hoc，
    拿它当判据会导致「已经还原成英文了，界面却显示已汉化」。
    """
    res = paths.resources_of(inst.app)

    # 1. 桌面壳层：app.asar 里的语言文件 / 白名单
    try:
        from . import shell

        if shell.has_artifacts(inst.asar(), "zh-CN"):
            return True
    except Exception:
        pass

    # 2. 主界面语言包（4.29 在 ion-dist.asar 里，3.x 是散装目录）
    try:
        frontend_asar = res / "ion-dist.asar"
        if frontend_asar.is_file():
            if asar.has_entry(frontend_asar, "i18n/zh-CN.json"):
                return True
        elif inst.frontend("zh-CN").exists():
            return True
    except Exception:
        pass

    # 3. 原生字符串
    try:
        from . import native_strings

        if native_strings.installed(inst.app):
            return True
    except Exception:
        pass

    return False
