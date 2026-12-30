# wechat-4x-export

把 **微信 4.x（Windows & macOS）** 本地加密数据库解密，并导出成可读的 Markdown / CSV 聊天记录。

纯离线、只读、不联网。支持 Windows（4.0 / 4.1 / 4.2+）与 macOS（4.0.x / 4.1+ / 4.2+）。

> 这是个「一次性把数据拿出来」的工具，不是爬虫，也不会替你发消息。

---

## 为什么需要它

微信官方**没有任何导出聊天记录的功能**。手机端「迁移到电脑」产出的是加密包，只能还原回微信，不能变成文字。

微信 4.x 的本地数据是 **SQLCipher 4 加密的 SQLite**：

| | 微信 3.x | 微信 4.0 | 微信 4.1 / 4.2 |
|---|---|---|---|
| 内存里的密钥形态 | `x'<64 hex>'`（**裸 AES 密钥**） | `x'<64 hex>'` / `x'<96 hex>'` | 仅保留口令或 `Config.Cipher` 对象 |
| 是否需要 PBKDF2 | 否 | 是（256 000 轮） | 是（256 000 轮） |
| 现成工具支持 | 很多 | 部分 | **很少** |

4.0 到 4.1 这一步变化，是绝大多数开源工具在 4.1+ 上失效的原因：

- 老思路在内存里搜 **64 位 hex**，找到就直接当 AES 密钥用；
- 4.1+ 内存里要么是 **96 位 hex**（前 64 位口令 + 后 32 位页盐），要么只在打开数据库时经过
  `PBKDF2-HMAC-SHA512(口令, 页盐, 256000)` 派生，不再常驻明文密钥；
- 只搜 64 位的扫描器因此**永远扫不到**，而且报告的是「没找到密钥」，看不出错在哪。

本项目同时支持 Windows 与 macOS 的 4.0 / 4.1 / 4.2+ 正确提取与离线解密方案，见下面的「工作原理」。

---

## 工作原理

分三层，每层都能单独验证，失败了你能知道卡在哪。

### 1. 拿密钥

按平台自动匹配最优路径：

**Windows（推荐：运行时扫 `Config.Cipher`）**

微信 4.1+ 每个数据库的**最终密钥**会以对象形式存在于进程内存里，
带一个固定标签 `com.Tencent.WCDB.Config.Cipher`。按这个标签定位对象、
从对象里取 32 字节密钥，就能直接得到「已经跑完 PBKDF2 的最终密钥」，
连 256 000 轮推导都省了。

`vendor/wcdb_key_tool_windows.py` 是这条路的实现（第三方项目，见 `vendor/LICENSE-WCDB-KEY-TOOL`）。
实测微信 4.2.0.53：20 个库、20 个不同页盐，**一次命中 20/20**，
每个密钥都通过 HMAC 校验。只读，不修改微信任何数据，不需要管理员。

**macOS（支持 4.0.x 与 4.1+ / 4.2+）**

`vendor/wcdb_key_tool_macos.py` + `vendor/wcdb_legacy_scan.py`（同源 MIT 项目）按顺序提供两条路线：

1. **微信 4.1+ / 4.2+（推荐）**：在苹果系统库 `CommonCrypto` 的 `CCKeyDerivationPBKDF` 符号上下 LLDB 断点，
   等待用户在微信内退出登录并重新登录一次，捕获 32 字节 `passphrase`（并缓存到
   `~/.wcdb-key-tool/wechat-passphrase.json`），随后对每个数据库跑 256 000 轮
   `PBKDF2-HMAC-SHA512` 派生并用第 1 页 HMAC-SHA512 校验。
2. **微信 4.0.x（`--legacy-only`）**：通过 Mach VM API 扫描 `WeChat` 进程内存中的
   `x'<64hex_enc_key><32hex_salt>'` 明文材料，无需重新登录或 LLDB。

**备选（Windows 实验性）：登录时 Frida 抓口令**

`scripts/phase2e_login.py` 用 Frida 在 Windows 微信登录时捕获 32 字节 master key，需要 `pip install frida`。

### 2. 解密数据库

SQLCipher 4 的页面布局（`scripts/decrypt_db.py` 实现）：

```
页大小 ps = 4096，reserve = 80，usable = ps - 80 = 4016

第 1 页：salt(16) | 密文[16 : usable] | IV(16) | MAC(64)
第 n 页：           密文[0 : usable] | IV(16) | MAC(64)

密钥派生：
  enc_key = 已知每库密钥（enc_keys 模式），或 PBKDF2-HMAC-SHA512(master, salt, 256000)（key_hex 模式）
  mac_key = PBKDF2-HMAC-SHA512(enc_key, salt 逐字节 XOR 0x3a, 2)

解密：
  明文块 = AES-256-CBC-Decrypt(enc_key, IV=页内 [usable : usable+16], 密文)
  第 1 页解出来的明文，前 16 字节就是 "SQLite format 3\0"

校验：
  HMAC-SHA512(mac_key, 密文区 ‖ IV ‖ LE32(页号))[:64] == 页内 MAC
  MAC 不匹配就整页丢弃，绝不输出半个文件
```

