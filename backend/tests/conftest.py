"""产品切片自动化检查夹具：真实 PostgreSQL、两个实例、仅清理本次创建的临时库。

CF-WO-003：数据库服务地址统一由环境变量 `CF_DB_ADMIN_URL` 决定（默认仍为
bootstrap.sh 创建的 127.0.0.1:55441），测试内的全部 DSN 经 `dsn()`/`sync_dsn()`
派生，便于在自行新建的隔离服务上重定向运行；不改变默认行为。
"""

from __future__ import annotations

import os
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
import pytest_asyncio
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]          # product/
ADMIN_DSN = os.environ.get(
    "CF_DB_ADMIN_URL",
    "postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres")
# 服务基址（含账号口令与 host:port，不含库名）；全部测试 DSN 由此派生
ADMIN_BASE = ADMIN_DSN.rsplit("/", 1)[0]
PREFIX = "cf_product_test_"
USERS = {"alice": "Synthetic-Alice-123", "bob": "Synthetic-Bob-123"}

import sys  # noqa: E402

sys.path.insert(0, str(ROOT / "backend"))

from foundation.instance import create_instance_app  # noqa: E402
from foundation.contracts import read_instances  # noqa: E402

INSTANCES = read_instances(ROOT / "config" / "instances.json")


class ResponseLost(Exception):
    """本机验证注入：模拟已提交但响应丢失（真实网络故障等价）。"""


def _require_database_service():
    try:
        with psycopg.connect(ADMIN_DSN, connect_timeout=3, autocommit=True) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"需要本机隔离 PostgreSQL（tools/bootstrap.sh）：{exc}")


@pytest.fixture(scope="session")
def instances():
    return INSTANCES


@pytest.fixture
def db_names():
    """本次测试创建的临时数据库；结束后只删除自己创建且带前缀的库。"""
    created: list[str] = []

    def new() -> str:
        _require_database_service()
        name = PREFIX + uuid4().hex[:16]
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        created.append(name)
        return name

    yield new
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        for name in created:
            assert name.startswith(PREFIX), "拒绝清理不属于本测试的数据库"
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def dsn(name: str) -> str:
    """异步驱动 DSN（sqlalchemy）：由 ADMIN_DSN 的服务基址派生。"""
    base = ADMIN_BASE.replace("postgresql://", "postgresql+psycopg://", 1)
    return f"{base}/{name}"


def sync_dsn(name: str) -> str:
    """同步 DSN（psycopg 直连）：与 dsn() 指向同一服务与库。"""
    return f"{ADMIN_BASE}/{name}"


async def client_for(app, base="http://instance.test") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url=base, cookies={}, timeout=30)


async def login(client: httpx.AsyncClient, username: str, password: str | None = None):
    response = await client.post("/api/auth/login",
                                 data={"username": username,
                                       "password": password or USERS[username]})
    assert response.status_code in (200, 204), response.text
    return response


@pytest_asyncio.fixture
async def pair(instances, db_names):
    """两个不同领域包、两个独立逻辑库、同一套公共代码。"""
    names = [db_names(), db_names()]
    apps = []
    for (instance, root), name in zip(instances, names, strict=True):
        apps.append(create_instance_app(instance, root, dsn(name), synthetic_users=USERS))
    async with AsyncExitStack() as stack:
        for app in apps:
            await stack.enter_async_context(app.router.lifespan_context(app))
        clients = []
        # 同一主机、不同端口（模拟双实例共用浏览器；Cookie 名必须按实例区分）
        for index, app in enumerate(apps):
            clients.append(await stack.enter_async_context(
                await client_for(app, base=f"http://127.0.0.1:{15201 + index}")))
        yield {"apps": apps, "clients": clients, "names": names, "instances": instances}


@pytest_asyncio.fixture
async def review(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    return client


@pytest_asyncio.fixture
async def pricing(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    return client


async def new_session(client: httpx.AsyncClient, title: str = "会话") -> str:
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def wait_run(client: httpx.AsyncClient, run_id: str, states, timeout: float = 20.0):
    import asyncio
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = await client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        run = response.json()
        if run["status"] in states:
            return run
        if run["status"] == "failed" and "failed" not in states:
            raise AssertionError(f"运行失败: {run['error']}")
        await asyncio.sleep(0.05)
    raise AssertionError(f"运行 {run_id} 未达到 {states}")


# ---------------------------------------------------------------- CF-WO-005 外部合成替身

def launch_standin(port: int = 0):
    """以 --fd 传接真实监听套接字启动一个独立合成远端替身子进程（随机端口）；
    进程内独立合成存储，不访问实例数据库；测试结束只结束本函数启动的进程。"""
    import socket
    import subprocess
    import time
    import urllib.error
    import urllib.request

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    port = sock.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "standin", "--fd", str(sock.fileno())],
        cwd=ROOT / "backend", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        pass_fds=(sock.fileno(),), start_new_session=True)
    sock.close()
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError("合成远端替身子进程启动失败")
        try:
            with urllib.request.urlopen(base + "/test/stats", timeout=1) as response:
                if response.status == 200:
                    return process, base
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError("合成远端替身子进程启动超时")


