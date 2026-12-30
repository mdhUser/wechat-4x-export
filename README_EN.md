# wechat-4x-export

Decrypt and export **WeChat 4.x (Windows & macOS) local chat databases** to readable Markdown / CSV.

Fully offline, read-only, no network. Supports both Windows (4.0 / 4.1 / 4.2+) and macOS (4.0.x / 4.1+ / 4.2+).

---

## Why this exists

WeChat has no official way to export chat history. The built-in "migrate to PC" produces an
encrypted archive that can only be restored back into WeChat — you cannot get plain text out of it.

Local data in WeChat 4.x is **SQLCipher 4 encrypted SQLite**:

| | WeChat 3.x | WeChat 4.0 | WeChat 4.1 / 4.2 |
|---|---|---|---|
| Key in memory | `x'<64 hex>'` (**raw AES key**) | `x'<64 hex>'` / `x'<96 hex>'` | Passphrase or `Config.Cipher` object only |
| PBKDF2 needed | no | yes (256,000 rounds) | yes (256,000 rounds) |
| Supported by existing OSS tools | widely | partially | **rare** |

That 4.0 → 4.1 change is why most open-source tools silently fail on 4.1+:
they scan memory for **64 hex chars** and treat the hit as a raw AES key. On 4.1+ the buffer is
either **96 hex chars** (64 of passphrase + 32 of page salt) or derived on demand via
`PBKDF2-HMAC-SHA512(passphrase, salt, 256000)`. A 64-hex scanner can never match it, and it
reports "key not found" rather than "your search pattern is wrong".

---

## How it works

### 1. Get the key

**Windows (recommended: runtime `Config.Cipher` scan)**

On 4.1+ the final per-database key lives in process memory as a tagged object,
`com.Tencent.WCDB.Config.Cipher`. Locating that object and reading its 32-byte key gives you the
**already-derived** key, skipping all 256,000 PBKDF2 rounds.

`vendor/wcdb_key_tool_windows.py` implements this (third-party, see `vendor/LICENSE-WCDB-KEY-TOOL`).
Measured on WeChat 4.2.0.53: 20 databases, 20 distinct salts, **20/20 hit**, every key passing
HMAC verification. Read-only, no admin, no process modification.

**macOS (WeChat 4.0.x & 4.1+ / 4.2+)**

`vendor/wcdb_key_tool_macos.py` + `vendor/wcdb_legacy_scan.py` (from the same MIT-licensed upstream)
support both macOS generations:

1. **WeChat 4.1+ / 4.2+ (recommended)**: attaches `lldb` to Apple's `CommonCrypto`
   `CCKeyDerivationPBKDF` symbol, waits for one log-out + log-in cycle to capture the 32-byte
   passphrase (cached in `~/.wcdb-key-tool/wechat-passphrase.json`), then runs 256,000-round
   `PBKDF2-HMAC-SHA512` per database and verifies Page 1 HMAC-SHA512.
2. **WeChat 4.0.x (`--legacy-only`)**: scans `WeChat` process memory via Mach VM APIs for
   `x'<64hex_enc_key><32hex_salt>'` without needing a re-login or `lldb`.

**Alternative (Windows experimental): capture passphrase at login with Frida**

`scripts/phase2e_login.py` hooks WeChat at login on Windows to capture the 32-byte master key;
requires `pip install frida`.

### 2. Decrypt

SQLCipher 4 page layout (implemented in `scripts/decrypt_db.py`):

```
page size ps = 4096, reserve = 80, usable = ps - 80 = 4016

page 1 : salt(16) | ciphertext[16 : usable] | IV(16) | MAC(64)
page n :            ciphertext[0  : usable] | IV(16) | MAC(64)

keys:
  enc_key = known per-DB key (enc_keys mode), or PBKDF2-HMAC-SHA512(master, salt, 256000) (key_hex mode)
  mac_key = PBKDF2-HMAC-SHA512(enc_key, salt XOR 0x3a per byte, 2)

decrypt:
  plaintext = AES-256-CBC-Decrypt(enc_key, IV = page[usable : usable+16], ciphertext)
  page 1 plaintext starts with b"SQLite format 3\x00"

verify:
  HMAC-SHA512(mac_key, ciphertext ‖ IV ‖ LE32(page number))[:64] == page MAC
  a mismatching page is discarded entirely — never emit a half-broken file
```

