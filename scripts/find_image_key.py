# -*- coding: utf-8 -*-
"""从微信进程内存提取图片 .dat 的 AES 密钥（V2 格式，支持 Windows & macOS）
原理（公开研究）：微信查看图片时，V2 图片 AES 密钥会临时加载到进程内存。
扫描进程可读内存，用每个候选密钥试解样本密文第一块（AES-128-ECB），
明文以图片魔数开头即为命中。全程只读内存，不 hook 不改代码。

用法（微信运行中，先随便点开 2-3 张聊天图片）：
  Windows（管理员终端）:
    python scripts/find_image_key.py
  macOS（需先 ad-hoc 重签名 WeChat.app 并重启）:
    sudo python3 scripts/find_image_key.py

密钥保存到 scripts/image_key.json（敏感，同 db_key.json 待遇：不入 git 不外传）
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import re
import subprocess
import sys

from Crypto.Cipher import AES

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

KEY_PATH = os.path.join(HERE, "image_key.json")

IMG_HEADS = (b"\xff\xd8\xff", b"\x89PNG", b"RIFF", b"GIF8", b"BM")
ASCII_KEY_RE = re.compile(rb"[\x20-\x7e]{16}(?:[\x20-\x7e]{16})?")

if sys.platform == "win32":
    import ctypes.wintypes as wt

    MEM_COMMIT = 0x1000
    PAGE_READWRITE = 0x04
    PAGE_WRITECOPY = 0x08
    PAGE_EXECUTE_READWRITE = 0x40
    PROCESS_VM_READ = 0x0010
    PROCESS_QUERY_INFORMATION = 0x0400

    class MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BaseAddress", ctypes.c_void_p),
            ("AllocationBase", ctypes.c_void_p),
            ("AllocationProtect", wt.DWORD),
            ("PartitionId", wt.WORD),
            ("RegionSize", ctypes.c_size_t),
            ("State", wt.DWORD),
            ("Protect", wt.DWORD),
            ("Type", wt.DWORD),
        ]

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD),
            ("cntUsage", wt.DWORD),
            ("th32ProcessID", wt.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wt.DWORD),
            ("cntThreads", wt.DWORD),
            ("th32ParentProcessID", wt.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wt.DWORD),
            ("szExeFile", ctypes.c_char * 260),
        ]

elif sys.platform == "darwin":
    KERN_SUCCESS = 0
    VM_REGION_BASIC_INFO_64 = 9
    VM_REGION_BASIC_INFO_COUNT_64 = 9
    VM_PROT_READ = 0x01
    VM_PROT_WRITE = 0x02

    class vm_region_basic_info_64(ctypes.Structure):
        _fields_ = [
            ("protection", ctypes.c_int32),
            ("max_protection", ctypes.c_int32),
            ("inheritance", ctypes.c_uint32),
            ("shared", ctypes.c_uint32),
            ("reserved", ctypes.c_uint32),
            ("offset", ctypes.c_uint64),
            ("behavior", ctypes.c_int32),
            ("user_wired_count", ctypes.c_uint16),
        ]


def _iter_attach_dirs():
    """返回所有候选账号下的 msg/attach 目录（优先当前活跃账号）。"""
    from wx_paths import active_account, discover_all

    dirs = []
    try:
        acct = active_account()
        dirs.append(str(acct / "msg" / "attach"))
    except Exception:
        pass
    for acct in discover_all():
        p = str(acct / "msg" / "attach")
        if p not in dirs:
            dirs.append(p)
    return [d for d in dirs if os.path.isdir(d)]


def find_sample():
    """取 3 个 V2 缩略图的 AES 段首块作样本（缩略图解密后必为标准 JPEG/PNG 头）。"""
    attach_dirs = _iter_attach_dirs()
    if not attach_dirs:
        print("找不到微信 msg/attach 目录，请检查 WX_ACCOUNT_DIR 或 wx_paths.py", flush=True)
        sys.exit(1)

    samples = []
    for attach in attach_dirs:
        for d2 in os.listdir(attach):
            p2 = os.path.join(attach, d2)
            if not os.path.isdir(p2):
                continue
            for d3 in os.listdir(p2):
                imgdir = os.path.join(p2, d3, "Img")
                if not os.path.isdir(imgdir):
                    continue
                for fn in os.listdir(imgdir):
                    if not fn.endswith("_t.dat"):
                        continue
                    p = os.path.join(imgdir, fn)
                    try:
                        with open(p, "rb") as f:
                            data = f.read(31)
                    except OSError:
                        continue
                    if len(data) == 31 and data[:6] == b"\x07\x08V2\x08\x07":
                        samples.append((data[15:31], p))
                        if len(samples) >= 3:
                            return samples
    if not samples:
        print("未找到 V2 格式缩略图样本", flush=True)
        sys.exit(1)
    return samples


def check_key(candidate, sample_cts):
    """单块 AES-128-ECB 解密，所有样本都必须命中强图片魔数（防短魔数假阳性）。"""
    try:
        cipher = AES.new(candidate, AES.MODE_ECB)
        for ct in sample_cts:
            plain = cipher.decrypt(ct)
            if plain[:3] == b"\xff\xd8\xff" and plain[3] in (0xE0, 0xE1, 0xDB, 0xC4, 0xFE):
                continue  # JPEG SOI + 常见标记
            if plain[:8] == b"\x89PNG\r\n\x1a\n":
                continue  # PNG 完整魔数
            return False
    except Exception:
        return False
    return True


def iter_key_candidates(data):
    """从内存块提取 16/32 字节可打印 ASCII 候选密钥。"""
    for m in ASCII_KEY_RE.finditer(data):
        s = m.group()
        if len(s) == 16:
            yield s
        else:
            yield s[:16]
            yield s[16:32]


def _save_hit(hexkey, sample_path):
    print(f"✅ 命中！AES 密钥: {hexkey}", flush=True)
    with open(KEY_PATH, "w", encoding="utf-8") as f:
        json.dump(
            {"key_hex": hexkey, "sample": os.path.basename(sample_path)},
            f,
            indent=2,
        )
    if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0:
        uid_s, gid_s = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
        if uid_s and gid_s:
            try:
                os.chown(KEY_PATH, int(uid_s), int(gid_s))
            except OSError:
                pass
    print(f"已保存 → {KEY_PATH}", flush=True)


def _scan_windows(samples):
    sample_cts = [ct for ct, _ in samples]
    procn = ("Weixin.exe", "WeChat.exe")
    k32 = ctypes.windll.kernel32
    pid = None
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    entry = PROCESSENTRY32()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
    if k32.Process32First(snap, ctypes.byref(entry)):
        while True:
            name = entry.szExeFile.decode("gbk", "ignore")
            if name.lower() in (p.lower() for p in procn):
                pid = entry.th32ProcessID
                break
            if not k32.Process32Next(snap, ctypes.byref(entry)):
                break
    k32.CloseHandle(snap)
    if not pid:
        print("微信未运行。请启动微信并点开 2-3 张聊天图片后重试", flush=True)
        sys.exit(1)
    print(f"微信进程 PID={pid}", flush=True)

    h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
    if not h:
        print("打开进程失败：请以管理员身份运行（权限不足）", flush=True)
        sys.exit(1)

    k32.VirtualQueryEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(MEMORY_BASIC_INFORMATION),
        ctypes.c_size_t,
    ]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.ReadProcessMemory.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    mbi = MEMORY_BASIC_INFORMATION()
    addr = 0
    tried = 0
    try:
        while k32.VirtualQueryEx(
            h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)
        ):
            base = mbi.BaseAddress or 0
            addr = base + mbi.RegionSize
            if mbi.State != MEM_COMMIT:
                continue
            if mbi.Protect not in (
                PAGE_READWRITE,
                PAGE_WRITECOPY,
                PAGE_EXECUTE_READWRITE,
            ):
                continue
            if mbi.RegionSize > 512 * 1024 * 1024:
                continue
            buf = ctypes.create_string_buffer(mbi.RegionSize)
            read = ctypes.c_size_t()
            if not k32.ReadProcessMemory(
                h, ctypes.c_void_p(base), buf, mbi.RegionSize, ctypes.byref(read)
            ):
                continue
            for cand in iter_key_candidates(buf.raw[: read.value]):
                tried += 1
                if tried % 100000 == 0:
                    print(f"  已尝试 {tried} 个候选…", flush=True)
                if check_key(cand, sample_cts):
                    _save_hit(cand.hex(), samples[0][1])
                    return
    finally:
        k32.CloseHandle(h)

    print(f"字符串扫描未命中（已试 {tried} 个候选）。", flush=True)
    print("请确认：1) 管理员运行 2) 微信里点开过几张图片再试", flush=True)
    sys.exit(1)


def _macos_libsystem():
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    lib.mach_task_self.argtypes = []
    lib.mach_task_self.restype = ctypes.c_uint32
    lib.task_for_pid.argtypes = [
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    lib.task_for_pid.restype = ctypes.c_int
    lib.mach_vm_region.argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.c_int,
        ctypes.POINTER(vm_region_basic_info_64),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    lib.mach_vm_region.restype = ctypes.c_int
    lib.mach_vm_read_overwrite.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_uint64),
    ]
    lib.mach_vm_read_overwrite.restype = ctypes.c_int
    return lib


def _macos_find_pids():
    try:
        r = subprocess.run(["pgrep", "-x", "WeChat"], capture_output=True, text=True)
        return [int(p) for p in r.stdout.split() if p.strip().isdigit()]
    except (FileNotFoundError, ValueError):
        return []


def _macos_enum_rw_regions(lib, task):
    regions = []
    address = ctypes.c_uint64(0)
    size = ctypes.c_uint64(0)
    info = vm_region_basic_info_64()
    info_count = ctypes.c_uint32(VM_REGION_BASIC_INFO_COUNT_64)
    object_name = ctypes.c_uint32(0)

    while True:
        info_count.value = VM_REGION_BASIC_INFO_COUNT_64
        kr = lib.mach_vm_region(
            ctypes.c_uint32(task),
            ctypes.byref(address),
            ctypes.byref(size),
            ctypes.c_int(VM_REGION_BASIC_INFO_64),
            ctypes.byref(info),
            ctypes.byref(info_count),
            ctypes.byref(object_name),
        )
        if kr != KERN_SUCCESS:
            break
        reg_size = size.value
        if (
            (info.protection & VM_PROT_READ)
            and (info.protection & VM_PROT_WRITE)
            and 0 < reg_size <= 512 * 1024 * 1024
        ):
            regions.append((address.value, reg_size))
        next_addr = address.value + reg_size
        if next_addr <= address.value:
            break
        address.value = next_addr
    return regions


def _scan_macos(samples):
    sample_cts = [ct for ct, _ in samples]
    pids = _macos_find_pids()
    if not pids:
        print("微信未运行。请启动微信并点开 2-3 张聊天图片后重试", flush=True)
        sys.exit(1)
    print(f"微信进程 PID={pids}", flush=True)

    lib = _macos_libsystem()
    self_task = lib.mach_task_self()
    chunk_sz = 4 * 1024 * 1024
    overlap = 64
    buf = ctypes.create_string_buffer(chunk_sz)
    buf_addr = ctypes.addressof(buf)
    tried = 0
    task_ok = 0

    for pid in pids:
        task = ctypes.c_uint32(0)
        kr = lib.task_for_pid(self_task, ctypes.c_int(pid), ctypes.byref(task))
        if kr != KERN_SUCCESS:
            print(
                f"[WARN] task_for_pid 失败 (PID={pid}, kr={kr})："
                "请确认使用 sudo 运行，并已对 /Applications/WeChat.app 执行 ad-hoc 重签名并重启微信",
                flush=True,
            )
            continue
        task_ok += 1
        regions = _macos_enum_rw_regions(lib, task.value)
        print(f"PID={pid} 可读写区域 {len(regions)} 个，开始扫描…", flush=True)

        for base, reg_size in regions:
            offset = 0
            while offset < reg_size:
                to_read = min(chunk_sz, reg_size - offset)
                out_size = ctypes.c_uint64(0)
                kr = lib.mach_vm_read_overwrite(
                    task.value,
                    ctypes.c_uint64(base + offset),
                    ctypes.c_uint64(to_read),
                    ctypes.c_uint64(buf_addr),
                    ctypes.byref(out_size),
                )
                if kr != KERN_SUCCESS or out_size.value == 0:
                    break
                data = buf.raw[: out_size.value]
                for cand in iter_key_candidates(data):
                    tried += 1
                    if tried % 100000 == 0:
                        print(f"  已尝试 {tried} 个候选…", flush=True)
                    if check_key(cand, sample_cts):
                        _save_hit(cand.hex(), samples[0][1])
                        return
                if out_size.value < to_read:
                    break
                offset += max(1, to_read - overlap)

    if task_ok == 0:
        print(
            "无法读取任何微信进程内存。请先执行：\n"
            "  sudo codesign --force --deep --sign - /Applications/WeChat.app\n"
            "重启微信并在聊天中点开 2-3 张图片后，再用 sudo python3 scripts/find_image_key.py 重试",
            flush=True,
        )
        sys.exit(1)

    print(f"字符串扫描未命中（已试 {tried} 个候选）。", flush=True)
    print("请确认：1) sudo 运行 2) 微信里点开过几张图片再试", flush=True)
    sys.exit(1)


def main():
    samples = find_sample()
    print(f"样本: {len(samples)} 个缩略图", flush=True)
    for _, p in samples:
        print(f"  {p}", flush=True)

    if sys.platform == "win32":
        _scan_windows(samples)
    elif sys.platform == "darwin":
        _scan_macos(samples)
    else:
        print(f"当前平台 {sys.platform} 暂不支持进程内存扫描", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
