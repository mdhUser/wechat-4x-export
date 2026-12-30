# -*- coding: utf-8 -*-
"""微信聊天记录导出：解密 message_0.db → 按会话导出 Markdown

用法:
    # 先看有哪些会话（名字 + 条数），挑出你要的
    python export_chat.py --list

    # 只导出一个会话（wxid / 备注 / 昵称都认）
    python export_chat.py --talker 张三 --out export

    # 导出多个
    python export_chat.py --talker 张三 --talker 李四

    # 按时间增量
    python export_chat.py --talker 张三 --since 2026-01-01

    # 不指定 db 时自动定位当前活跃账号的 message_0.db
    python export_chat.py --talker 张三

输出: <out>/<会话名>_<hash前8位>.md
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decrypt_db import decrypt_db, load_master

HERE = os.path.dirname(os.path.abspath(__file__))


def try_decode(b):
    if b is None:
        return None
    if isinstance(b, str):
        return b
    for enc in ("utf-8", "gbk"):
        try:
            s = b.decode(enc)
            # 只接受可读文本（过滤 protobuf/压缩二进制）
            printable = sum(1 for ch in s if ch.isprintable() or ch in "\n\r\t")
            if printable / max(len(s), 1) > 0.9:
                return s
        except Exception:
            continue
    return None


def load_name_map(contact_data):
    """解密后的 contact 字节流 → {username: 显示名}
    显示名规则：备注 remark 优先，其次昵称 nick_name（群聊的群名也在 nick_name）"""
    tmp = os.path.join(HERE, "_tmp_contact_map.db")
    with open(tmp, "wb") as f:
        f.write(contact_data)
    con = sqlite3.connect(tmp)
    name_map = {}
    try:
        cur = con.cursor()
        cur.execute("SELECT username, remark, nick_name FROM contact")
        for u, r, n in cur.fetchall():
            if not u:
                continue
            disp = try_decode(r) or try_decode(n)
            if disp and disp.strip():
                name_map[u] = disp.strip()
        return name_map
    finally:
        con.close()
        try:
            os.remove(tmp)
        except OSError:
            pass


def decode_message_content(mc, compress_type=0):
    """解码单条消息正文（支持 WCDB_CT_message_content == 4 的 zstd 压缩）。"""
    if mc is None:
        return None
    if isinstance(mc, (bytes, bytearray, memoryview)):
        raw = bytes(mc)
        if compress_type == 4 or raw[:4] == b"\x28\xb5\x2f\xfd":
            try:
                import zstandard as zstd
                raw = zstd.ZstdDecompressor().decompress(
                    raw, max_output_size=4 << 20
                )
            except Exception:
                return None
        return try_decode(raw)
    return try_decode(mc)


def sanitize_name(s):
    """清理文件名中的非法字符"""
    for ch in '<>:"/\\|?*':
        s = s.replace(ch, "_")
    return s


def norm_name(s):
    """群名归一化匹配：只留汉字/字母/数字（去 emoji、符号、空白）
    两边用同一函数归一化后再比对，emoji 变体差异不影响匹配"""
    return "".join(ch for ch in s
                   if ch.isalnum() or "一" <= ch <= "鿿")


def export_decrypted(data, out_dir, name_map=None, since_ts=None,
                     only_names=None, match=None, prune=False):
    """解密后的 message_0 字节流 → 按会话导出 Markdown，返回 (会话数, 消息数)

    name_map : {username: 显示名}，缺省时文件名用原始 ID
    since_ts : 只导出 create_time > since_ts 的消息（增量模式），None = 全量
    only_names: 白名单（显示名，归一化匹配），非 None 时只导出名单内会话
    match    : 更通用的过滤器 callback(raw_username, display_name) -> bool
    prune    : 删除输出目录里本工具生成的旧 .md（默认不删，避免误伤）
    """
    os.makedirs(out_dir, exist_ok=True)
    if prune:
        for old in os.listdir(out_dir):
            if old.endswith(".md"):
                try:
                    os.remove(os.path.join(out_dir, old))
                except OSError:
                    pass
    wanted = {norm_name(n) for n in (only_names or [])}
    tmp = os.path.join(HERE, "_tmp_export.db")
    with open(tmp, "wb") as f:
        f.write(data)
    con = sqlite3.connect(tmp)
    try:
        cur = con.cursor()

        # Name2Id：用户名列表（列名动态读）
        cur.execute("SELECT * FROM Name2Id LIMIT 1")
        cols = [d[0] for d in cur.description]
        usernames = []
        if "UsrName" in cols:
            cur.execute("SELECT UsrName FROM Name2Id")
            usernames = [r[0] for r in cur.fetchall() if r[0]]
        elif cols:
            cur.execute(f"SELECT {cols[0]} FROM Name2Id")
            usernames = [r[0] for r in cur.fetchall()
                         if isinstance(r[0], str) and r[0]]

        # md5(username) → Msg_<md5> 映射
        name_by_hash = {}
        for u in usernames:
            h = hashlib.md5(u.encode("utf-8")).hexdigest()
            name_by_hash[h] = u

        cur.execute("SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name LIKE 'Msg_%'")
        tables = [r[0] for r in cur.fetchall()]

        total_msgs = 0
        exported = 0
        for t in tables:
            h = t[4:]
            raw = name_by_hash.get(h)
            if raw:
                sname = (name_map or {}).get(raw, raw)
            else:
                sname = "(未知会话)"
            if only_names is not None and norm_name(sname) not in wanted:
                continue
            if match is not None and not match(raw, sname):
                continue
            cur.execute(f'PRAGMA table_info("{t}")')
            tcols = {r[1] for r in cur.fetchall()}
            has_ct = "WCDB_CT_message_content" in tcols
            sel = (
                "local_id, create_time, message_content, WCDB_CT_message_content"
                if has_ct
                else "local_id, create_time, message_content, 0"
            )
            if since_ts:
                cur.execute(f'SELECT {sel} '
                            f'FROM "{t}" WHERE create_time > ? ORDER BY local_id',
                            (since_ts,))
            else:
                cur.execute(f'SELECT {sel} '
                            f'FROM "{t}" ORDER BY local_id')
            rows = cur.fetchall()
            if not rows:
                continue
            lines = []
            msgs = 0
            for lid, ctime, mc, ct in rows:
                text = decode_message_content(mc, ct or 0)
                if text is None:
                    continue
                ts = time.strftime("%Y-%m-%d %H:%M",
                                   time.localtime(ctime)) if ctime else "?"
                lines.append(f"[{ts}] {text.strip()}")
                msgs += 1
            if not lines:
                continue
            safe = sanitize_name(sname)
            fname = f"{safe}_{h[:8]}.md"
            with open(os.path.join(out_dir, fname), "w",
                      encoding="utf-8") as f:
                f.write(f"# 会话: {sname} ({h[:8]}…)\n\n")
                scope = (
                    f"自 {time.strftime('%Y-%m-%d', time.localtime(since_ts))} 起"
                    if since_ts
                    else "全量"
                )
                f.write(f"> 消息数: {msgs}（可读文本，{scope}）\n\n")
                f.write("\n".join(lines) + "\n")
            exported += 1
            total_msgs += msgs
        return exported, total_msgs
    finally:
        con.close()
        try:
            os.remove(tmp)
        except OSError:
            pass


def _grab_xml_cdata(text, tag):
    """从公众号推送 XML 里提取 <tag><![CDATA[xxx]]></tag> 或 <tag>xxx</tag>"""
    m = re.search(rf"<{tag}>\s*<!\[CDATA\[([\s\S]*?)\]\]>\s*</{tag}>", text)
    if m:
        return m.group(1).strip()
    m = re.search(rf"<{tag}>\s*([\s\S]*?)\s*</{tag}>", text)
    return m.group(1).strip() if m else ""


def _extract_biz(mc):
    """biz 消息体 → {"title", "des", "url"} 或 None
    message_content 是 zstd 压缩的公众号推送 XML（2026-09-08 实测直解成功）"""
    if mc is None:
        return None
    text = try_decode(mc)
    if text is None:
        try:
            import zstandard as zstd
            raw = zstd.ZstdDecompressor().decompress(
                bytes(mc), max_output_size=4 << 20)
            text = raw.decode("utf-8", "ignore")
        except Exception:
            return None
    title = _grab_xml_cdata(text, "title")
    des = _grab_xml_cdata(text, "des")
    url = _grab_xml_cdata(text, "url")
    if not title and not url:
        return None
    return {"title": title, "des": des,
            "url": url if url.startswith("http") else ""}


def export_biz_decrypted(data, out_dir, name_map=None, since_ts=None,
                         whitelist=None):
    """解密后的 biz_message_0 字节流 → 订阅号推送清单
    产出：out_dir/公众号_<名>_<hash8>.md + out_dir/biz_articles.json（结构化）
    whitelist: {归一化名: 类别}，非 None 时只导出名单内公众号，
               命中推送在 json 里带 category 字段（信息活动类/知识价值类）
    返回 (公众号数, 推送数)"""
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(HERE, "_tmp_biz.db")
    with open(tmp, "wb") as f:
        f.write(data)
    con = sqlite3.connect(tmp)
    articles = []
    per_acc = {}
    try:
        cur = con.cursor()
        cur.execute("SELECT * FROM Name2Id LIMIT 1")
        cols = [d[0] for d in cur.description]
        if "user_name" in cols:
            cur.execute("SELECT user_name FROM Name2Id")
        else:
            cur.execute(f"SELECT {cols[0]} FROM Name2Id")
        users = [r[0] for r in cur.fetchall() if r[0]]

        name_by_hash = {}
        for u in users:
            if isinstance(u, bytes):
                u = u.decode("utf-8", "ignore")
            h = hashlib.md5(u.encode()).hexdigest()
            name_by_hash[h] = u

        cur.execute("SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name LIKE 'Msg_%'")
        tables = [r[0] for r in cur.fetchall()]

        for t in tables:
            h = t[4:]
            gh = name_by_hash.get(h)
            sname = (name_map or {}).get(gh, gh or "(未知公众号)")
            if whitelist is not None:
                cat = whitelist.get(norm_name(sname))
                if cat is None:
                    continue
            else:
                cat = None
            if since_ts:
                cur.execute(f'SELECT create_time, message_content '
                            f'FROM "{t}" WHERE create_time > ? ORDER BY local_id',
                            (since_ts,))
            else:
                cur.execute(f'SELECT create_time, message_content '
                            f'FROM "{t}" ORDER BY local_id')
            for ctime, mc in cur.fetchall():
                info = _extract_biz(mc)
                if info is None:
                    continue
                info["gh"] = gh
                info["name"] = sname
                info["time"] = ctime
                info["category"] = cat
                articles.append(info)
                per_acc.setdefault(sname, []).append(info)

        for sname, lst in per_acc.items():
            safe = sanitize_name(sname)
            h = name_by_hash.get(None, "")
            lines = [f"# 公众号: {sname}",
                     f"> 推送数: {len(lst)}（带链接 {sum(1 for a in lst if a['url'])} 篇）",
                     ""]
            for a in lst:
                ts = time.strftime("%Y-%m-%d %H:%M",
                                   time.localtime(a["time"])) if a["time"] else "?"
                lines.append(f"[{ts}] {a['title']}")
                if a["url"]:
                    lines.append(f"  {a['url']}")
                if a["des"]:
                    lines.append(f"  → {a['des'][:150]}")
            with open(os.path.join(out_dir, f"公众号_{safe}.md"), "w",
                      encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

        with open(os.path.join(out_dir, "biz_articles.json"), "w",
                  encoding="utf-8") as f:
            json.dump(articles, f, ensure_ascii=False, indent=1)
        return len(per_acc), len(articles)
    finally:
        con.close()
        try:
            os.remove(tmp)
        except OSError:
            pass


def _locate_defaults():
    """自动定位 (message_0.db, contact.db)；失败直接退出并给出办法。"""
    try:
        from wx_paths import WX_DB_STORAGE

        msg = WX_DB_STORAGE / "message" / "message_0.db"
        contact = WX_DB_STORAGE / "contact" / "contact.db"
        return msg, (contact if contact.is_file() else None)
    except Exception as e:  # noqa: BLE001
        sys.exit(
            f"[!] 无法自动定位微信目录：{e}\n"
            "    可以直接把 message_0.db 路径作为第一个参数传进来。"
        )


def _contact_map(contact_path, master):
    """contact.db → {wxid: 备注或昵称}；失败返回空字典（退化成用原始 ID）。"""
    if not contact_path or not os.path.isfile(str(contact_path)):
        return {}
    try:
        data = decrypt_db(str(contact_path), master, verify_mac=False)
        if not data:
            return {}
        return load_name_map(data)
    except Exception as e:  # noqa: BLE001
        print(f"[!] 读取备注失败，将使用原始 ID：{e}", file=sys.stderr)
        return {}


def _sessions(data, name_map=None):
    """列出所有有消息的会话：[(raw, display, table, count, first_ts, last_ts)]"""
    tmp = os.path.join(HERE, "_tmp_list.db")
    with open(tmp, "wb") as f:
        f.write(data)
    rows = []
    try:
        con = sqlite3.connect(tmp)
        try:
            cur = con.cursor()
            cur.execute("SELECT * FROM Name2Id LIMIT 1")
            cols = [d[0] for d in cur.description]
            col = "UsrName" if "UsrName" in cols else (cols[0] if cols else None)
            users = {}
            if col:
                cur.execute(f'SELECT "{col}" FROM Name2Id')
                for (u,) in cur.fetchall():
                    u = try_decode(u)
                    if isinstance(u, str) and u:
                        users[hashlib.md5(u.encode("utf-8")).hexdigest()] = u

            cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
            )
            for (t,) in cur.fetchall():
                h = t[4:]
                if len(h) != 32:  # 跳过 Msg_<md5>_TYPE_SEQ 等索引表
                    continue
                raw = users.get(h)
                if not raw:
                    continue
                try:
                    cur.execute(
                        f'SELECT COUNT(*), MIN(create_time), MAX(create_time) FROM "{t}"'
                    )
                    n, t0, t1 = cur.fetchone()
                except sqlite3.Error:
                    continue
                if not n:
                    continue
                rows.append(
                    (raw, (name_map or {}).get(raw, raw), t, n, t0, t1)
                )
        finally:
            con.close()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    rows.sort(key=lambda r: -r[3])
    return rows


def _fmt_range(t0, t1):
    if not t0 or not t1:
        return ""
    return (
        f"{time.strftime('%Y-%m-%d', time.localtime(t0))} ~ "
        f"{time.strftime('%Y-%m-%d', time.localtime(t1))}"
    )


def main():
    ap = argparse.ArgumentParser(
        description="导出微信 4.x 聊天记录为 Markdown",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python export_chat.py --list\n"
            "  python export_chat.py --talker 张三 --out export\n"
            "  python export_chat.py --talker 张三 --since 2026-01-01\n"
        ),
    )
    ap.add_argument("db", nargs="?", help="加密的 message_0.db；缺省自动定位")
    ap.add_argument("--out", help="输出目录（默认 export/<今天>）")
    ap.add_argument(
        "--talker",
        action="append",
        default=[],
        metavar="名字",
        help="只导出这些会话：wxid / 备注 / 昵称，可重复指定",
    )
    ap.add_argument("--since", metavar="YYYY-MM-DD", help="只导出该日期之后的消息")
    ap.add_argument("--list", action="store_true", help="只列出会话与条数，不导出")
    ap.add_argument("--contact-db", help="contact.db 路径（用于把 wxid 换成备注名）")
    ap.add_argument("--key", help="db_key.json 路径（默认与本脚本同目录）")
    ap.add_argument("--prune", action="store_true", help="导出前删除输出目录里旧的 .md")
    args = ap.parse_args()

    db, auto_contact = (args.db, None)
    contact = args.contact_db
    if not db:
        db, auto_contact = _locate_defaults()
        print(f"自动定位 message_0.db：{db}")
    contact = contact or auto_contact
    if not os.path.isfile(str(db)):
        sys.exit(f"[!] 找不到数据库：{db}")

    master = load_master(args.key or os.path.join(HERE, "db_key.json"))
    print("解密 message_0.db …", flush=True)
    data = decrypt_db(str(db), master, verify_mac=False)
    if not data:
        sys.exit(
            "[!] 解密失败：密钥与这个库不匹配（HMAC 校验没过）。\n"
            "    重新跑 extract，确认 all_keys.json 来自本机。"
        )

    name_map = _contact_map(contact, master)
    if name_map:
        print(f"已加载 {len(name_map)} 条联系人备注")

    if args.list:
        rows = _sessions(data, name_map)
        print(f"\n共 {len(rows)} 个有消息的会话（按消息数排序）：\n")
        print(f"{'条数':>7}  {'时间范围':23}  会话名")
        print("-" * 74)
        for _raw, disp, _t, n, t0, t1 in rows[:200]:
            print(f"{n:>7}  {_fmt_range(t0, t1):23}  {disp}")
        if len(rows) > 200:
            print(f"… 另有 {len(rows) - 200} 个会话未显示")
        if args.talker:
            known_raw = {r[0].lower() for r in rows}
            known_norm = {norm_name(r[1]) for r in rows}
            for t in args.talker:
                if t.lower() not in known_raw and norm_name(t) not in known_norm:
                    print(f"\n[!] 上面没有「{t}」这个会话，名字要exactly对得上")
        return

    since_ts = None
    if args.since:
        try:
            since_ts = int(datetime.strptime(args.since, "%Y-%m-%d").timestamp())
        except ValueError:
            sys.exit(f"[!] --since 需要 YYYY-MM-DD 格式，收到的是：{args.since}")

    match = None
    if args.talker:
        # wxid 走精确匹配；名字才做包含匹配（否则 "wxid_abc" 会误命中
        # 显示名里恰好包含 abc 的会话）
        def _is_wxid(t: str) -> bool:
            return bool(re.fullmatch(r"wxid_[0-9a-zA-Z_]+", t)) or t.endswith(
                "@chatroom"
            )

        raws = {t.lower() for t in args.talker if _is_wxid(t)}
        norms = [norm_name(t) for t in args.talker if not _is_wxid(t)]

        def match(raw, disp):  # noqa: F811
            if raw and str(raw).lower() in raws:
                return True
            if not norms:
                return False
            # 备注常带「南工大 26土木 xxx」这种前缀，用户只打名字也要能命中
            d = norm_name(disp)
            if not d:
                return False
            for n in norms:
                if n and (n == d or n in d or d in n):
                    return True
            return False

    out_dir = args.out or os.path.join(HERE, "export", time.strftime("%Y-%m-%d"))
    exported, total = export_decrypted(
        data,
        out_dir,
        name_map=name_map,
        since_ts=since_ts,
        match=match,
        prune=args.prune,
    )

    if exported == 0 and args.talker:
        print("[!] 没匹配到任何会话。用 --list 核对名字，或者直接用 wxid。")
        return

    print(f"导出完成：{exported} 个会话，{total} 条可读消息 → {out_dir}")


if __name__ == "__main__":
    main()
