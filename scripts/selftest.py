# -*- coding: utf-8 -*-
"""
环境自检：不碰真实数据，只检查「能不能跑起来」。

    python scripts/selftest.py
    python scripts/selftest.py --verbose

退出码：0 = 可以继续，1 = 有致命项未通过。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

OK, WARN, FAIL = "[ OK ]", "[WARN]", "[FAIL]"

results: list[tuple[str, str, str, list[str]]] = []
_pending: list[str] = []


def note(line: str) -> None:
    """追加一条只在该项下显示的补充行（--verbose 时）。"""
    _pending.append(line)


def check(name: str, level: str, detail: str = "") -> None:
    results.append((level, name, detail, list(_pending)))
    _pending.clear()


def _wx_running() -> bool:
    try:
        import psutil

        return any(
            (p.info.get("name") or "").lower() in ("weixin.exe", "wechat.exe")
            for p in psutil.process_iter(["name"])
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        import subprocess

        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Weixin.exe"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
        return "Weixin.exe" in out
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true", help="打印更多细节")
    args = ap.parse_args()
    verbose = args.verbose

    print("=" * 62)
    print(" wechat-4x-export 环境自检")
    print("=" * 62)

    # ── 1. Python ──
    if sys.version_info >= (3, 8):
        check("Python 版本", OK, platform.python_version())
    else:
        check("Python 版本", FAIL, f"{platform.python_version()} — 需要 3.8+")

    # ── 2. 平台 ──
    if os.name == "nt":
        check("操作系统", OK, platform.platform())
    else:
        check("操作系统", FAIL, f"{platform.system()} — 本工具只支持 Windows")

    # ── 3. 依赖 ──
    try:
        from Crypto.Cipher import AES  # noqa: F401

        check("pycryptodome", OK, "AES 可用")
    except Exception as e:  # noqa: BLE001
        check("pycryptodome", FAIL, f"导入失败：{e} — pip install pycryptodome")

    try:
        import zstandard

        check("zstandard", OK, getattr(zstandard, "__version__", "?"))
    except Exception:  # noqa: BLE001
        check("zstandard", WARN, "未安装 — 压缩消息会退化成占位文本（pip install zstandard）")

    try:
        import frida  # noqa: F401

        check("frida", OK, "可用（phase2*/hook_image_key3 能跑）")
    except Exception:  # noqa: BLE001
        check("frida", WARN, "未安装 — 只有实验性脚本需要，主流程不用")

    # ── 4. 微信数据目录 ──
    wx = None
    try:
        import wx_paths as wx  # noqa: PLC0415
    except Exception as e:  # noqa: BLE001
        check("微信数据目录", FAIL, f"wx_paths 导入失败：{e}")

    if wx is not None:
        try:
            accounts = wx.discover_all()
            if not accounts:
                check(
                    "微信数据目录",
                    FAIL,
                    "未找到 xwechat_files/*/db_storage — 微信 4.x 需先登录并打开过聊天窗口；"
                    "或手动设置 WX_ACCOUNT_DIR",
                )
            else:
                acct = wx.active_account()
                if verbose:
                    for a in accounts:
                        mark = "  ← 活跃" if a == acct else ""
                        note(f"- {a.name}  {wx._db_mb(a):.1f} MB{mark}")
                check(
                    "微信数据目录",
                    OK,
                    f"发现 {len(accounts)} 个账号，活跃：{acct.name}"
                    f"（message_0.db {wx._db_mb(acct):.1f} MB）",
                )

                db_dir = acct / "db_storage"
                dbs = sorted(db_dir.rglob("*.db"))
                if dbs:
                    total = sum(d.stat().st_size for d in dbs) / 1024 / 1024
                    if verbose:
                        for d in dbs[:10]:
                            note(
                                f"- {d.relative_to(db_dir)}  "
                                f"{d.stat().st_size / 1024 / 1024:.1f} MB"
                            )
                        if len(dbs) > 10:
                            note(f"- …另有 {len(dbs) - 10} 个")
                    check("数据库文件", OK, f"{len(dbs)} 个，共 {total:.1f} MB")
                else:
                    check("数据库文件", FAIL, f"{db_dir} 下没有 .db 文件")

                running = _wx_running()
                check(
                    "微信运行状态",
                    OK if running else WARN,
                    "运行中，可提取密钥"
                    if running
                    else "未运行 — 提密钥要求微信已登录，登录后再执行 extract",
                )
        except wx.WeChatNotFound as e:
            check("微信数据目录", FAIL, str(e).splitlines()[0])
        except Exception as e:  # noqa: BLE001
            check("微信数据目录", FAIL, f"wx_paths 出错：{e}")

    # ── 5. 密钥文件 ──
    for name in ("all_keys.json", "db_key.json"):
        p = ROOT / name
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                n = len(data) if isinstance(data, (list, dict)) else "?"
                check(f"密钥文件 {name}", OK, f"{n} 条")
            except Exception as e:  # noqa: BLE001
                check(f"密钥文件 {name}", WARN, f"存在但解析失败：{e}")
        elif verbose:
            check(f"密钥文件 {name}", WARN, "不存在（extract 之后生成）")

    # ── 6. vendor ──
    v = ROOT / "vendor" / "wcdb_key_tool_windows.py"
    check(
        "vendor 密钥工具",
        OK if v.exists() else FAIL,
        "存在" if v.exists() else "缺失 — 重新 clone 仓库",
    )

    # ── 输出 ──
    print()
    for level, name, detail, extra in results:
        print(f"{level} {name}")
        if detail:
            print(f"       {detail}")
        for line in extra:
            print(f"       {line}")
    print()

    fails = sum(1 for r in results if r[0] == FAIL)
    warns = sum(1 for r in results if r[0] == WARN)
    ok = len(results) - fails - warns
    print(f"通过 {ok} / 警告 {warns} / 失败 {fails}")

    if fails:
        print("\n先解决 FAIL 项，再跑 decrypt_db.py。")
        return 1
    print(
        "\n环境就绪。下一步：\n"
        "  python vendor/wcdb_key_tool_windows.py extract --db-dir <db_storage 路径> --verbose"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
