# -*- coding: utf-8 -*-
"""把抓到的密钥导入为 db_key.json（三种来源自动识别）

用法（在仓库根目录或 scripts/ 目录下跑）：
    python3 scripts/import_dbkey.py all_keys.json                           # wcdb-key-tool 输出的 all_keys.json
    python3 scripts/import_dbkey.py ~/.wcdb-key-tool/wechat-passphrase.json # macOS wcdb-key-tool 保存的 passphrase
    python3 scripts/import_dbkey.py <64位hex密钥>                            # 原始 64 位 hex master key / passphrase
    python3 scripts/import_dbkey.py <输入> --out <自定义输出路径>

导入后建议验证：
    python3 scripts/decrypt_db.py --count
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX32 = re.compile(r"[0-9a-f]{32}")


def import_json_file(path, out):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        sys.exit(f"[!] 不支持的 JSON 格式：{path}")

    # 格式 2：wechat-passphrase.json ({"passphrase": "<64hex>"}) 或 {"key_hex": "<64hex>"}
    for field, label in (("passphrase", "passphrase"), ("key_hex", "key_hex")):
        if field in d and isinstance(d[field], str):
            h = d[field].strip().lower()
            if HEX64.fullmatch(h):
                with open(out, "w", encoding="utf-8") as f:
                    json.dump({"key_hex": h}, f, indent=2)
                print(f"[OK] 已写入 {out}")
                print(f"     key_hex 模式：{label}（来源：{os.path.basename(path)}）")
                return
            sys.exit(f"[!] {path} 里的 {field} 不是 64 位十六进制密钥（32 字节）")

    # 格式 1：wcdb-key-tool 的 all_keys.json ({rel: {"enc_key": ..., "salt": ...}})
    enc_map = {}
    for rel, info in d.items():
        if not isinstance(info, dict):
            continue
        enc = str(info.get("enc_key", "")).strip().lower()
        salt = str(info.get("salt", "")).strip().lower()
        if HEX64.fullmatch(enc) and HEX32.fullmatch(salt):
            enc_map[salt] = enc
    if not enc_map:
        sys.exit(
            "[!] 这个 json 里没解析出任何有效条目"
            "（支持 all_keys.json 或 wechat-passphrase.json）"
        )
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"enc_keys": enc_map}, f, indent=2)
    print(f"[OK] 已写入 {out}")
    print(f"     enc_keys 模式：{len(enc_map)} 个库的密钥（来源：{os.path.basename(path)}）")


def import_hex(hex_str, out):
    h = hex_str.strip().strip('"').strip("'").lower()
    if not HEX64.fullmatch(h):
        sys.exit(f"[!] 不是 64 位十六进制密钥（32 字节）：{hex_str[:24]}...")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"key_hex": h}, f, indent=2)
    print(f"[OK] 已写入 {out}")
    print("     key_hex 模式：64 位 hex master key / passphrase")


def main():
    ap = argparse.ArgumentParser(description="把抓到的密钥导入为 db_key.json")
    ap.add_argument(
        "input",
        help="all_keys.json / wechat-passphrase.json 路径，或 64 位十六进制密钥",
    )
    ap.add_argument("--out", default=os.path.join(HERE, "db_key.json"))
    args = ap.parse_args()
    expanded = os.path.expanduser(args.input)
    if os.path.isfile(expanded):
        import_json_file(expanded, args.out)
    else:
        import_hex(args.input, args.out)
    py = "python3" if sys.platform == "darwin" else "python"
    print(f"下一步：{py} scripts/decrypt_db.py --count   （通过 = 密钥有效）")
    print("[!] db_key.json 是敏感文件，不要外传、不要入 git")


if __name__ == "__main__":
    main()
