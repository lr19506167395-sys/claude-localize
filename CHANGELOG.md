# 更新日志

## 1.0.7

修复每次重装都会无声损伤功能的问题，并同步上游词表到 1.4.29。

### 修复

- **asar 重打包丢失可执行标记**：解包用 `write_bytes()` 不保留权限，重打包只写
  `size` 不恢复 `executable`。官方包里的 `office365-mcp-stdio.mjs` 和
  `pdfExtractorProcess.mjs` 两个可执行条目在每次重装后都归零（2 → 0），
  可能静默破坏 Office365 MCP 与 PDF 提取 —— 完整性校验和签名都发现不了。
  现在解包记录原标记、重打包按原标记恢复；**只信任 asar 头字段**，不拿磁盘
  权限反推（官方有 5 个 unpacked 条目磁盘是 0755 但头里 `executable=false`，
  用权限推断会把它们误标）。
- **丢失用户配置**：损坏的 `config.json` 被用空字典重写，用户原有的全部设置
  （主题、快捷键、窗口状态）被抹掉且不可恢复。现在解析失败或顶层非对象时
  整个跳过，宁可这一份配置不写。
- **locale 回滚混淆三态**：用 `None` 同时表示「键不存在」和「读不到」，
  前者导致安装失败后永远留着 `locale: zh-CN`（app 是英文、配置却要求中文），
  后者导致不回滚。改用 `MISSING` / `ABSENT` / `None` 三态区分。
- **回滚覆盖用户中途的手改**：现在只在该配置仍是我们写的值时才撤销；
  原本不存在的配置文件若是我们创建的，回滚时删除。
- **未知 Electron 摘要槽被盲目改写**：原来对 `used=1` 的槽无条件把版本字节
  写成 1，Electron 升级布局后会出现「自检全绿、启动即崩」。现在只支持
  `used=1, version=1`，`probe_layout` / `sync_digest_slot` / `verify_digest_slot`
  三处一致 fail-closed，且先完整扫描再写，不会部分改写 Framework。
- **签名失败只统计不中止**、**entitlements 解析失败当空权限**：
  现在立即中止；只读校验路径退回 `None` 而不是硬退出。
- **`Claude.app` 缺失时无法还原**：还原第一步 `discover.detect()` 就
  `SystemExit`，明明有官方备份却没工具可用。
- **`status` 桌面层漏算官方 `zh-Hans`**：把实际约 97% 报成 47%。现在复用
  安装器的读取函数，并区分「可达成覆盖率」与「实际安装中文数」。
- **合并报告不可见**：`rejected`（校验拒绝）与「词表有但英文表没有的 key」
  此前完全不出现在报告里。

### 新增

- **`claude-localize preview-upstream`**：只读预览上游差异（新增/删除/改动条数、
  内容哈希），不写任何文件。拉取前先看清「到底变了什么」——曾出现过上游只改
  版本号、内容逐字节相同的情况，照着版本号重装毫无意义。

### 词表

随包词表同步到上游 **1.4.29**（此前 1.4.21）：主界面可达成覆盖率
**69.31% → 87.70%**（34523 → 43682 / 49811）。

### 验证

- 177 个单元测试通过
- 真实临时副本「安装 → 还原 → 再安装」通过，asar `executable` / `unpacked`
  与官方原版**精确一致**（2/9 → 2/9，此前每次重装归零）
- 已验证版本：**18.35363.2**

### 已知限制

- **斜杠命令双语菜单在 18.x 上失效**：上游锚点结构已变（`children:FN(...)`
  改为两段式 span，`anthropicDefined` 字段已移除），`revert_text` 也依赖旧形状。
  修复需要重写应用与撤除两侧逻辑，本轮未做。
- **零改包汉化不可行**：已验证 CDP 运行时注入（官方检测 `--remote-debugging-port`
  后 `process.exit(1)`）与 locale 配置（前端启动后主动覆盖）两条路都被封死。

## 1.0.6

修复「拉取上游」把词表写进 app 包内部，以及打包产物签名一直是破的。

### 修复

