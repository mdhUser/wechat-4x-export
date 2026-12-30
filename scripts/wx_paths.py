# -*- coding: utf-8 -*-
"""微信数据目录自动发现（微信 4.x / Windows & macOS）

微信 4.x 的数据根目录形如：

  macOS（沙盒容器）：
    ~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/
        └── wxid_xxxxxxxxxxxx_abcd/         ← 按账号分目录，可能有好几个
            ├── db_storage/                 ← 加密数据库在这
            │   ├── message/message_0.db
            │   ├── contact/contact.db
            │   └── ...
            └── msg/                        ← 附件（图片/视频/语音）在这

  Windows：
    %USERPROFILE%\\Documents\\xwechat_files\\
        ├── all_users\\
        ├── Backup\\
        └── wxid_xxxxxxxxxxxx_abcd\\
            ├── db_storage\\
            └── msg\\

不同账号（换登录号、重装过）会留下多个 `wxid_*` 目录。本模块挑
`message/message_0.db` 最大的那个，通常就是当前活跃账号。

优先级：
  1. 环境变量 WX_ACCOUNT_DIR（直接指定某个 wxid_* 目录）
  2. 环境变量 WX_DATA_ROOT（指定 xwechat_files 目录）
  3. 自动扫描当前平台的默认数据根目录

用法：

    from wx_paths import WX_DB_STORAGE, WX_MSG_ROOT

    # 也可以显式地、可控地拿：
    from wx_paths import active_account
    acct = active_account()          # 找不到会抛 WeChatNotFound（可捕获）

注意：本模块**不在 import 时做任何 I/O**。路径是第一次访问时才算的，
所以「微信没装」不会让 `import wx_paths` 直接爆炸，只会让你在真正用
到路径的时候拿到一个说得清楚的 `WeChatNotFound`。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = [
    "WX_ACCOUNT_DIR",
    "WX_DB_STORAGE",
    "WX_MSG_ROOT",
    "WeChatNotFound",
    "discover_all",
    "pick_active",
    "active_account",
]


class WeChatNotFound(RuntimeError):
    """找不到可用的微信数据目录。"""


def _candidate_roots() -> list[Path]:
    roots: list[Path] = []

    env_root = os.environ.get("WX_DATA_ROOT")
    if env_root:
        roots.append(Path(env_root).expanduser())

    home = Path(os.path.expanduser("~"))
    if sys.platform == "darwin":
        roots += [
            home
            / "Library"
            / "Containers"
            / "com.tencent.xinWeChat"
            / "Data"
            / "Documents"
            / "xwechat_files",
            home / "Documents" / "xwechat_files",
        ]
    elif os.name == "nt":
        roots += [
            home / "Documents" / "xwechat_files",
            home / "Documents" / "WeChat Files",
            Path("C:/Users")
            / os.environ.get("USERNAME", "")
            / "Documents"
            / "xwechat_files",
        ]
    else:
        roots += [
            home / "Documents" / "xwechat_files",
            home / "xwechat_files",
        ]
    return roots


def discover_all() -> list[Path]:
    """列出所有能找到的 wxid_* 账号目录（不判断哪个是活的）。"""
    accounts: list[Path] = []
    for root in _candidate_roots():
        try:
            if not root.is_dir():
                continue
            children = sorted(root.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if child.is_dir() and (child / "db_storage").is_dir():
                    accounts.append(child)
            except OSError:
                continue

    # 去重，保持顺序（仅 Windows 路径大小写不敏感）
    seen: set[str] = set()
    out: list[Path] = []
    for a in accounts:
        k = str(a).lower() if os.name == "nt" else str(a)
        if k not in seen:
            seen.add(k)
            out.append(a)
    return out


def _db_mb(account: Path) -> float:
    db = account / "db_storage" / "message" / "message_0.db"
    try:
        return db.stat().st_size / 1024 / 1024 if db.is_file() else 0.0
    except OSError:
        return 0.0


def pick_active(accounts: list[Path]) -> Path | None:
    """按 message_0.db 体积挑最大的那个账号目录；全空时返回第一个。"""
    if not accounts:
        return None
    best = max(accounts, key=_db_mb)
    return best if _db_mb(best) > 0 else accounts[0]


def active_account() -> Path:
    """返回当前活跃账号目录；找不到抛 WeChatNotFound。"""
    env = os.environ.get("WX_ACCOUNT_DIR")
    if env:
        p = Path(env).expanduser()
        if (p / "db_storage").is_dir():
            return p
        raise WeChatNotFound(
            f"WX_ACCOUNT_DIR 指向的目录里没有 db_storage：{p}"
        )

    accounts = discover_all()
    if not accounts:
        if sys.platform == "darwin":
            hint = (
                "  默认会找 ~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/wxid_*/db_storage\n"
                "  找不到就手动指定（zsh / bash）：\n"
                '    export WX_ACCOUNT_DIR="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/wxid_xxxxxxxx_abcd"\n'
            )
        elif os.name == "nt":
            hint = (
                "  默认会找 %USERPROFILE%\\Documents\\xwechat_files\\wxid_*\\db_storage\n"
                "  找不到就手动指定（PowerShell）：\n"
                '    $env:WX_ACCOUNT_DIR = "C:\\Users\\你\\Documents\\xwechat_files\\wxid_xxxxxxxx_abcd"\n'
            )
        else:
            hint = (
                "  找不到就手动指定：\n"
                '    export WX_ACCOUNT_DIR="/path/to/xwechat_files/wxid_xxxxxxxx_abcd"\n'
            )
        raise WeChatNotFound(
            "没找到微信数据目录。\n"
            + hint
            + "  注意：微信 4.x 必须先登录过一次、并打开过聊天窗口，db_storage 才会生成。"
        )
    picked = pick_active(accounts)
    assert picked is not None
    return picked


# ── 惰性属性：import 时不做 I/O ────────────────────────
_LAZY = {
    "WX_ACCOUNT_DIR": lambda: active_account(),
    "WX_DB_STORAGE": lambda: active_account() / "db_storage",
    "WX_MSG_ROOT": lambda: active_account() / "msg",
}
_cache: dict[str, Path] = {}


def __getattr__(name: str) -> Path:
    """PEP 562：`from wx_paths import WX_DB_STORAGE` 会走到这里。"""
    if name in _LAZY:
        if name not in _cache:
            _cache[name] = _LAZY[name]()
        return _cache[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(list(globals()) + list(_LAZY))


if __name__ == "__main__":
    try:
        acct = active_account()
    except WeChatNotFound as e:
        print(f"[wx_paths] {e}")
        raise SystemExit(1)

    print(f"账号目录 : {acct}")
    print(f"数据库   : {acct / 'db_storage'}")
    print(f"附件     : {acct / 'msg'}")

    accounts = discover_all()
    print(f"\n所有发现到的账号（{len(accounts)} 个）：")
    for a in accounts:
        mark = "  ← 当前使用" if a == acct else ""
        print(f"  {a.name:36s} message_0.db {_db_mb(a):8.1f} MB{mark}")