Database snapshots can be copied read-only and decrypted offline without closing WeChat.

### 3. Export

The decrypted file is plain SQLite.

- one table per contact, named `Msg_<md5(wxid)>`
- `message_content` may be **zstd compressed** — check `WCDB_CT_message_content`:
  `4` = decompress with `zstandard`, `0` = plain text
- resolve `real_sender_id` through the `Name2Id` table
- `local_type`: 1 text / 3 image / 34 voice / 43 video / 47 sticker / 49 share / 10000 system

---

## Quick start (macOS)

### Prerequisites

- macOS (Apple Silicon or Intel), Python 3.8+ (3.10+ recommended for `wcdb_key_tool_macos.py`)
- Xcode Command Line Tools (`lldb` and `codesign`): `xcode-select --install`
- Optional: `brew install ffmpeg` (only needed by `scripts/wxam.py` to transcode WXGF original images)
- WeChat 4.x installed, logged in at least once, and at least one chat window opened

```bash
# 0. create a venv, install deps, and run the read-only environment check
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/selftest.py --verbose

# 1. verify the sandboxed data directory is detected
python3 scripts/wx_paths.py
```

### One-time key extraction

Official builds of `/Applications/WeChat.app` ship with Hardened Runtime enabled, which blocks
`lldb` and `task_for_pid`. Before the initial key extraction, apply a local ad-hoc signature and
restart WeChat:

```bash
sudo codesign --force --deep --sign - /Applications/WeChat.app
# Restart WeChat and keep it running
```

Then run the route matching your WeChat version:

**Route A: WeChat 4.1+ / 4.2+ (recommended; requires one re-login)**

```bash
# Auto-detects the active account's db_storage; log out inside WeChat settings and sign back in when prompted
sudo python3 vendor/wcdb_key_tool_macos.py extract --verbose

# Import keys into scripts/db_key.json (supports all_keys.json or ~/.wcdb-key-tool/wechat-passphrase.json)
python3 scripts/import_dbkey.py all_keys.json
# Or import the cached passphrase directly (key_hex mode, works even for newly created DB shards):
# python3 scripts/import_dbkey.py ~/.wcdb-key-tool/wechat-passphrase.json
```

**Route B: WeChat 4.0.x (memory scan only; no re-login required)**

```bash
sudo python3 vendor/wcdb_key_tool_macos.py extract --legacy-only --verbose
python3 scripts/import_dbkey.py all_keys.json
```

> **macOS re-signing & security notes**
> - **Login state resets on first re-sign**: changing the app signature logs WeChat out once on restart; local chat databases are preserved.
> - **WeChat updates restore Apple's signature**: an update re-enables Hardened Runtime, so you would only need to re-sign again if you ever need to extract keys anew. Once `scripts/db_key.json` (or `~/.wcdb-key-tool/wechat-passphrase.json`) is saved, **all offline decryption and exports continue working without re-signing or `sudo`**.
> - **Terminal permissions**: if macOS denies access to `~/Library/Containers/com.tencent.xinWeChat/...`, grant Full Disk Access to your terminal app in System Settings → Privacy & Security.

### Verify & export (macOS & Windows)

```bash
# Verify keys (listing table row counts confirms decryption succeeded)
python3 scripts/decrypt_db.py --count

# List conversations and message counts
python3 scripts/export_chat.py --list

# Export one or more conversations
python3 scripts/export_chat.py --talker Alice --out export
python3 scripts/export_chat.py --talker Alice --since 2026-01-01 --out export
```

If auto-detection fails (zsh / bash):

```bash
export WX_ACCOUNT_DIR="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/wxid_xxxxxxxx_abcd"
```

---

## Quick start (Windows)

