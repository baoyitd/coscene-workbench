"""模型协议替身进程入口：真实 HTTP 监听（--fd 传接套接字或 --port）。

    python -m modelstandin --fd <fd> | python -m modelstandin --port 15211

替身是独立进程，进程内维护响应脚本队列与请求捕获，不访问任何实例数据库，
也不向外部发起任何请求。它不是真实模型，不理解自然语言。
"""

from __future__ import annotations

import argparse

import uvicorn

from .app import create_app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=15211)
    parser.add_argument("--fd", type=int, default=None)
    args = parser.parse_args()
    app = create_app()
    if args.fd is not None:
        import socket
        sock = socket.socket(fileno=args.fd)
        uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).run(
            sockets=[sock])
    else:
        uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port,
                                      log_level="warning", access_log=False)).run()


if __name__ == "__main__":
    main()