- **打包产物签名一直是破的**：`setup.py` 的 postbuild 在 py2app 完成后
  往包内拷 rumps/objc 等模块、还改了 `__boot__.py`，但 py2app 的签名是
  在那之前做的，之后没有任何重新签名。于是每个构建出来的 app 都处于
  「签名已破」状态：`codesign --verify --deep --strict` 报
  "a sealed resource is missing or invalid" 和
  "file added: .../site-packages/rumps/rumps.py"。现在 postbuild 末尾
  补一次 ad-hoc 重签名（带 `disable-library-validation`），签完立刻
  verify，失败就中止构建，不让坏包进 `/Applications`。
- **拉取词表写坏了自己的签名**：`upstream.pull()` 原来写到
  `PROJECT_ROOT/packs/`，打包运行时那就是
  `/Applications/Claude汉化.app/Contents/Resources/packs/` ——
  在代码签名封条范围内。拉完 `codesign --verify` 立刻报
  "a sealed resource is missing or invalid"，而且下次 `./build.sh`
  会用源码仓库里的旧词表把它盖掉，拉取成果直接丢失。
  现在写入固定走 `~/.claude-localize/packs/`，读取按
  「用户目录 → 随包副本」的顺序回退（`paths.pack_dir()`），
  与 `translated.json` 早就在用的模式一致。
- **首次拉取会缺文件**：从随包副本切到用户目录时，只写入被拉取的
  那几个 json，`Localizable.strings` / `slash-*` 等会缺失。
  现在首次拉取会把其余文件一并复制过去。

### 说明

上游 1.4.22 相对 1.4.21 **只有版本号变化，译文内容逐字节相同**
（已用 sha256 逐个文件核对）。因此「安装更新补丁」不会出现——
这是正确行为，没有内容需要重装。

### 验证

- 153 个单元测试通过
- 实测拉取后：用户目录 1.4.22、源码目录仍 1.4.21、app 包内未被写入
- 重新打包后 `codesign --verify --deep --strict` 通过（rc=0）

## 1.0.5

修复菜单栏「安装补丁」必定失败的问题。

### 修复

- **子进程输出按 ASCII 解码直接崩溃**：`discover.main_pids()` 用
  `subprocess.run(..., text=True)` 读 `ps` 输出，而 `text=True` 按
  `locale.getpreferredencoding()` 解码。py2app 打包后从 Finder 启动的
  进程里这个值是 ASCII，`ps` 的 `comm` 列只要含一个非 ASCII 路径
  -- 也就是 `/Applications/Claude汉化.app/Contents/MacOS/Claude汉化`
  自己 -- 就抛
  `'ascii' codec can't decode byte 0xe6 ... in position 45763`。
  因为它在 `is_running()` 里，失败发生在安装的第一步，用户只看到一句
  没头没尾的错误。现在新增 `procutil` 统一处理：拿 bytes，自己按
  UTF-8 解，坏字节 `replace` 兜底。
- **同一隐患的其他位置**：`signer._run()`（codesign）、
  `backup`/`installer` 的 `ditto`、`cleanup`/`backup` 的 `sudo rm`、
  `integrity` 的 `PlistBuddy` 全部改成走 `procutil`。这些命令的
  stderr 同样会带中文路径。
- **错误日志只有一行 `str(exc)`**：编码类异常的关键上下文（哪个文件、
  哪一行、哪个调用）全部丢失，无从定位。现在记录完整 traceback。
- **`_background` 的 stdout 重定向器缺流协议**：只有 `write`/`flush`，
  没有 `encoding`/`errors`/`isatty`/`writable` 等属性，任何读
  `sys.stdout.encoding` 的代码都会退化到 ASCII。

### 验证

- 150 个单元测试通过（新增中文路径、坏字节两条回归）
- 复现验证：同一份 `ps` 输出，旧写法抛
  `'ascii' codec can't decode byte 0xe6 in position 45367`，新写法正常

## 1.0.4

