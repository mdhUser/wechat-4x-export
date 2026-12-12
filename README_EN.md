# wechat-4x-export

Decrypt and export **WeChat 4.x (Windows) local chat databases** to readable Markdown / CSV.

Fully offline, read-only, no network. No process injection required (optional), no admin rights.

---

## Why this exists

WeChat has no official way to export chat history. The built-in "migrate to PC" produces an
encrypted archive that can only be restored back into WeChat — you cannot get plain text out of it.

Local data in WeChat 4.x is **SQLCipher 4 encrypted SQLite**:

| | WeChat 3.x | WeChat 4.0 | WeChat 4.1 / 4.2 |
|---|---|---|---|
| Key in memory | `x'<64 hex>'` (**raw AES key**) | `x'<64 hex>'` | `x'<96 hex>'` = 64 hex passphrase + 32 hex page salt |
| PBKDF2 needed | no | yes (256,000 rounds) | yes (256,000 rounds) |
| Supported by existing OSS tools | widely | partially | **almost none** |

That 4.0 → 4.1 change is why most open-source tools silently fail on 4.1+:
they scan memory for **64 hex chars** and treat the hit as a raw AES key. On 4.1+ the buffer is
**96 hex chars** — 64 of passphrase, 32 of page salt — and the real key only comes out after
`PBKDF2-HMAC-SHA512(passphrase, salt, 256000)`. A 64-hex scanner can never match it, and it
reports "key not found" rather than "your search pattern is wrong".

---

## How it works

### 1. Get the key

**A. Runtime `Config.Cipher` scan (recommended)**

On 4.1+ the final per-database key lives in process memory as a tagged object,
`com.Tencent.WCDB.Config.Cipher`. Locating that object and reading its 32-byte key gives you the
**already-derived** key, skipping all 256,000 PBKDF2 rounds.

`vendor/wcdb_key_tool_windows.py` implements this (third-party, see `vendor/LICENSE-WCDB-KEY-TOOL`).
Measured on WeChat 4.2.0.53: 20 databases, 20 distinct salts, **20/20 hit**, every key passing
HMAC verification. Read-only, no admin, no process modification.

**B. Capture the passphrase at login, derive yourself**

Hook WeChat at login with Frida, capture the 32-byte master key, then run
`PBKDF2-HMAC-SHA512(master, salt, 256000)` per database.
`scripts/phase2e_login.py` is the experimental path; requires `pip install frida`.

### 2. Decrypt

SQLCipher 4 page layout (implemented in `scripts/decrypt_db.py`):

```
page size ps = 4096, reserve = 80, usable = ps - 80 = 4016

page 1 : salt(16) | ciphertext[16 : usable] | IV(16) | MAC(64)
page n :            ciphertext[0  : usable] | IV(16) | MAC(64)

keys:
  enc_key = known key (mode A), or PBKDF2-HMAC-SHA512(master, salt, 256000) (mode B)
  mac_key = PBKDF2-HMAC-SHA512(enc_key, salt XOR 0x3a per byte, 2)

decrypt:
  plaintext = AES-256-CBC-Decrypt(enc_key, IV = page[usable : usable+16], ciphertext)
  page 1 plaintext starts with b"SQLite format 3\x00"

verify:
  HMAC-SHA512(mac_key, ciphertext ‖ IV ‖ LE32(page number))[:64] == page MAC
  a mismatching page is discarded entirely — never emit a half-broken file
```

Frames in `-wal` use the same format and key, so you get a consistent snapshot
**without closing WeChat**.

### 3. Export

The decrypted file is plain SQLite.

- one table per contact, named `Msg_<md5(wxid)>`
- `message_content` may be **zstd compressed** — check `WCDB_CT_message_content`:
  `4` = decompress with `zstandard`, `0` = plain text
- resolve `real_sender_id` through the `Name2Id` table
- `local_type`: 1 text / 3 image / 34 voice / 43 video / 47 sticker / 49 share / 10000 system