主库快照可在微信运行中只读复制并离线解密，不需要关闭微信。

### 3. 导出

解密后就是标准 SQLite，直接 `sqlite3` 读。

- 每个联系人一张表，表名 `Msg_<md5(wxid)>`；
- `message_content` 可能是 **zstd 压缩**的，看 `WCDB_CT_message_content` 字段：
  `4` = 用 `zstandard` 解压，`0` = 明文；
- `real_sender_id` 去 `Name2Id` 表换成 `user_name`；
- `local_type`：1 文本 / 3 图片 / 34 语音 / 43 视频 / 47 表情 / 49 分享 / 10000 系统。

---

## 快速开始（macOS）

### 前置依赖

- macOS（Apple Silicon / Intel）、Python 3.8+（`wcdb_key_tool_macos.py` 建议 3.10+）
- Xcode Command Line Tools（提供 `lldb` 与 `codesign`）：`xcode-select --install`
- 可选：`brew install ffmpeg`（仅 `scripts/wxam.py` 转码 WXGF 原图需要）
- 微信 4.x 已安装并至少登录过一次、打开过聊天窗口

```bash
# 0. 创建虚拟环境并安装依赖，先做环境自检（只读，不碰聊天内容）
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/selftest.py --verbose

# 1. 确认能自动找到沙盒内的数据目录
python3 scripts/wx_paths.py
```

### 首次提取密钥

macOS 上官方签名的 `WeChat.app` 开启了 Hardened Runtime，内核会拒绝 `lldb` / `task_for_pid` 附加。
**仅在首次提取密钥前**需要做一次本地 ad-hoc 重签名并重启微信：

```bash
sudo codesign --force --deep --sign - /Applications/WeChat.app
# 重启微信并保持运行
```

然后按你的微信版本任选一条命令提取密钥：

**路线 A：微信 4.1+ / 4.2+（推荐，需要退出登录再重新登录一次）**

```bash
# 自动检测多账号中最大的活跃 db_storage；会提示你在微信设置中「退出登录」再重新扫码登录
sudo python3 vendor/wcdb_key_tool_macos.py extract --verbose

# 导入密钥（支持 all_keys.json 或 ~/.wcdb-key-tool/wechat-passphrase.json）
python3 scripts/import_dbkey.py all_keys.json
# 或者直接导入保存下来的 passphrase（key_hex 模式，后续新增分库也能直接派生）：
# python3 scripts/import_dbkey.py ~/.wcdb-key-tool/wechat-passphrase.json
```

**路线 B：微信 4.0.x（纯内存扫描，无需重新登录）**

```bash
sudo python3 vendor/wcdb_key_tool_macos.py extract --legacy-only --verbose
python3 scripts/import_dbkey.py all_keys.json
```

> **macOS 重签名与安全注意事项**
> - **首次重签名会重置登录态**：因为应用签名变化，重启微信后需要重新扫码登录一次，不会删除本地聊天记录。
> - **微信更新会恢复官方签名**：每次微信自动更新后，Apple 官方签名和 Hardened Runtime 会恢复；但只要你已经保存好 `scripts/db_key.json`（或 `~/.wcdb-key-tool/wechat-passphrase.json`），**日常离线解密与导出不需要再次重签名，也不需要 `sudo`**。
> - **终端权限**：如果读取 `~/Library/Containers/com.tencent.xinWeChat/...` 提示权限不足，请在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」中授予当前终端权限。

### 验证与导出（macOS / Windows 通用）

```bash
# 验证密钥（能列出表行数就说明对了）
python3 scripts/decrypt_db.py --count

# 查看所有会话与消息数
python3 scripts/export_chat.py --list

# 导出单个或多个会话
python3 scripts/export_chat.py --talker 张三 --out export
python3 scripts/export_chat.py --talker 张三 --since 2026-01-01 --out export
```

找不到数据目录时可手动指定（zsh / bash）：

```bash
export WX_ACCOUNT_DIR="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/wxid_xxxxxxxx_abcd"
```

---

## 快速开始（Windows）

前置：Windows 10/11、Python 3.8+、微信 4.x **已登录并在运行**。

