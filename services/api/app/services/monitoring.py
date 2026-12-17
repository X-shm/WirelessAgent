"""Bounded, per-worker telemetry. No paths, request bodies or identities are sampled."""
import asyncio
from collections import deque
from datetime import datetime, timezone
import logging
from pathlib import Path
import shutil
from time import perf_counter

from sqlalchemy import text

from app.database import async_session

try:
    import psutil
except ImportError:
    psutil = None


logger = logging.getLogger(__name__)
SAMPLE_SECONDS = 10
WINDOW_SECONDS = 300
RULES = {
    "db": ("数据库连接异常", "critical", "连接失败或探测超过 3 秒"),
    "db_slow": ("数据库查询较慢", "warning", "探测耗时 ≥ 500 ms"),
    "api_errors": ("接口错误率偏高", "critical", "最近 5 分钟至少 10 次请求，5xx 占比 ≥ 5%"),
    "api_slow": ("接口响应较慢", "warning", "最近 5 分钟至少 10 次请求，平均响应 ≥ 1 秒"),
    "cpu": ("CPU 使用率偏高", "warning", "使用率 ≥ 90%"),
    "memory": ("内存使用率偏高", "warning", "使用率 ≥ 90%"),
    "disk": ("磁盘空间不足", "critical", "使用率 ≥ 90%"),
    "sampler": ("资源采集不可用", "warning", "无法读取 CPU、内存或磁盘信息"),
}


def utc_stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def probe_database():
    start = perf_counter()
    async with async_session() as db:
        await db.execute(text("SELECT 1"))
    return round((perf_counter() - start) * 1000, 1)


class Monitor:
    def __init__(self):
        self.requests = deque()
        self.samples = deque(maxlen=60)
        self.incidents = deque(maxlen=100)
        self.active = {}
        self.cpu_times = None
        self.started = perf_counter()

    def observe(self, status, milliseconds):
        # Fixed memory per second, including under a burst of traffic.
        tick = int(perf_counter())
        if not self.requests or self.requests[-1][0] != tick:
            self.requests.append([tick, 0, 0, 0.0])
        row = self.requests[-1]
        row[1] += 1
        row[2] += int(status >= 500)
        row[3] += milliseconds
        self.expire(tick)

    def expire(self, tick):
        while self.requests and self.requests[0][0] <= tick - WINDOW_SECONDS:
            self.requests.popleft()

    def traffic(self):
        self.expire(int(perf_counter()))
        n = sum(row[1] for row in self.requests)
        errors = sum(row[2] for row in self.requests)
        return {
            "requests": n, "errors": errors,
            "error_pct": round(100 * errors / n, 2) if n else None,
            "latency_ms": round(sum(row[3] for row in self.requests) / n, 1) if n else None,
        }

    def resources(self):
        cpu = memory = disk = None
        try:
            usage = shutil.disk_usage(Path.cwd())
            disk = round(100 * usage.used / usage.total, 1)
            if psutil:
                memory = psutil.virtual_memory().percent
                times = psutil.cpu_times()._asdict()
                total = sum(v for k, v in times.items() if k not in {"guest", "guest_nice"})
                idle = times["idle"] + times.get("iowait", 0)
            else:
                # Linux deployments can still report resources without an extra wheel.
                fields = Path("/proc/stat").read_text().splitlines()[0].split()
                values = [int(value) for value in fields[1:9]]
                total, idle = sum(values), sum(values[3:5])
                info = {line.split(":")[0]: int(line.split()[1])
                        for line in Path("/proc/meminfo").read_text().splitlines()}
                memory = round(100 * (1 - info["MemAvailable"] / info["MemTotal"]), 1)
            if self.cpu_times and total > self.cpu_times[0]:
                cpu = round(100 * (1 - (idle - self.cpu_times[1]) / (total - self.cpu_times[0])), 1)
                cpu = min(100, max(0, cpu))
            self.cpu_times = (total, idle)
        except (OSError, ValueError, IndexError, KeyError, ZeroDivisionError):
            pass
        return {"cpu": cpu, "memory": memory, "disk": disk}

    def evaluate(self, point):
        db_ms = point["db_ms"]
        failed = {
            "db": db_ms is None,
            "db_slow": db_ms is not None and db_ms >= 500,
            "api_errors": point["requests"] >= 10 and point["error_pct"] >= 5,
            "api_slow": point["requests"] >= 10 and point["latency_ms"] >= 1000,
            "sampler": point["memory"] is None or point["disk"] is None or (
                point["cpu"] is None and len(self.samples) > 1),
        }
        for key in ("cpu", "memory", "disk"):
            failed[key] = point[key] is not None and point[key] >= 90
        for code, (title, level, reason) in RULES.items():
            if failed[code] and code not in self.active:
                event = dict(code=code, title=title, level=level, reason=reason,
                             start=point["time"], end=None)
                self.active[code] = event
                logger.warning("Monitor opened: %s", code)
            elif not failed[code] and code in self.active:
                event = self.active.pop(code)
                event["end"] = point["time"]
                self.incidents.appendleft(event)
                logger.info("Monitor resolved: %s", code)

    async def sample(self):
        try:
            db_ms = await asyncio.wait_for(probe_database(), timeout=3)
        except Exception:
            db_ms = None
        resources = await asyncio.to_thread(self.resources)
        point = {"time": utc_stamp(), "db_ms": db_ms, **resources, **self.traffic()}
        self.samples.append(point)
        self.evaluate(point)

    async def run(self):
        while True:
            start = perf_counter()
            try:
                await self.sample()
            except Exception as exc:
                logger.warning("Monitor sample unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(max(1, SAMPLE_SECONDS - (perf_counter() - start)))

    def report(self):
        return {
            "now": utc_stamp(), "uptime": int(perf_counter() - self.started),
            "samples": list(self.samples),
            "incidents": list(self.active.values()) + list(self.incidents),
            "rules": [{"code": k, "title": t, "level": level, "reason": r}
                      for k, (t, level, r) in RULES.items()],
        }


monitor = Monitor()


async def measure_request(request, call_next):
    path = request.url.path
    if (not path.startswith("/api/") or path.startswith(("/api/analytics/", "/api/health"))
            or request.method == "OPTIONS"):
        return await call_next(request)
    started = perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        monitor.observe(status, (perf_counter() - started) * 1000)
