# -*- coding: utf-8 -*-
"""
环境自检：不碰真实数据，只检查「能不能跑起来」。

    python3 scripts/selftest.py
    python3 scripts/selftest.py --verbose

退出码：0 = 可以继续，1 = 有致命项未通过。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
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

        targets = ("wechat", "weixin.exe", "wechat.exe")
        return any(
            (p.info.get("name") or "").lower() in targets
            for p in psutil.process_iter(["name"])
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        if sys.platform == "darwin":
            r = subprocess.run(
                ["pgrep", "-x", "WeChat"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            return r.returncode == 0 and bool(r.stdout.strip())
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Weixin.exe"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            return "Weixin.exe" in out
    except Exception:  # noqa: BLE001
        return False
    return False


def _has_db_key() -> bool:
    return (ROOT / "scripts" / "db_key.json").is_file() or (
        ROOT / "db_key.json"
    ).is_file()


def _check_macos_codesign(verbose: bool) -> None:
    app = Path("/Applications/WeChat.app")
    if not app.exists():
        check("微信应用签名", WARN, "未找到 /Applications/WeChat.app（如安装在其它路径可忽略）")
        return
    try:
        r = subprocess.run(
            ["codesign", "-dv", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        out = (r.stderr or "") + "\n" + (r.stdout or "")
    except Exception as e:  # noqa: BLE001
        check("微信应用签名", WARN, f"codesign 检查失败：{e}")
        return

    if verbose:
        for line in out.splitlines():
            if any(k in line for k in ("Signature=", "CodeDirectory", "Identifier=")):
                note(f"- {line.strip()}")

    has_adhoc = "Signature=adhoc" in out or "(adhoc)" in out
    has_runtime = (
        "0x10000" in out
        or "(runtime)" in out
        or ",runtime" in out
        or "(runtime," in out
    )

    if has_adhoc and not has_runtime:
        check("微信应用签名", OK, "已 ad-hoc 重签名（无 Hardened Runtime），可提取密钥")
    elif has_runtime:
        if _has_db_key():
            check(
                "微信应用签名",
                OK,
                "官方签名（Hardened Runtime），已有 db_key.json，离线解密不受影响",
            )
        else:
            check(
                "微信应用签名",
                WARN,
                "检测到 Hardened Runtime — 首次提取密钥前需先 ad-hoc 重签名："
                "sudo codesign --force --deep --sign - /Applications/WeChat.app 并重启微信",
            )
    else:
        check("微信应用签名", OK, "未检测到 Hardened Runtime")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true", help="打印更多细节")
    args = ap.parse_args()
    verbose = args.verbose

    is_mac = sys.platform == "darwin"
    is_win = os.name == "nt"

    print("=" * 62)
    print(" wechat-4x-export 环境自检")
    print("=" * 62)

    # ── 1. Python ──
    if sys.version_info >= (3, 8):
        check("Python 版本", OK, platform.python_version())
    else:
        check("Python 版本", FAIL, f"{platform.python_version()} — 需要 3.8+")

    # ── 2. 平台 ──
    if is_win or is_mac:
        check("操作系统", OK, platform.platform())
    else:
        check("操作系统", FAIL, f"{platform.system()} — 本工具仅支持 Windows / macOS")

    # ── 3. 依赖 ──
    try:
        from Crypto.Cipher import AES  # noqa: F401

        check("pycryptodome", OK, "AES 可用")
    except Exception as e:  # noqa: BLE001
        check("pycryptodome", FAIL, f"导入失败：{e} — pip install pycryptodome")

    try:
        import zstandard

        check("zstandard", OK, getattr(zstandard, "__version__", "?"))
    except Exception as e:  # noqa: BLE001
        check("zstandard", WARN, "未安装 — 压缩消息会退化成占位文本（pip install zstandard）")

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        check("ffmpeg", OK, ffmpeg_bin)
    else:
        check("ffmpeg", WARN, "未安装 — 仅 wxam.py 转码 WXGF 原图需要（可选）")

    if is_mac:
        lldb_bin = shutil.which("lldb")
        if lldb_bin:
            check("lldb", OK, lldb_bin)
        else:
            check(
                "lldb",
                WARN,
                "未安装 — 微信 4.1+/4.2+ 首次抓 passphrase 需要：xcode-select --install",
            )
        _check_macos_codesign(verbose)
    else:
        try:
            import frida  # noqa: F401

            check("frida", OK, "可用（phase2*/hook_image_key3 能跑）")
        except Exception as e:  # noqa: BLE001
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
    key_candidates = [
        ("all_keys.json", ROOT / "all_keys.json"),
        ("scripts/db_key.json", ROOT / "scripts" / "db_key.json"),
    ]
    if (ROOT / "db_key.json").exists():
        key_candidates.append(("db_key.json", ROOT / "db_key.json"))
    for label, p in key_candidates:
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                n = len(data) if isinstance(data, (list, dict)) else "?"
                check(f"密钥文件 {label}", OK, f"{n} 条")
            except Exception as e:  # noqa: BLE001
                check(f"密钥文件 {label}", WARN, f"存在但解析失败：{e}")
        elif verbose:
            check(f"密钥文件 {label}", WARN, "不存在（extract / import_dbkey 之后生成）")

    # ── 6. vendor ──
    if is_mac:
        v_mac = ROOT / "vendor" / "wcdb_key_tool_macos.py"
        v_leg = ROOT / "vendor" / "wcdb_legacy_scan.py"
        missing = [p.name for p in (v_mac, v_leg) if not p.exists()]
        check(
            "vendor 密钥工具",
            OK if not missing else FAIL,
            "存在（wcdb_key_tool_macos.py + wcdb_legacy_scan.py）"
            if not missing
            else f"缺失 {', '.join(missing)} — 重新 clone 仓库",
        )
    else:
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
    if is_mac:
        print(
            "\n环境就绪。下一步：\n"
            "  # 微信 4.1+/4.2+（首次会等你在微信里退出再重新登录一次）\n"
            "  sudo python3 vendor/wcdb_key_tool_macos.py extract --verbose\n"
            "  # 微信 4.0.x（仅扫描内存，无需重新登录）\n"
            "  sudo python3 vendor/wcdb_key_tool_macos.py extract --legacy-only --verbose"
        )
    else:
        print(
            "\n环境就绪。下一步：\n"
            "  python vendor/wcdb_key_tool_windows.py extract --db-dir <db_storage 路径> --verbose"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