---

## Quick start

Requirements: Windows 10/11, Python 3.8+, WeChat 4.x **logged in**.

```powershell
pip install -r requirements.txt

# locate the data directory
python scripts/wx_paths.py

# extract keys -> all_keys.json
python vendor/wcdb_key_tool_windows.py extract --db-dir <db_storage path> --verbose

# decrypt everything
python scripts/decrypt_db.py --enc-keys all_keys.json

# export one conversation
python scripts/export_chat.py --talker <wxid or remark> --out export
```

If auto-detection fails:

```powershell
$env:WX_ACCOUNT_DIR = "C:\Users\you\Documents\xwechat_files\wxid_xxxxxxxx_abcd"
```

---

## Scripts

| Script | Purpose |
|---|---|
| `scripts/wx_paths.py` | discover `xwechat_files/<wxid>/db_storage`; picks the account with the largest `message_0.db` |
| `scripts/decrypt_db.py` | core decryptor; supports `--enc-keys` (per-DB keys) and master-key mode; merges WAL |
| `scripts/export_chat.py` | export per conversation to Markdown/CSV; handles zstd and sender mapping |
| `scripts/daily_export.py` | incremental scheduled export with a high-water mark and whitelist |
| `scripts/decrypt_dat.py` | decrypt `.dat` images (V1 / V2) |
| `scripts/media_archive.py` | archive images/video/voice by conversation and month |
| `scripts/export_biz.py` | export official-account articles |
| `scripts/activity_check.py` | detect whether WeChat is active in the foreground |
| `scripts/import_dbkey.py` | import externally obtained keys into `db_key.json` |
| `scripts/phase2*.py`, `phase3_verify3.py`, `find_image_key.py`, `hook_image_key3.py`, `wxam.py` | experimental: Frida capture, image-key scanning, memory page verification |
| `vendor/wcdb_key_tool_windows.py` | third-party key extractor (`Config.Cipher` scan) |

---

## Troubleshooting

**`no WeChat data directory found`**
`db_storage` only exists after 4.x has been logged in at least once and at least one chat window
has been opened. Also make sure you are looking at `Documents\xwechat_files`, not the legacy
`Documents\WeChat Files`.

**`found N databases, 0 keys`**
Is WeChat still running? `Config.Cipher` objects only exist inside a live process. Logged into a
different account? Multiple `wxid_*` directories can coexist.

**`HMAC verification failed`**
Key and database do not belong together. The most common cause is reusing an `all_keys.json`
from another machine — **keys are per-machine**; re-extract after switching machines.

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

- **Windows only.** macOS keeps the key elsewhere; not covered here.
- A WeChat update may change how `Config.Cipher` is laid out; re-analysis would be required.
- Group chats, official accounts and system messages have many `local_type` values and degrade to
  placeholders.
- Voice `.silk` needs an extra transcoding step to be playable.
- What you export is the raw database content, including other people's messages. See below.

---

## Safety

The tool only reads local files. What happens to the data afterwards is on you:

- **A decrypted `.db` is unencrypted SQLite** holding every conversation you ever had.
  Keep it off cloud drives and sync folders, and delete it when done.
- Exported Markdown is the same. Desensitize before sharing anything publicly.
- **Read, never write.** Auto-replying, bulk sending or session emulation sharply raises the risk
  of account restriction — that is not what this project is for.
- If the data includes third parties, you now hold power over them that they never granted.
  How you use it is your call.

---

## Credits

- [`TANGandXUE/wcdb-key-tool`](https://github.com/TANGandXUE/wcdb-key-tool) — the Windows 4.1+ `Config.Cipher` runtime scan
- [`sjzar/chatlog`](https://github.com/sjzar/chatlog) — earlier work on WeChat 4.x database structure
- SQLCipher documentation — page format and KDF parameters

## License

MIT — see `LICENSE`. Files under `vendor/` keep their own license.
