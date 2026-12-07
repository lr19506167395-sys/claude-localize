"""macOS ad-hoc 重签名。

改过 Resources 后原签名失效，必须重签，否则：
  - Claude 无法启动（签名校验失败）
  - 自动更新会卡住

⚠ 必须**保留原有 entitlements**。官方 Claude 带 20+ 项权限
（摄像头、麦克风、蓝牙、USB、AppleEvents、JIT 等），
重签时若丢掉，摄像头/麦克风/Cowork 等功能会直接失效。

⚠ 必须指定 identifier 级 designated requirement，
否则 Claude 自动更新会卡在「下载完成但版本不变」。
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import tempfile
from pathlib import Path

from . import procutil

# ad-hoc 签名没有真实 Team ID，必须显式关闭库校验，
# 否则 Electron 主进程加载自带 framework 时会失败
FORCE_ENTITLEMENTS = {
    "com.apple.security.cs.disable-library-validation": True,
}

# ad-hoc 签名下这些字段无意义，必须移除，否则签名无效
DROP_KEYS = {
    "com.apple.application-identifier",
    "com.apple.developer.team-identifier",
    "keychain-access-groups",
}


class _Result:
    """把 bytes 输出按 UTF-8 解码后的结果，接口与 CompletedProcess 一致。

    不能直接给 ``subprocess.run(..., text=True)``：它按 locale 解码，
    py2app 从 Finder 启动时 locale 是 ASCII，``codesign`` 只要在错误信息里
    提到一个中文路径（``/Applications/Claude汉化.app/...``）就会抛
    UnicodeDecodeError，把整个安装打断。
    """

    def __init__(self, proc: subprocess.CompletedProcess) -> None:
        self.returncode = proc.returncode
        self.stdout = procutil.decode(proc.stdout)
        self.stderr = procutil.decode(proc.stderr)


def _run(cmd: list[str]) -> _Result:
    return _Result(procutil.run(cmd))


def load_entitlements(path: Path, *, strict: bool = False) -> dict | None:
    """读取原有 entitlements。

    未签名目标或合法的空 entitlements 都没有输出，返回 ``None``。
    一旦 codesign 输出了权限 plist，解析失败就不能当成「没有权限」，
    否则重签会静默丢掉摄像头、麦克风等权限。

    ``strict=True``（重签路径）解析失败直接 ``SystemExit`` 中止安装。
    ``strict=False``（只读校验路径，如 ``has_library_validation_disabled``）
    返回 ``None``，让 status/verify 退化成「查不到」而不是硬退出。
    """
    result = _run(["codesign", "-d", "--entitlements", ":-", str(path)])
    blob = result.stdout.strip()
    if not blob:
        return None
    try:
        data = plistlib.loads(blob.encode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("entitlements 顶层不是字典")
        return data
    except Exception as exc:
        if strict:
            raise SystemExit(
                f"无法解析原有 entitlements，已中止重签名：{path}（{exc}）"
            ) from exc
        return None


def signable_files(app: Path) -> tuple[list[Path], list[Path]]:
    """返回 (可执行文件列表, bundle 列表)。"""
    contents = app / "Contents"
    files: list[Path] = []
    bundles: list[Path] = []

    for root, dirs, names in os.walk(contents):
        root_path = Path(root)
        for d in dirs:
            p = root_path / d
            if p.suffix in {".app", ".framework"}:
                bundles.append(p)
        for n in names:
            p = root_path / n
            if p.is_symlink() or not p.is_file():
                continue
            if p.suffix in {".dylib", ".node", ".so"} or os.access(p, os.X_OK):
                files.append(p)

    return files, bundles


def signed_info(app: Path) -> dict[str, str]:
    out = {}
    r = _run(["codesign", "-dv", "--verbose=2", str(app)])
    for line in r.stderr.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def team_identifier(app: Path) -> str:
    """真实 Team ID；ad-hoc 签名时 codesign 会输出 ``TeamIdentifier=not set``。

    这个字符串非空，直接当布尔值用会把「我们自己重签的 app」误判成官方版，
    导致安装时跳过「先恢复原版」这一步。
    """
    value = signed_info(app).get("TeamIdentifier", "").strip()
    return "" if value.lower() in ("", "not set", "notset", "none") else value


def bundle_identifier(app: Path) -> str | None:
    return signed_info(app).get("Identifier")


def _sign_one(
    path: Path,
    ent_dir: Path,
    *,
    designated: str | None = None,
) -> bool:
    ents = load_entitlements(path, strict=True) or {}
    if ents:
        for k in DROP_KEYS:
            ents.pop(k, None)
        ents.update(FORCE_ENTITLEMENTS)

    cmd = ["codesign", "--force", "--sign", "-", "--timestamp=none",
           "--options", "runtime", "--preserve-metadata=identifier,flags"]

    if ents:
        ent_file = ent_dir / f"{abs(hash(path.as_posix()))}.plist"
        ent_file.write_bytes(plistlib.dumps(ents, fmt=plistlib.FMT_XML))
        cmd += ["--entitlements", str(ent_file)]

    if designated:
        cmd += ["-r", f"=designated => {designated}"]

    cmd.append(str(path))
    return _run(cmd).returncode == 0


def resign(app: Path) -> dict[str, int]:
    """对整个 app 做 ad-hoc 重签名，保留 entitlements。"""
    with tempfile.TemporaryDirectory(prefix="claude-zh-ent.") as ent_dir:
        return _resign_into(app, Path(ent_dir))


def _resign_into(app: Path, ent_dir: Path) -> dict[str, int]:
    files, bundles = signable_files(app)
    stats = {"signed": 0, "failed": 0}

    # 先签最深的文件；任一目标失败就中止，不能只统计后继续换入坏包。
    for p in sorted(files, key=lambda x: len(x.parts), reverse=True):
        if _sign_one(p, ent_dir):
            stats["signed"] += 1
        else:
            stats["failed"] += 1
            raise SystemExit(f"重签名失败，已中止：{p}")

    # 再签内层 bundle，由深到浅
    for p in sorted(bundles, key=lambda x: len(x.parts), reverse=True):
        if _sign_one(p, ent_dir):
            stats["signed"] += 1
        else:
            stats["failed"] += 1
            raise SystemExit(f"重签名失败，已中止：{p}")

    # 最后签外层 app，写 identifier 级 requirement 保证自动更新可用
    bid = bundle_identifier(app)
    designated = f'identifier "{bid}"' if bid else None
    if not _sign_one(app, ent_dir, designated=designated):
        raise SystemExit("重签名 app 失败")
    stats["signed"] += 1

    return stats


def clear_quarantine(app: Path) -> None:
    _run(["xattr", "-cr", str(app)])


def verify(app: Path) -> tuple[bool, str]:
    r = _run(["codesign", "--verify", "--deep", "--strict", str(app)])
    return r.returncode == 0, r.stderr.strip()


def has_library_validation_disabled(app: Path) -> bool:
    ents = load_entitlements(app) or {}
    return bool(ents.get("com.apple.security.cs.disable-library-validation"))


def signature_info(app: Path) -> dict[str, str]:
    return signed_info(app)
