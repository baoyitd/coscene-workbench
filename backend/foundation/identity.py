"""服务端权威身份：账号、密码哈希、Cookie + 数据库令牌登录态、退出/停用失效。

复用成熟组件 FastAPI Users 15.x（CookieTransport + DatabaseStrategy + Argon2
密码哈希），底座适配本地用户名登录：

- 账号由服务端管理（维护入口创建/停用/重置），登录成功后身份由服务端根据
  令牌重新解析，绝不信任客户端自报的用户字段。
- 每次请求都重新检查账号是否仍然启用；退出登录撤销数据库令牌，停用账号使
  旧登录态立即失效。
- 实例身份由服务端配置决定；Cookie 名称按实例标识区分，同一浏览器、同一主机
  不同端口的两个实例登录态互不覆盖，交换标识不能跨实例读取。

本切片为本机 HTTP 验证：Cookie 关闭 Secure，属明确的本地开发配置，不是网络
部署默认；HTTPS/CSRF 与生产账号运维在后续交付切片完成。
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

from fastapi import Depends, FastAPI
from fastapi_users import BaseUserManager, FastAPIUsers, UUIDIDMixin
from fastapi_users.authentication import AuthenticationBackend, CookieTransport
from fastapi_users.authentication.strategy.db import DatabaseStrategy
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyAccessTokenDatabase
from sqlalchemy import select

from .data import Account, LoginToken


class LocalUserManager(UUIDIDMixin, BaseUserManager[Account, UUID]):
    """以本地用户名登录（email 仅作为组件内部必填字段保留）。"""

    reset_password_token_secret = "local-synthetic-unused"
    verification_token_secret = "local-synthetic-unused"

    async def authenticate(self, credentials):
        query = select(Account.email).where(Account.username == credentials.username.casefold())
        email = (await self.user_db.session.execute(query)).scalar_one_or_none()
        return await super().authenticate(
            SimpleNamespace(username=email or "__no_such_account__", password=credentials.password))


def attach_identity(app: FastAPI, *, instance_id: str, sessions, synthetic_users: dict[str, str]):
    """把登录/身份路由与当前用户依赖装配到实例应用；返回 active_user 依赖。"""
    from fastapi_users.password import PasswordHelper

    async def get_session():
        async with sessions() as db:
            yield db

    async def get_user_db(db=Depends(get_session)):
        yield SQLAlchemyUserDatabase(db, Account)

    async def get_manager(user_db=Depends(get_user_db)):
        yield LocalUserManager(user_db)

    async def get_token_db(db=Depends(get_session)):
        yield SQLAlchemyAccessTokenDatabase(db, LoginToken)

    def get_strategy(token_db=Depends(get_token_db)):
        # 数据库令牌：退出即撤销；停用账号后 current_user(active=True) 拒绝旧登录态
        return DatabaseStrategy(token_db, lifetime_seconds=3600)

    cookie = CookieTransport(cookie_name=f"cf_{instance_id}", cookie_secure=False,
                             cookie_samesite="lax")
    auth = AuthenticationBackend(name="foundation", transport=cookie, get_strategy=get_strategy)
    users = FastAPIUsers[Account, UUID](get_manager, [auth])
    app.include_router(users.get_auth_router(auth), prefix="/api/auth")

    async def ensure_accounts():
        password_helper = PasswordHelper()
        async with sessions() as db, db.begin():
            for username, password in synthetic_users.items():
                exists = (await db.execute(
                    select(Account).where(Account.username == username))).scalar_one_or_none()
                if exists is None:
                    await db.merge(Account(
                        username=username, email=f"{username}@synthetic.local",
                        hashed_password=password_helper.hash(password),
                        is_active=True, is_verified=True, is_superuser=False))

    app.state.ensure_accounts = ensure_accounts
    return users.current_user(active=True), LocalUserManager
