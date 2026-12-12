# wechat-4x-export

把 **微信 4.x（Windows）** 本地加密数据库解密，并导出成可读的 Markdown / CSV 聊天记录。

纯离线、只读、不联网。不需要注入微信进程（可选），不需要管理员权限。

> 这是个「一次性把数据拿出来」的工具，不是爬虫，也不会替你发消息。

---

## 为什么需要它

微信官方**没有任何导出聊天记录的功能**。手机端「迁移到电脑」产出的是加密包，只能还原回微信，不能变成文字。

微信 4.x 的本地数据是 **SQLCipher 4 加密的 SQLite**：

| | 微信 3.x | 微信 4.0 | 微信 4.1 / 4.2 |
|---|---|---|---|
| 内存里的密钥形态 | `x'<64 hex>'`（**裸 AES 密钥**） | `x'<64 hex>'` | `x'<96 hex>'` = 64 hex 口令 + 32 hex 页盐 |
| 是否需要 PBKDF2 | 否 | 是（256 000 轮） | 是（256 000 轮） |
| 现成工具支持 | 很多 | 部分 | **几乎没有** |

4.0 到 4.1 这一步变化，是绝大多数开源工具在 4.1+ 上失效的原因：

- 老思路在内存里搜 **64 位 hex**，找到就直接当 AES 密钥用；
- 4.1+ 内存里是 **96 位 hex**，前 64 位是口令、后 32 位是页盐，真正密钥要再跑一次
  `PBKDF2-HMAC-SHA512(口令, 页盐, 256000)` 才能得到；
- 只搜 64 位的扫描器因此**永远扫不到**，而且报告的是「没找到密钥」，看不出错在哪。

本项目记录并实现了 4.2 的正确做法，见下面的「工作原理」。

---

## 工作原理

分三层，每层都能单独验证，失败了你能知道卡在哪。

### 1. 拿密钥

两条路，优先第一条。

**A. 运行时扫 `Config.Cipher`（推荐）**

微信 4.1+ 每个数据库的**最终密钥**会以对象形式存在于进程内存里，
带一个固定标签 `com.Tencent.WCDB.Config.Cipher`。按这个标签定位对象、
从对象里取 32 字节密钥，就能直接得到「已经跑完 PBKDF2 的最终密钥」，
连 256 000 轮推导都省了。

`vendor/wcdb_key_tool_windows.py` 是这条路的实现（第三方项目，见 `vendor/LICENSE-WCDB-KEY-TOOL`）。
实测微信 4.2.0.53：20 个库、20 个不同页盐，**一次命中 20/20**，
每个密钥都通过 HMAC 校验。只读，不修改微信任何数据，不需要管理员。

**B. 登录时抓口令 + 自己推导**

用 Frida 在微信登录那一刻 hook，capture 到 32 字节口令（master key），
之后按页盐跑 `PBKDF2-HMAC-SHA512(master, salt, 256000)` 得到每个库的密钥。
`scripts/phase2e_login.py` 走这条路，属于实验性代码，需要 `pip install frida`。

### 2. 解密数据库

SQLCipher 4 的页面布局（`scripts/decrypt_db.py` 实现）：

```
页大小 ps = 4096，reserve = 80，usable = ps - 80 = 4016

第 1 页：salt(16) | 密文[16 : usable] | IV(16) | MAC(64)
第 n 页：           密文[0 : usable] | IV(16) | MAC(64)

说密钥：
  enc_key = 已知密钥（模式 A），或 PBKDF2-HMAC-SHA512(master, salt, 256000)（模式 B）
  mac_key = PBKDF2-HMAC-SHA512(enc_key, salt 逐字节 XOR 0x3a, 2)

解密：
  明文块 = AES-256-CBC-Decrypt(enc_key, IV=页内 [usable : usable+16], 密文)
  第 1 页解出来的明文，前 16 字节就是 "SQLite format 3\0"

校验：
  HMAC-SHA512(mac_key, 密文区 ‖ IV ‖ LE32(页号))[:64] == 页内 MAC
  MAC 不匹配就整页丢弃，绝不输出半个文件
```

`-wal` 文件里的帧和主库页是同一套格式、同一把密钥，解析后按页号覆盖即可，
所以**不需要微信关闭**也能解出一个一致的快照。

### 3. 导出

解密后就是标准 SQLite，直接 `sqlite3` 读。

- 每个联系人一张表，表名 `Msg_<md5(wxid)>`；
- `message_content` 可能是 **zstd 压缩**的，看 `WCDB_CT_message_content` 字段：
  `4` = 要 `zstandard` 解压，`0` = 明文；