Requirements: Windows 10/11, Python 3.8+, WeChat 4.x **logged in and running**.

```powershell
# 0. install deps, then check the environment (touches no data, just tells you what's missing)
pip install -r requirements.txt
python scripts/selftest.py --verbose

# 1. confirm the data directory is discoverable
python scripts/wx_paths.py

# 2. extract keys -> all_keys.json in the current directory
#    requires WeChat to be logged in and running
python vendor/wcdb_key_tool_windows.py extract --db-dir <db_storage path from step 1> --verbose

# 3. convert to the format the decryptor expects -> scripts/db_key.json
python scripts/import_dbkey.py all_keys.json

# 4. verify (if it lists table row counts, the key is right)
python scripts/decrypt_db.py --count

# 5. list conversations and pick the one you want
python scripts/export_chat.py --list

# 6. export just that conversation
python scripts/export_chat.py --talker Alice --out export
```

`--talker` accepts a **wxid, a remark, or a nickname**, and does not need the full string: if the
remark is `NJTech 26 Civil Alice`, passing `Alice` still matches. Values shaped like `wxid_...` use
exact matching so they cannot hit an unrelated conversation.

More:

```powershell
# incremental: only messages after a date
python scripts/export_chat.py --talker Alice --since 2026-01-01 --out export

# several conversations at once
python scripts/export_chat.py --talker Alice --talker Bob --out export

# explicit database path
python scripts/export_chat.py "D:\somewhere\message_0.db" --talker Alice --out export
```

If auto-detection fails (PowerShell):

```powershell
$env:WX_ACCOUNT_DIR = "C:\Users\you\Documents\xwechat_files\wxid_xxxxxxxx_abcd"
```

---

## Scheduled incremental export (`daily_export.py`)

### macOS (`launchd`)

Save the following plist to `~/Library/LaunchAgents/com.local.wechat-4x-export.plist` (replacing paths with your local repo and venv) to run offline incremental exports at 12:00, 18:00, and 22:00 with native macOS notifications:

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