- **装好的包永远显示「词表版本: 未记录」**：版本号原先存在
  `packs/zh-CN/.upstream-version`，而点开头的文件会被 pipx 与 py2app
  默认跳过，根本没被打进包。改为与上游同名同结构的 `release.json`
  （普通文件，两套打包都会收），旧的 dotfile 仍兼容读取。
  `checks.status()` 也改为调用 `upstream.local_version()`，
  不再自己另写一份读文件逻辑。

### 验证

148 个单元测试全部通过（新增版本记录读写与打包回归用例）。

## 1.0.3

修复原版备份的代码签名封条被自家标记破坏的问题。

### 修复

- **原版标记不再写进 `.app` 包内**：`.app` 顶层同样在代码签名封条范围内，
  原先写在包内的 `.claude-localize-pristine` 会让备份变成
  "unsealed contents present in the bundle root"，`codesign --verify --deep --strict`
  直接失败，于是备份再也无法被证明是干净的官方包，整体换回被自己拦下。
  标记改为写在同级的旁挂文件 `<app>.claude-localize-pristine`。
- **整体换回增加封条门禁**：`restore_backup()` 现在要求「完整 + 原版 + 封条有效 +
  官方签名」四项同时成立，任何一项不成立就拒绝，并提示改走撤补丁路径。
  换回一个封条已破的包比不换回更糟。
- **兼容旧标记**：包内旧标记仍会被读取和清理，迁移不需要手工操作；
  换回时会把两种标记都从副本里删掉，不会带进 `Claude.app`。
- **菜单栏启动变慢**（回归自 1.0.2）：`slashmenu.has_marker_in_asar()` 原先对每个
  `.js` 条目都重新解析 1.28MB 的 asar header，4000 多个条目是 O(n²)，
  实测 12–16 秒；状态栏刷新同步调用它，菜单栏图标因此几十秒不出现。
  改为只解析一次 header、按 offset 逐条 seek，实测 12.57s → 0.085s；
  `is_pristine()` 增加 mtime 指纹缓存，首次状态检查移入后台线程。
- **`pull-upstream` 拉不动 hardcoded 词表**：上游的
  `frontend-hardcoded-zh-CN.json` 是 `[[原文, 译文], …]` 数组，
  而校验只接受对象，直接报「不是 JSON 对象」，永远写不进去。
- **`claude-localize validate` 崩溃**：缺 `discover` 导入，抛
  `UnboundLocalError`。
- **`signer.resign()` 遗留空临时目录**：改用 `TemporaryDirectory`。

### 验证

- 140 个单元测试全部通过
- `tools/isolated_verify.py` 通过
- `tools/verify_restore_cycle.py` 在临时副本上验证「安装 → 还原 → 再安装」通过
- 词表更新至 41,771 条（主界面）/ 1,112 条（桌面层），
  校验误报从 27 条降到 16 条（其中 13 条为上游数据本身错误）

## 1.0.2

按外部全流程审查修复还原与清理的数据安全问题。

### 修复

- **还原不再消耗唯一备份**：原版还原改为「复制到临时目录 → 完整性/签名验证 → 交换」，
  换回后只写 locale，不再撤补丁或重签；原备份始终保留。无可用备份时拒绝擅自修改当前包
- **安装前还原走同一安全路径**：曾经是第二条消耗备份的入口
- **完整性校验不再 fail-open**：声明了 `ElectronAsarIntegrity` 时，缺 Framework、
  无 sentinel、无已启用摘要槽都判失败
- **不完整备份不再自动删除**：`clean` 只报告并保留；`prune` 在没有其他完整候选时也保留一份
- **菜单连续点击**：在首次点击时同步占位，避免延迟调度期间重复排队
- **`install --dry-run`**：轻量副本补齐 Framework 与签名资源，增强/关闭两种模式都能完整预检
- **JS 译文转义**：按原字符串引号形态编码，反斜杠、换行、引号不再破坏 bundle
- **状态查询更稳**：损坏的备份或 asar 不会让菜单刷新崩溃

### 验证