```powershell
# 0. 装依赖，先自检一遍（不碰数据，只告诉你缺什么）
pip install -r requirements.txt
python scripts/selftest.py --verbose

# 1. 确认能找到数据目录（找不到就先设环境变量，见下）
python scripts/wx_paths.py

# 2. 提取密钥 → 当前目录生成 all_keys.json
#    要求：微信已登录、正在运行
python vendor/wcdb_key_tool_windows.py extract --db-dir <第 1 步打印的 db_storage 路径> --verbose

# 3. 转成解密器认识的格式 → scripts/db_key.json
python scripts/import_dbkey.py all_keys.json

# 4. 验证密钥（能列出表行数就说明对了）
python scripts/decrypt_db.py --count

# 5. 看有哪些会话，挑出你要的那一个
python scripts/export_chat.py --list

# 6. 只导出那个会话
python scripts/export_chat.py --talker 张三 --out export
```

`--talker` 接受 **wxid / 备注 / 昵称**，而且不用打全：备注是「南工大 26土木 张三」时，
只写 `张三` 也能命中；`wxid_xxx` 这种形式走精确匹配，不会误伤。

其它常用：

```powershell
# 按时间增量（只要 2026-01-01 之后的消息）
python scripts/export_chat.py --talker 张三 --since 2026-01-01 --out export

# 一次导多个会话
python scripts/export_chat.py --talker 张三 --talker 李四 --out export

# 手动指定数据库路径（不想自动定位时）
python scripts/export_chat.py "D:\somewhere\message_0.db" --talker 张三 --out export
```

找不到数据目录时手动指定（PowerShell）：

```powershell
$env:WX_ACCOUNT_DIR = "C:\Users\你\Documents\xwechat_files\wxid_xxxxxxxx_abcd"
```

---

## 定时增量导出（`daily_export.py`）

### macOS（`launchd`）

在 `~/Library/LaunchAgents/com.local.wechat-4x-export.plist` 创建如下配置（将路径替换为你本机的仓库与虚拟环境路径），即可每天 12:00 / 18:00 / 22:00 自动离线增量导出并发送 macOS 通知：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.wechat-4x-export</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/wechat-4x-export/.venv/bin/python3</string>
    <string>/path/to/wechat-4x-export/scripts/daily_export.py</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/path/to/wechat-4x-export</string>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Hour</key><integer>12</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>22</integer><key>Minute</key><integer>0</integer></dict>
  </array>
  <key>StandardOutPath</key>
  <string>/tmp/wechat-4x-export.out.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/wechat-4x-export.err.log</string>
</dict>
</plist>
```

加载并启用：

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.local.wechat-4x-export.plist
# 停用卸载：
# launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.local.wechat-4x-export.plist
```

### Windows（任务计划程序）

在「任务计划程序」中新建任务，触发器设为每日 12:00 / 18:00 / 22:00，操作执行：

```powershell
python C:\path\to\wechat-4x-export\scripts\daily_export.py
```

---

## 脚本清单

| 脚本 | 作用 |
|---|---|
| `scripts/selftest.py` | 环境自检（Windows / macOS）：Python / 依赖 / 数据目录 / 库文件 / 微信进程 / lldb & codesign / vendor |
| `scripts/wx_paths.py` | 跨平台自动发现 `xwechat_files/<wxid>/db_storage`（支持 macOS 沙盒容器与 Windows），多账号时挑 `message_0.db` 最大的 |
| `scripts/import_dbkey.py` | 自动识别 `all_keys.json`、`wechat-passphrase.json` 或 64 位 hex master key，转成 `scripts/db_key.json` |
| `scripts/decrypt_db.py` | 核心解密器；`--count` 验证密钥，`--out` 落盘，`--no-verify` 跳过 HMAC |
| `scripts/export_chat.py` | 导聊天记录为 Markdown（支持 zstd 压缩消息）；`--list` 列会话，`--talker` 过滤，`--since` 增量，`--prune` 清旧文件 |
| `scripts/export_biz.py` | 导出公众号文章（`--all` 关掉白名单，`--db-root` 指定库） |
| `scripts/daily_export.py` | 定时增量导出（水位过滤 + 白名单 + 桌面通知 + 媒体归档） |
| `scripts/decrypt_dat.py` | 解密 `.dat` 图片（V1 / V2 / 旧版 XOR） |
| `scripts/find_image_key.py` | 跨平台进程内存扫描提取 `.dat` V2 图片 AES 密钥（Windows `ReadProcessMemory` / macOS Mach VM） |
| `scripts/media_archive.py` | 按会话 + 月份归档图片/视频/文件 |
| `scripts/activity_check.py` | 新消息活动检测 + 桌面通知（macOS `osascript` / Windows toast） |
| `scripts/wxam.py` | WXAM / WXGF 原图转 JPEG（依赖 `ffmpeg`） |
| `scripts/phase2*.py`、`phase3_verify3.py`、`hook_image_key3.py` | 实验性脚本：Windows Frida 抓口令 / 图片密钥、离线候选密钥校验 |
| `vendor/wcdb_key_tool_macos.py` + `vendor/wcdb_legacy_scan.py` | macOS 第三方密钥提取器（4.0.x 内存扫描 + 4.1+/4.2+ LLDB 抓 passphrase + CommonCrypto 解密） |
| `vendor/wcdb_key_tool_windows.py` | Windows 第三方密钥提取器（`Config.Cipher` 扫描，`extract` / `decrypt` 两个子命令） |

