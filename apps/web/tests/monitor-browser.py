"""Run from the repository root with the API dependencies, Node and Playwright."""
import asyncio
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from fastapi.staticfiles import StaticFiles


async def skip_warmup():
    return False


def main():
    root = Path(__file__).resolve().parents[3]
    api = root / "services/api"
    sys.path.insert(0, str(api))
    with tempfile.TemporaryDirectory() as temp, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        os.environ.update(
            DATABASE_URL="sqlite+aiosqlite:///" + Path(temp, "test.db").as_posix(),
            SECRET_KEY=secrets.token_hex(32), OPENCLAW_API_KEY="blocked",
            UPLOAD_DIR=str(Path(temp, "uploads")), ANALYTICS_ADMIN_IDS="",
            TEST_PORT=str(port), PYTHONUTF8="1",
        )
        import app.main as server_app
        from app.database import engine
        from app.models.base import Base

        server_app.warm_protocol_retriever = skip_warmup

        async def prepare():
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await engine.dispose()

        asyncio.run(prepare())
        result = subprocess.run(
            [sys.executable, "-m", "scripts.create_monitor_manager"],
            cwd=api, check=True, stdout=subprocess.PIPE, encoding="utf-8", timeout=45,
        )
        match = re.search(r"\b[1-9]\d{13}\b", result.stdout)
        if not match:
            raise RuntimeError("Missing temporary administrator")
        os.environ["TEST_ID"] = match[0]
        server_app.app.mount("/", StaticFiles(directory=root / "apps/web", html=True))
        config = uvicorn.Config(server_app.app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(150):
                if server.started:
                    break
                time.sleep(.1)
            if not server.started:
                raise RuntimeError("Test server did not start")
            subprocess.run(["node", str(Path(__file__).with_suffix(".cjs"))], timeout=120, check=True)
        finally:
            server.should_exit = True
            thread.join(timeout=12)


if __name__ == "__main__":
    main()