@pytest_asyncio.fixture
async def standin():
    """每个外部测试一个独立替身进程；连接其 /test/* 仅做确定性故障注入与统计。"""
    import asyncio
    import subprocess
    process, base = await asyncio.to_thread(launch_standin)
    client = httpx.AsyncClient(base_url=base, timeout=30)
    yield {"base": base, "client": client, "process": process}
    await client.aclose()
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


# ---------------------------------------------------------------- CF-WO-006 模型协议替身

def launch_model_standin(port: int = 0):
    """以 --fd 传接真实监听套接字启动一个独立的模型协议替身子进程（随机端口）；
    进程内维护响应脚本与请求捕获，不访问实例数据库，也不外发请求；
    测试结束只结束本函数启动的进程。"""
    import socket
    import subprocess
    import time
    import urllib.error
    import urllib.request

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    port = sock.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "modelstandin", "--fd", str(sock.fileno())],
        cwd=ROOT / "backend", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        pass_fds=(sock.fileno(),), start_new_session=True)
    sock.close()
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError("模型协议替身子进程启动失败")
        try:
            with urllib.request.urlopen(base + "/test/stats", timeout=1) as response:
                if response.status == 200:
                    return process, base
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError("模型协议替身子进程启动超时")


@pytest_asyncio.fixture
async def model_standin():
    """每个模型测试一个独立模型替身子进程；/test/* 只做脚本预置与请求捕获。"""
    import asyncio
    import subprocess
    process, base = await asyncio.to_thread(launch_model_standin)
    client = httpx.AsyncClient(base_url=base, timeout=30)
    yield {"base": base, "client": client, "process": process}
    await client.aclose()
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


@pytest_asyncio.fixture
async def review_model_env(db_names, model_standin):
    """一个 review-lab 实例（独立测试库）+ 独立模型协议替身；端点由服务端可信
    配置环境变量提供（CF_MODEL_DEFAULT_URL），浏览器/模型不能提供或替换。"""
    import os
    os.environ["CF_MODEL_DEFAULT_URL"] = model_standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            client = await client_for(app)
            await login(client, "alice")
            yield {"app": app, "client": client, "db": name,
                   "model": model_standin}
    finally:
        os.environ.pop("CF_MODEL_DEFAULT_URL", None)


@pytest_asyncio.fixture
async def pricing_model_env(db_names, model_standin):
    """CF-WO-011：一个 pricing-lab 实例（独立测试库）+ 独立模型协议替身；
    端点由服务端可信配置环境变量提供（CF_MODEL_DEFAULT_URL）。"""
    import os
    os.environ["CF_MODEL_DEFAULT_URL"] = model_standin["base"]
    name = db_names()
    instance, root = INSTANCES[1]
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            client = await client_for(app)
            await login(client, "alice")
            yield {"app": app, "client": client, "db": name,
                   "model": model_standin}
    finally:
        os.environ.pop("CF_MODEL_DEFAULT_URL", None)


async def captured_model_requests(model) -> list[dict]:
    """替身侧实际收到的 chat completions 请求（协议证据）。"""
    response = await model["client"].get("/test/requests")
    assert response.status_code == 200, response.text
    return response.json()["requests"]


# ---------------------------------------------------------------- CF-WO-009 含前缀接收端

@pytest_asyncio.fixture
async def prefixed_model_receiver():
    """CF-WO-009 W01：含路径前缀（`/model`）的本机接收端——真实 HTTP 监听，
    先记录实际访问路径，再剥掉前缀转发给进程内模型协议替身应用（替身仍捕获
    消息与工具回包）；用于核对带前缀基址的实际 HTTP 访问路径不丢路径、不重复
    `/v1`。只服务本轮新建测试，结束即关闭，不留外部进程。"""
    import asyncio
    import socket

    import uvicorn

    from modelstandin.app import create_app

    inner = create_app()
    received_paths: list[str] = []

    async def app(scope, receive, send):
        if scope["type"] == "http":
            received_paths.append(scope["path"])
            path = scope["path"]
            if path.startswith("/model"):
                scope = dict(scope, path=path[len("/model"):] or "/")
        await inner(scope, receive, send)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    # Server.run 内部自起事件循环，须在独立线程运行（测试事件循环内不能嵌套）
    task = asyncio.create_task(asyncio.to_thread(server.run, sockets=[sock]))
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "含前缀接收端启动超时"
        client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30)
        yield {"base": f"http://127.0.0.1:{port}", "client": client,
               "paths": received_paths}
        await client.aclose()
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)
        sock.close()


@pytest_asyncio.fixture
async def review_env(db_names, standin):
    """一个 review-lab 实例（独立测试库）+ 独立远端替身；地址由服务端
    可信配置环境变量提供（CF_EXTERNAL_DOC_EXCHANGE），浏览器/模型不能提供。"""
    import os
    os.environ["CF_EXTERNAL_DOC_EXCHANGE"] = standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            client = await client_for(app)
            await login(client, "alice")
            yield {"app": app, "client": client, "db": name, "standin": standin}
    finally:
        os.environ.pop("CF_EXTERNAL_DOC_EXCHANGE", None)


def doc_snapshot(client_base: str = "001", version: str = "1",
                 note: str = "需要复核", page: str = "review_lab.document") -> dict:
    return {"page_id": page,
            "object": {"type": "review_lab.document", "id": client_base, "version": version},
            "draft": {"note": note}, "draft_base_version": version}