- `real_sender_id` 去 `Name2Id` 表换成 `user_name`；
- `local_type`：1 文本 / 3 图片 / 34 语音 / 43 视频 / 47 表情 / 49 分享 / 10000 系统。

---

## 快速开始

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

找不到数据目录时手动指定：

```powershell
$env:WX_ACCOUNT_DIR = "C:\Users\你\Documents\xwechat_files\wxid_xxxxxxxx_abcd"
```

---

## 脚本清单

| 脚本 | 作用 |
|---|---|
| `scripts/selftest.py` | 环境自检：Python / 依赖 / 数据目录 / 库文件 / 微信是否在运行 / vendor 是否齐 |
| `scripts/wx_paths.py` | 自动发现 `xwechat_files/<wxid>/db_storage`，多账号时挑 `message_0.db` 最大的 |
| `scripts/import_dbkey.py` | 把 `all_keys.json` 或 64 位 hex 的 master key 转成 `db_key.json` |
| `scripts/decrypt_db.py` | 核心解密器；`--count` 验证密钥，`--out` 落盘，`--no-verify` 跳过 HMAC |
| `scripts/export_chat.py` | 导聊天记录为 Markdown；`--list` 列会话，`--talker` 过滤，`--since` 增量，`--prune` 清旧文件 |
| `scripts/export_biz.py` | 导出公众号文章（`--all` 关掉白名单，`--db-root` 指定库） |
| `scripts/daily_export.py` | 定时增量导出（水位过滤 + 会话白名单） |
| `scripts/decrypt_dat.py` | 解密 `.dat` 图片（V1 / V2 两套格式） |
| `scripts/media_archive.py` | 按会话 + 月份归档图片/视频/语音 |
| `scripts/activity_check.py` | 判断微信是否在前台活跃（避免打扰 / 降低风控） |
| `scripts/phase2*.py`、`phase3_verify3.py`、`find_image_key.py`、`hook_image_key3.py`、`wxam.py` | 实验性：Frida 抓口令、图片密钥扫描、内存页校验 |
| `vendor/wcdb_key_tool_windows.py` | 第三方密钥提取器（`Config.Cipher` 扫描，`extract` / `decrypt` 两个子命令） |

---

## 排错

**`没找到微信数据目录`**
微信 4.x 必须先登录过、并点开过至少一个聊天窗口，`db_storage` 才会落盘。
另外确认你看的是 `Documents\xwechat_files`，不是老的 `Documents\WeChat Files`。

**`找到 X 个库，0 个密钥`**
- 微信是不是已经退出了？`Config.Cipher` 对象只存在于运行中的进程里；
- 登录的是不是另一个账号？多账号会有多个 `wxid_*` 目录，扫错目录出不来密钥。

**`HMAC 校验失败`**
密钥和库对不上。最常见是混用了两台机器的 `all_keys.json`——**每台机器的密钥是独立的**，
换机器必须重新提取。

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

- **只支持 Windows**。macOS 的密钥位置不同，本项目未覆盖。
- 微信版本更新后 `Config.Cipher` 的定位方式可能失效，届时需要重新分析。
- 群聊、公众号、系统消息的 `local_type` 很多，导出会退化成占位文本。
- 语音 `.silk` 需要额外转码才能播放。
- 导出的内容**完全等于**数据库里的原文，包括别人的隐私。见下。

---

## 安全与合规

工具本身只读本地文件。但用完之后的数据是你的责任：

- **解密后的 `.db` 是不加密的 SQLite**，里面是你和所有人的全部对话。
  别放网盘、别放同步目录、别留在公共机器上，用完删。
- 导出的 Markdown 同样。想公开分享，先自己脱敏。
- **只读不写**。任何自动回复、批量发送、模拟登录的行为都会显著提高风控命中率，
  那不是这个项目的目标。
- 拿到的数据里如果有第三方的对话，你和第三方之间就多了一份你没有的权力。
  怎么用，取决于你。

---

## 致谢

- [`TANGandXUE/wcdb-key-tool`](https://github.com/TANGandXUE/wcdb-key-tool) —— Windows 4.1+ 的 `Config.Cipher` 运行时扫描思路与实现
- [`sjzar/chatlog`](https://github.com/sjzar/chatlog) —— 微信数据库结构与 4.x 适配的先行者
- SQLCipher 官方文档 —— 页面布局与 KDF 参数

## 许可

MIT，见 `LICENSE`。`vendor/` 下的第三方代码遵循其自带许可（`vendor/LICENSE-WCDB-KEY-TOOL`）。
