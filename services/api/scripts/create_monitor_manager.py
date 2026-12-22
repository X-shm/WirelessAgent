"""Run with the service's environment. Creates one independent monitor administrator."""
import asyncio
from sqlalchemy import inspect
from app.database import async_session, engine
from app.routes.analytics import issue_number


async def create():
    try:
        async with engine.connect() as connection:
            installed = await connection.run_sync(lambda conn: inspect(conn).has_table("monitor_accounts"))
        if not installed:
            raise SystemExit("先确认数据库目标，并启动新版服务创建监控账号表。")
        async with async_session() as db:
            account = await issue_number(db, manager=True)
        print("数字管理员账号", account.username)
        print("初始密码同账号。请在 24 小时内登录并修改，勿将此终端输出写入共享日志。")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(create())
