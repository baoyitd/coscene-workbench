"""产品实例服务入口：按服务端配置启动一个领域实例。

    python -m foundation.server --instance review-lab

实例身份、领域包与数据库绑定全部来自服务端配置（config/instances.json 与
CF_DB_URL_<实例> 环境变量）；浏览器不能指定实例身份。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import uvicorn

from .contracts import read_instances
from .instance import create_instance_app

PRODUCT_ROOT = Path(__file__).resolve().parents[2]


def synthetic_users() -> dict[str, str]:
    raw = os.environ.get("CF_SYNTHETIC_USERS", "")
    users = {}
    for pair in filter(None, raw.split(",")):
        name, _, password = pair.partition(":")
        if name and password:
            users[name] = password
    return users


def resolve(instance_id: str):
    instances = read_instances(PRODUCT_ROOT / "config" / "instances.json")
    match = [(cfg, root) for cfg, root in instances if cfg.id == instance_id]
    if not match:
        raise SystemExit(f"实例未在服务端配置中: {instance_id}")
    config, root = match[0]
    database_url = os.environ.get(f"CF_DB_URL_{instance_id.replace('-', '_').upper()}")
    if not database_url:
        raise SystemExit(f"缺少数据库绑定: 请设置 CF_DB_URL_{instance_id.replace('-', '_').upper()}")
    frontend = os.environ.get(f"CF_FRONTEND_DIR_{instance_id.replace('-', '_').upper()}")
    frontend_dir = (PRODUCT_ROOT / frontend) if frontend else None
    return config, root, database_url, frontend_dir


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--instance", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--fd", type=int, default=None)
    args = parser.parse_args()
    config, root, database_url, frontend_dir = resolve(args.instance)
    app = create_instance_app(config, root, database_url, frontend_dir=frontend_dir,
                              synthetic_users=synthetic_users())
    port = args.port or config.port or 15200
    if args.fd is not None:
        import socket
        sock = socket.socket(fileno=args.fd)
        uvicorn.Server(uvicorn.Config(app, log_level="info", access_log=False)).run(sockets=[sock])
    else:
        uvicorn.Server(uvicorn.Config(app, host=args.host, port=port,
                                      log_level="info", access_log=False)).run()


if __name__ == "__main__":
    main()
