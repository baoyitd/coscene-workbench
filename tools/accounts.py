#!/usr/bin/env python3
"""服务端账号维护入口（供维护人员使用，非浏览器接口）。

    python tools/accounts.py --instance review-lab create alice Synthetic-Alice-123
    python tools/accounts.py --instance review-lab disable alice
    python tools/accounts.py --instance review-lab enable alice
    python tools/accounts.py --instance review-lab reset alice <新密码>

账号、密码哈希（Argon2）与登录令牌全部由服务端数据库管理；停用后旧登录态立即
失效（每次请求重新检查）。密码不打印、不写入日志。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

PRODUCT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PRODUCT_ROOT / "backend"))

from fastapi_users.password import PasswordHelper  # noqa: E402
from sqlalchemy import select, update  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from foundation.contracts import read_instances  # noqa: E402
from foundation.data import Account  # noqa: E402
from foundation.server import synthetic_users  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--instance", required=True)
    parser.add_argument("action", choices=["create", "disable", "enable", "reset", "sync-dev"])
    parser.add_argument("username", nargs="?")
    parser.add_argument("password", nargs="?")
    args = parser.parse_args()
    env = PRODUCT_ROOT / "config" / "dev.env"
    if env.is_file():
        for line in env.read_text().splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())
    instances = {cfg.id for cfg, _ in read_instances(PRODUCT_ROOT / "config" / "instances.json")}
    if args.instance not in instances:
        raise SystemExit(f"实例未配置: {args.instance}")
    database_url = os.environ.get(f"CF_DB_URL_{args.instance.replace('-', '_').upper()}")
    if not database_url:
        raise SystemExit("缺少 CF_DB_URL_* 环境变量（复制 config/dev.env.example 并设置）")
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    helper = PasswordHelper()
    async with sessions() as db, db.begin():
        if args.action == "sync-dev":
            for username, password in synthetic_users().items():
                exists = (await db.execute(
                    select(Account).where(Account.username == username))).scalar_one_or_none()
                if exists is None:
                    db.add(Account(username=username, email=f"{username}@synthetic.local",
                                   hashed_password=helper.hash(password),
                                   is_active=True, is_verified=True, is_superuser=False))
            print("已按 CF_SYNTHETIC_USERS 同步账号")
        else:
            if not args.username:
                raise SystemExit("需要用户名")
            row = (await db.execute(
                select(Account).where(Account.username == args.username))).scalar_one_or_none()
            if args.action == "create":
                if row is not None:
                    raise SystemExit("账号已存在")
                if not args.password:
                    raise SystemExit("创建需要密码参数")
                db.add(Account(username=args.username, email=f"{args.username}@synthetic.local",
                               hashed_password=helper.hash(args.password),
                               is_active=True, is_verified=True, is_superuser=False))
                print(f"已创建账号 {args.username}")
            elif args.action in {"disable", "enable"}:
                if row is None:
                    raise SystemExit("账号不存在")
                await db.execute(update(Account).where(Account.id == row.id)
                                 .values(is_active=args.action == "enable"))
                print(f"账号 {args.username} 已{'启用' if args.action == 'enable' else '停用'}")
            elif args.action == "reset":
                if row is None:
                    raise SystemExit("账号不存在")
                if not args.password:
                    raise SystemExit("重置需要新密码参数")
                await db.execute(update(Account).where(Account.id == row.id)
                                 .values(hashed_password=helper.hash(args.password)))
                print(f"账号 {args.username} 密码已重置")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
