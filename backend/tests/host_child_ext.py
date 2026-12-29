"""R1 真实子进程验证的可配置宿主入口（合成包副本 + 自定义清单变体）。

    python tests/host_child_ext.py --fd <fd>

环境：
- CF_CHILD_CONFIG：InstanceConfig JSON（package 指向合成包副本）
- CF_CHILD_ROOT：包根目录绝对路径
- CF_DB_URL_REVIEW_LAB（沿用既有命名）、CF_SYNTHETIC_USERS、
  CF_EXTERNAL_DOC_EXCHANGE：可信外部服务地址（服务端渠道）
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, os.environ["CF_CHILD_BACKEND"])

from foundation.contracts import InstanceConfig  # noqa: E402
from foundation.instance import create_instance_app  # noqa: E402
from foundation.server import synthetic_users  # noqa: E402


def main() -> None:
    import argparse
    import socket

    parser = argparse.ArgumentParser()
    parser.add_argument("--fd", type=int, required=True)
    args = parser.parse_args()
    config = InstanceConfig.model_validate(json.loads(os.environ["CF_CHILD_CONFIG"]))
    root = Path(os.environ["CF_CHILD_ROOT"]).resolve()
    app = create_instance_app(config, root, os.environ["CF_DB_URL_REVIEW_LAB"],
                              synthetic_users=synthetic_users())
    sock = socket.socket(fileno=args.fd)
    uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).run(
        sockets=[sock])


if __name__ == "__main__":
    main()
