"""Read-only model inventory for the deployment host. Stdlib only, no network calls."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit


def safe_model(value):
    """Allow known model families only. Never return arbitrary config or a URL."""
    if not isinstance(value, str) or len(value) > 90:
        return None
    value = value.strip().lower()
    name = value.rsplit("/", 1)[-1]
    if value in ("openclaw", "openclaw/default", "openclaw/main"):
        return value
    if not re.fullmatch(r"(?:deepseek|kimi|moonshot|qwen|gpt|o[134]|claude|gemini|glm|doubao|llama|mistral|minimax|ernie|grok|hunyuan)(?:[-._:][a-z0-9]{1,12}|\d){0,9}", name):
        return None
    if re.search(r"(?:^|[-._:])(?:sk|api|key|token|secret|pass|auth|bearer)(?:[-._:]|$)", name):
        return None
    return name


def provider(value):
    try:
        host = urlsplit(value or "").hostname
    except (ValueError, AttributeError, TypeError):
        return "unknown"
    return {
        "127.0.0.1": "local", "localhost": "local", "::1": "local",
        "api.deepseek.com": "DeepSeek", "api.moonshot.cn": "Moonshot",
        "api.moonshot.ai": "Moonshot", "api.openai.com": "OpenAI",
        "dashscope.aliyuncs.com": "DashScope",
    }.get(host, "custom" if host else "unknown")


def read_small(path):
    try:
        if path.is_file() and path.stat().st_size < 2097152:
            with path.open("rb") as f:
                return f.read(2097152).decode("utf-8-sig", "replace")
    except OSError:
        pass
    return ""


def proc_vars(pid, names):
    selected = {}
    for part in read_small(Path("/proc") / str(pid) / "environ").split("\0"):
        key, sep, val = part.partition("=")
        if sep and key.upper() in names:
            selected[key.upper()] = val
    return selected


def selected_env(text, names):
    result = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(?:export\s+)?(\w+)\s*=\s*(.*)$", line)
        if m and m[1].upper() in names:
            raw = re.split(r"\s+#", m[2], 1)[0].strip()
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
                raw = raw[1:-1]
            result[m[1].upper()] = raw
    return result


def service_pid():
    try:
        cmd = ["systemctl", "show", "wireless-agent", "--property=MainPID", "--value"]
        return int(subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=5).strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def gateway():
    # Read gateway configuration only on the same machine as a loopback upstream.
    candidates = []
    for p in Path("/proc").glob("[0-9]*"):
        if not read_small(p / "comm").strip().startswith("openclaw"):
            continue
        env = proc_vars(p.name, {"OPENCLAW_CONFIG_PATH", "OPENCLAW_STATE_DIR", "HOME"})
        folder = env.get("OPENCLAW_STATE_DIR") or str(Path(env.get("HOME") or "/root") / ".openclaw")
        file = Path(env.get("OPENCLAW_CONFIG_PATH") or str(Path(folder) / "openclaw.json"))
        if file.is_absolute() and file not in candidates:
            candidates.append(file)
    if not candidates:
        candidates.append(Path("/root/.openclaw/openclaw.json"))
        process_found = False
    else:
        process_found = True
    if len(candidates) != 1:
        return {"status": "multiple"}
    return gateway_file(candidates[0], "process_config" if process_found else "file_only")


def gateway_file(file, status="file_only"):
    try:
        config = json.loads(read_small(file))
        agents = config.get("agents", {})
        main = agents.get("defaults", {}).get("model", {})
        entry = next((x for x in agents.get("list", []) if x.get("default") is True), None)
        if entry is None and agents.get("list"):
            entry = agents["list"][0]
        chosen = (entry or {}).get("model") or main
        primary = lambda m: safe_model(m.get("primary") if isinstance(m, dict) else m)
        fallbacks = main.get("fallbacks", []) if isinstance(main, dict) else []
        if isinstance(chosen, dict):
            fallbacks = chosen.get("fallbacks", fallbacks)
        return {"status": status,
                "default": primary(main), "agent": primary(chosen),
                "fallbacks": [safe_model(x) for x in (fallbacks or [])[:10]]}
    except (AttributeError, ValueError, TypeError, KeyError, IndexError):
        return {"status": "unavailable"}


def inspect_models():
    fields = {"OPENCLAW_MODEL", "OPENCLAW_BASE_URL", "PROTOCOL_AUX_MODEL",
              "PROTOCOL_AUX_BASE_URL", "PROTOCOL_FALLBACK_WEB_SEARCH_ENABLED", "MODEL_POOL"}
    pid = service_pid()
    wd = Path("/proc/%d/cwd" % pid) if pid else Path("/opt/wireless-agent/backend")
    dot = wd / ".env"
    raw = read_small(dot)
    env = selected_env(raw, fields)
    live = proc_vars(pid, fields) if pid else {}
    env.update(live)
    stale = None
    if pid and raw:
        try:
            proc_stat = read_small(Path("/proc/%d/stat" % pid)).rsplit(")", 1)[1].split()
            started = time.time() - float(read_small(Path("/proc/uptime")).split()[0]) + int(proc_stat[19])/os.sysconf("SC_CLK_TCK")
            stale = dot.stat().st_mtime > started + 2
        except (ValueError, OSError, IndexError):
            pass
    pool = []
    try:
        for model in json.loads(env.get("MODEL_POOL") or "[]")[:12]:
            if isinstance(model, dict) and model.get("model"):
                pool.append(safe_model(model.get("model")))
    except (ValueError, TypeError, KeyError):
        pool = None
    target = provider(env.get("OPENCLAW_BASE_URL"))
    # Omitted settings are reported as unknown. Code defaults are not live evidence.
    return {"source": "inspection", "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "running": bool(pid), "env_found": bool(raw), "newer_env": stale,
            "model_source": "process" if "OPENCLAW_MODEL" in live else "file" if "OPENCLAW_MODEL" in env else "unknown",
            "default": safe_model(env.get("OPENCLAW_MODEL")), "endpoint": target, "pool": pool,
            "aux": safe_model(env.get("PROTOCOL_AUX_MODEL")),
            "web": {"true": True, "1": True, "false": False, "0": False}.get(env.get("PROTOCOL_FALLBACK_WEB_SEARCH_ENABLED", "").lower()),
            "gateway": gateway() if target == "local" else {"status": "not_local"}}


if __name__ == "__main__":
    try:
        print(json.dumps(inspect_models(), ensure_ascii=True))
    except Exception:
        print("Model inspection unavailable", file=sys.stderr)
        sys.exit(1)