Enable it:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.local.wechat-4x-export.plist
# To unload:
# launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.local.wechat-4x-export.plist
```

### Windows (Task Scheduler)

Create a scheduled task running at 12:00 / 18:00 / 22:00 executing:

```powershell
python C:\path\to\wechat-4x-export\scripts\daily_export.py
```

---

## Scripts

| Script | Purpose |
|---|---|
| `scripts/selftest.py` | cross-platform environment check (Windows / macOS): Python, deps, data dir, DB files, WeChat status, `lldb` & `codesign`, vendored tools |
| `scripts/wx_paths.py` | cross-platform discovery of `xwechat_files/<wxid>/db_storage` (macOS sandbox + Windows); picks the account with the largest `message_0.db` |
| `scripts/import_dbkey.py` | auto-detects `all_keys.json`, `wechat-passphrase.json`, or a 64-hex master key and writes `scripts/db_key.json` |
| `scripts/decrypt_db.py` | core decryptor; `--count` verifies the key, `--out` writes files, `--no-verify` skips HMAC |
| `scripts/export_chat.py` | export conversations to Markdown (including zstd-compressed messages); `--list`, `--talker`, `--since`, `--prune` |
| `scripts/export_biz.py` | export official-account articles (`--all` disables the whitelist, `--db-root` sets the DB dir) |
| `scripts/daily_export.py` | incremental scheduled export with high-water mark, desktop notifications, and media archiving |
| `scripts/decrypt_dat.py` | decrypt `.dat` images (V1 / V2 / legacy XOR) |
| `scripts/find_image_key.py` | cross-platform memory scanner for `.dat` V2 AES key (Windows `ReadProcessMemory` / macOS Mach VM) |
| `scripts/media_archive.py` | archive images/video/files by conversation and month |
| `scripts/activity_check.py` | detect new messages and send desktop notifications (macOS `osascript` / Windows toast) |
| `scripts/wxam.py` | decode WXAM / WXGF images to JPEG (requires `ffmpeg`) |
| `scripts/phase2*.py`, `phase3_verify3.py`, `hook_image_key3.py` | experimental: Windows Frida capture and offline key-candidate verification |
| `vendor/wcdb_key_tool_macos.py` + `vendor/wcdb_legacy_scan.py` | macOS third-party key extractor (4.0.x memory scan + 4.1+/4.2+ LLDB capture + CommonCrypto decryption) |
| `vendor/wcdb_key_tool_windows.py` | Windows third-party key extractor (`Config.Cipher` scan; `extract` / `decrypt` subcommands) |

---

## Troubleshooting

**`no WeChat data directory found`**
`db_storage` only exists after 4.x has been logged in at least once and at least one chat window
has been opened.
- macOS default: `~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<wxid>/db_storage`
- Windows default: `%USERPROFILE%\Documents\xwechat_files\<wxid>\db_storage` (not the legacy `WeChat Files`)

**macOS `task_for_pid failed` or LLDB cannot attach**
- Confirm `/Applications/WeChat.app` was ad-hoc re-signed (`sudo codesign --force --deep --sign - /Applications/WeChat.app`) and **restarted**;
- Confirm the extraction command was run with `sudo`;
- WeChat updates restore Apple's signature, requiring a re-sign if you need to extract keys again.

**`found N databases, 0 keys`**
Is WeChat still running? Key extraction requires a live WeChat process. Logged into a
different account? Multiple `wxid_*` directories can coexist — specify `WX_ACCOUNT_DIR` or `--db-dir`.

**`HMAC verification failed`**
Key and database do not belong together. The most common cause is reusing an `all_keys.json`
from another machine or account — **keys are per-machine and per-account**; re-extract after switching.

**The trap when writing your own scanner**

Do not verify a candidate key by decrypting page 1's first block and comparing it to
`b"SQLite format 3\x00"`. That test can never pass.

Page 1 begins with the 16-byte **salt in plaintext**; ciphertext starts at offset 16. So the first
decrypted block is the *tail* of the SQLite header:

```
[0:2] = page size, big-endian (0x1000 = 4096)
[2]   = write version, usually 1
[3]   = read version, usually 1
[4]   = reserved bytes per page, 80 for SQLCipher 4
```

Comparing it against `SQLite format 3\0` fails for every candidate, and you conclude that all
500 million candidates missed — when the predicate itself was impossible. This cost me a full day.

---

## Limitations

- Initial key extraction on macOS requires `sudo` and locally ad-hoc re-signing `/Applications/WeChat.app` (offline decryption and export require neither once keys are saved).
- A WeChat update may change how `Config.Cipher` or key derivation works; `vendor/` tools may need updating.
- Group chats, official accounts and system messages have many `local_type` values and degrade to
  placeholders.
- Voice `.silk` needs an extra transcoding step to be playable.
- What you export is the raw database content, including other people's messages. See below.

---

## Safety

The tool only reads local files. What happens to the data afterwards is on you:

- **A decrypted `.db` is unencrypted SQLite** holding every conversation you ever had.
  Keep it off cloud drives and sync folders, and delete it when done.
- `scripts/db_key.json`, `all_keys.json`, `~/.wcdb-key-tool/wechat-passphrase.json`, and `scripts/image_key.json` are sensitive key files — never share them or commit them to git.
- Exported Markdown is the same. Desensitize before sharing anything publicly.
- **Read, never write.** Auto-replying, bulk sending or session emulation sharply raises the risk
  of account restriction — that is not what this project is for.
- If the data includes third parties, you now hold power over them that they never granted.
  How you use it is your call.

---

## Credits

- [`TANGandXUE/wcdb-key-tool`](https://github.com/TANGandXUE/wcdb-key-tool) — Windows `Config.Cipher` runtime scan and macOS 4.0.x / 4.1+ key extraction
- [`sjzar/chatlog`](https://github.com/sjzar/chatlog) — earlier work on WeChat 4.x database structure
- SQLCipher documentation — page format and KDF parameters

## License

MIT — see `LICENSE`. Files under `vendor/` keep their own license.