- 133 个单元测试（新增还原故障注入、无槽位、备份保留、菜单并发、转义用例）
- `tools/isolated_verify.py` 通过
- `tools/verify_restore_cycle.py` 在临时副本上验证「安装 → 还原 → 再安装」，
  全过程真实 app 与备份未被触碰

## 1.0.1

修复 Claude 自动更新后备份选择出错的问题，并支持 4.4212.0。

### 修复

- **还原/重装被旧版本备份卡死**：`best_backup()` 原先只判「是不是官方原版」不看版本，
  Claude 从 4.29.0 升到 4.4212.0 之后，仍会选中 4.29 那份带原版标记的备份，
  于是「恢复原样」被降级保护拦下报错、重装补丁也提示「请手动重装 Claude」，
  而旁边那份同版本的干净备份根本没被用上。现在只在**同版本**里选备份，
  同版本内才优先原版。
- **旧版本备份永不清理**：原版备份原先无条件豁免，导致旧版本那份几百 MB
  的备份长期留在 `/Applications`。现在版本对不上一律清掉，
  只保留当前版本的原版备份。
- **`status` 标签贴错对象**：显示的是最新备份的路径，却用另一份备份的性质打标签，
  把真正的故障掩盖了。现在两处都取自同一份。
- **`is_pristine()` 漏判**：除标记文件外，也认「仍带官方 TeamIdentifier 签名」，
  标记文件写失败时不会再误判。
- **`build.sh` 部署必定失败**：`printf %q` 产出的 `$'...'` 转义 AppleScript 不认，
  带中文的路径触发 -2741 语法错误。改用 `osascript` argv 传参。
- **API Key 同机可读**：`gui-config.json` 默认 0644，现在写入即设为 0600。

### 变更

- 已验证版本增加到 **4.29.0 / 4.4212.0**
- 备份选择加了进程内缓存，`codesign` 不再对同一路径反复执行

## 1.0.0

首个公开版本，面向 **Claude Desktop for macOS 4.29.0**。

### 功能

- **主界面汉化**：`ion-dist.asar` → `i18n/zh-CN.json`，39,482 条中 91.3% 已翻译
- **桌面壳层汉化（可选）**：`app.asar` → `resources/i18n/zh-CN.json`，并注册外壳语言白名单
  （官方随包的 `zh-Hans.json` 不在白名单里，4.29 上永远不会被加载）
- **原生字符串**：`zh-Hans.lproj` / `zh_CN.lproj` / `zh-CN.lproj` 的 `Localizable.strings`
- **斜杠命令双语菜单**：`/help 帮助与支持` 等 49 条，只改显示层
- **动态词表**：`i18n/dynamic/zh-CN.json`
- **四源合并**：手动锁定 → 官方 zh-Hans → 内置词表（含 javaht 上游）→ 自有翻译 → 英文兜底
- **备份分级**：官方原版备份带标记，「恢复原样」优先用它，零残留还原
- **残留清理**：javaht 散装语言文件、中断的解包目录、半截备份

### 安全措施

- 安装全程在临时副本上完成，验证通过才原子替换
- 三重完整性校验全同步：asar 条目 integrity / `Info.plist` header 哈希 / Framework 字典摘要槽
- ad-hoc 重签名保留 entitlements，写入 `identifier` 级 designated requirement 保证自动更新可用
- 还原后自动校验完整性，不通过会明确报错而不是静默失败

### 已知限制

- 仅支持 macOS
- 仅简体中文（`zh-CN` 槽位）
- Claude 自动更新会覆盖补丁，需要重新安装一次
- javaht 时代留在 `ion-dist.asar` 里的硬编码字符串替换无法逐字还原，重装官方 Claude 可彻底清除

### 致谢

本项目的思路、词表与部分实现来自
[javaht/claude-desktop-zh-cn](https://github.com/javaht/claude-desktop-zh-cn)（MIT）：

- 词表 / 硬编码替换表 / `Localizable.strings` 直接复用
- 斜杠命令双语菜单**移植**自其 `patch_slash_command_menu`
- 三重完整性同步、ad-hoc 重签、整包备份的实现**思路参考**自其脚本

详见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