---

## 排错

**`没找到微信数据目录`**
微信 4.x 必须先登录过、并点开过至少一个聊天窗口，`db_storage` 才会落盘。
- macOS 默认目录：`~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<wxid>/db_storage`
- Windows 默认目录：`%USERPROFILE%\Documents\xwechat_files\<wxid>\db_storage`（不是老的 `WeChat Files`）

**macOS 报 `task_for_pid failed` 或 LLDB 无法 attach**
- 确认已用 `sudo codesign --force --deep --sign - /Applications/WeChat.app` 重签名并**重启微信**；
- 确认提取命令前加了 `sudo`；
- 微信自动更新后会恢复官方签名，需要重新执行一次重签名。

**`找到 X 个库，0 个密钥`**
- 微信是不是已经退出了？提取密钥要求微信正在运行；
- 登录的是不是另一个账号？多账号会有多个 `wxid_*` 目录，可通过 `WX_ACCOUNT_DIR` 或 `--db-dir` 显式指定。

**`HMAC 校验失败`**
密钥和库对不上。最常见是混用了两台机器或两个账号的 `all_keys.json`——**每台机器、每个账号的密钥是独立的**，
换机器或换号必须重新提取。

**自己写扫描器时最容易踩的坑**

想用「解密第 1 页第一块，看是不是 `SQLite format 3\0`」当判据的话——**这个判据是错的**。

第 1 页的前 16 字节是**盐**（明文），密文从 offset 16 才开始。
所以解出来的首块是文件头的 **[16:32]**：

```
[0:2]  = 页大小（大端，0x1000 = 4096）
[2]    = write version，通常是 1
[3]    = read version，通常是 1
[4]    = 每页保留字节数，SQLCipher 4 是 80
```

拿它去比 `b"SQLite format 3\x00"` 会 100% 不匹配，你会以为自己扫了五亿个候选都没中，
其实判定条件本身不可能成立。这条坑吃掉了我一整天。

---

## 已知限制

- macOS 首次提取密钥需要 `sudo` 与对本地 `/Applications/WeChat.app` 做 ad-hoc 重签名（提取完毕后离线解密与导出均不再需要）。
- 微信版本更新后 Windows `Config.Cipher` 定位或 macOS 派生路径可能变化，届时需要同步更新 `vendor/` 工具。
- 群聊、公众号、系统消息的 `local_type` 很多，部分特殊消息会退化成占位文本。
- 语音 `.silk` 需要额外转码才能播放。
- 导出的内容**完全等于**数据库里的原文，包括别人的隐私。见下。

---

## 安全与合规

工具本身只读本地文件。但用完之后的数据是你的责任：

- **解密后的 `.db` 是不加密的 SQLite**，里面是你和所有人的全部对话。
  别放网盘、别放同步目录、别留在公共机器上，用完删。
- `scripts/db_key.json`、`all_keys.json`、`~/.wcdb-key-tool/wechat-passphrase.json`、`scripts/image_key.json` 都是敏感密钥文件，切勿外传或提交到 git。
- 导出的 Markdown 同样。想公开分享，先自己脱敏。
- **只读不写**。任何自动回复、批量发送、模拟登录的行为都会显著提高风控命中率，
  那不是这个项目的目标。
- 拿到的数据里如果有第三方的对话，你和第三方之间就多了一份你没有的权力。
  怎么用，取决于你。

---

## 致谢

- [`TANGandXUE/wcdb-key-tool`](https://github.com/TANGandXUE/wcdb-key-tool) —— Windows `Config.Cipher` 扫描与 macOS（4.0.x 内存扫描 + 4.1+/4.2+ LLDB 抓口令）提取工具
- [`sjzar/chatlog`](https://github.com/sjzar/chatlog) —— 微信数据库结构与 4.x 适配的先行者
- SQLCipher 官方文档 —— 页面布局与 KDF 参数

## 许可

MIT，见 `LICENSE`。`vendor/` 下的第三方代码遵循其自带许可（`vendor/LICENSE-WCDB-KEY-TOOL`）。
