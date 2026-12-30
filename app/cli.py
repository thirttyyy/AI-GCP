"""命令行工具。

python -m app.cli init      建表；数据库为空时导入演示种子数据
python -m app.cli reset     清空并重新导入演示数据（稽查轨迹也会清空，仅限原型）
python -m app.cli doctor    检查配置与模型端点
python -m app.cli users     列出演示用户
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    reset = sub.add_parser("reset")
    reset.add_argument("--yes", action="store_true", help="不再确认")
    sub.add_parser("doctor")
    sub.add_parser("users")
    args = p.parse_args(argv)

    from app import seed
    from app.db import DATABASE_URL, drop_all, init_db, session_scope

    if args.cmd == "init":
        init_db()
        with session_scope() as s:
            counts = seed.seed_if_empty(s)
        print("数据库类型：", DATABASE_URL.partition(":")[0])
        print("已导入演示数据：" + json.dumps(counts, ensure_ascii=False) if counts else "已有数据，未重复导入")
        return 0

    if args.cmd == "reset":
        if not args.yes and input("将清空全部数据（含稽查轨迹）并重新导入演示数据，输入 yes 继续：").strip() != "yes":
            print("已取消")
            return 1
        from app.services import uploads

        init_db()
        with session_scope() as s:
            originals = uploads.reset_manifest(s)
        drop_all()
        init_db()
        with session_scope() as s:
            counts = seed.load(s)
        skipped = uploads.remove_originals(originals)
        if skipped:
            print(f"有 {skipped} 份原件已变化或无法删除，请在上传目录核查。")
        print("已重置：" + json.dumps(counts, ensure_ascii=False))
        return 0

    if args.cmd == "users":
        from app.web.views import users
        init_db()
        with session_scope() as s:
            for u in users(s):
                print(f"{u['id']:<16} {u['short']:<8} {u['role_label']:<6} {u['title']}")
        return 0

    if args.cmd == "doctor":
        from app.agent.llm_client import probe
        from app.config import get_settings
        cfg = get_settings()
        print("数据库类型：", DATABASE_URL.partition(":")[0])
        print("模型服务：", "已配置" if cfg.llm_configured else "未配置，使用本地规则")
        for label, r in probe(cfg).items():
            mark = f"✓ {r.get('ms')} ms" if r["ok"] else f"✕ {r.get('code')} {r.get('detail', '')}"
            print(f"  {label:<9} {r['model']:<24} {mark}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
