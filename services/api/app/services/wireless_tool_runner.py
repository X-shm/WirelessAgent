"""无线工具执行器：加载全部工具目录 + subprocess 执行 CLI。

复用 packages/wireless_tools 已验证的 catalog 加载与 CLI 执行逻辑（去掉 MCP 协议层），
把 5G NR / LTE / WLAN / 蓝牙 / 通信 / 无线网络 / 工作流 共 211 个工具暴露给编排层调用。
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import settings

MAX_OUTPUT_BYTES = 1_000_000
SUPPORTED_TYPES = {"string", "integer", "number", "boolean", "enum", "float"}


@dataclass(frozen=True)
class WirelessToolSpec:
    name: str
    description: str
    script: Path
    inputs: dict[str, dict[str, Any]]
    subcommands: dict[str, dict[str, Any]]
    input_schema: dict[str, Any]
    product: str = ""
    status: str = ""


def _wireless_root() -> Path:
    return Path(settings.wireless_tools_dir)


def _property(name: str, field: dict[str, Any]) -> dict[str, Any]:
    """字段定义 → JSON Schema property（复用 catalog._property 逻辑）。"""
    kind = field.get("type")
    if kind not in SUPPORTED_TYPES:
        raise ValueError(f"unsupported input type for {name}: {kind}")
    enum = field.get("enum", field.get("values"))
    if kind == "enum":
        if not isinstance(enum, list) or not enum:
            raise ValueError(f"enum input {name} has no values")
        kind = "integer" if all(isinstance(item, int) and not isinstance(item, bool) for item in enum) else "string"
    elif kind == "float":
        kind = "number"
    prop: dict[str, Any] = {"type": kind}
    if field.get("description"):
        prop["description"] = field["description"]
    if enum is not None:
        prop["enum"] = enum
    if "default" in field:
        prop["default"] = field["default"]
    if kind == "string":
        max_length = field.get("max_length", 16_000)
        if type(max_length) is not int or not 1 <= max_length <= 1_000_000:
            raise ValueError(f"invalid max_length for {name}: {max_length!r}")
        prop["maxLength"] = max_length
    return prop


def _input_schema(
    name: str, inputs: dict[str, dict[str, Any]], subcommands: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """inputs + subcommands → JSON Schema（复用 catalog._input_schema 逻辑）。"""
    properties = {field_name: _property(field_name, field) for field_name, field in inputs.items()}
    required = [field_name for field_name, field in inputs.items() if field.get("required")]
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}

    if "input" in inputs and "input_file" in inputs:
        required = [item for item in required if item != "input"]
        schema.setdefault("allOf", []).append({"oneOf": [{"required": ["input"]}, {"required": ["input_file"]}]})
    if name == "awgn":
        schema.setdefault("allOf", []).append(
            {"oneOf": [{"required": ["signal"]}, {"required": ["signal_file"]}]}
        )
    for first, second in (("state", "state_file"), ("grid", "grid_file"), ("waveform", "waveform_file")):
        if first in inputs and second in inputs:
            schema.setdefault("allOf", []).append({"not": {"required": [first, second]}})

    if subcommands:
        properties["command"] = {
            "type": "string",
            "enum": list(subcommands),
            "description": "CLI 位置子命令；决定本次调用使用的子操作。",
        }
        required.append("command")
        for definition in subcommands.values():
            command_inputs = definition.get("inputs", {})
            for field_name, field in command_inputs.items():
                prop = _property(field_name, field)
                if field_name in properties:
                    if properties[field_name]["type"] != prop["type"]:
                        raise ValueError(f"conflicting {name}.{field_name} types")
                else:
                    properties[field_name] = prop
        command_schemas: list[dict[str, Any]] = []
        for command, definition in subcommands.items():
            command_inputs = definition.get("inputs", {})
            allowed = set(inputs) | set(command_inputs) | {"command"}
            variant: dict[str, Any] = {
                "properties": {"command": {"const": command}},
                "required": [key for key, field in command_inputs.items() if field.get("required")],
            }
            disallowed = [key for key in properties if key not in allowed]
            if disallowed:
                variant["not"] = {"anyOf": [{"required": [key]} for key in disallowed]}
            command_schemas.append(variant)
        schema.setdefault("allOf", []).append({"oneOf": command_schemas})
    schema["required"] = required
    return schema


def load_wireless_catalog() -> dict[str, WirelessToolSpec]:
    """加载全部无线工具目录；目录缺失时返回空（编排层优雅降级）。"""
    root = _wireless_root()
    registry_path = root / "tool_registry.json"
    if not registry_path.is_file():
        return {}
    registry = json.loads(registry_path.read_text(encoding="utf-8"))

    catalog: dict[str, WirelessToolSpec] = {}
    for entry in registry["tools"]:
        name = entry["name"]
        schema_path = root / f"tools/{name}.schema.json"
        script = root / "tools" / f"{name}.py"
        if not schema_path.is_file() or not script.is_file():
            continue  # 单个工具缺失不拖垮整个目录
        try:
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            inputs = schema.get("inputs", {})
            subcommands = schema.get("subcommands", {})
            input_schema = _input_schema(name, inputs, subcommands)
        except (ValueError, json.JSONDecodeError):
            continue
        catalog[name] = WirelessToolSpec(
            name=name,
            description=schema.get("description", ""),
            script=script,
            inputs=inputs,
            subcommands=subcommands,
            input_schema=input_schema,
            product=str(entry.get("product") or ""),
            status=str(entry.get("status") or ""),
        )
    return catalog


def _flags(inputs: dict[str, dict[str, Any]], arguments: dict[str, Any]) -> list[str]:
    """参数 → CLI flags（复用 server._flags 逻辑）。"""
    args: list[str] = []
    for name, field in inputs.items():
        if name not in arguments:
            continue
        value = arguments[name]
        if field["type"] == "boolean":
            if value:
                args.append(f"--{name}")
        else:
            rendered = str(value)
            if rendered.startswith("-"):
                args.append(f"--{name}={rendered}")
            else:
                args.extend((f"--{name}", rendered))
    return args


def _cli_args(spec: WirelessToolSpec, arguments: dict[str, Any]) -> list[str]:
    """参数 → 完整 CLI 参数（复用 server._cli_args 逻辑）。"""
    args = _flags(spec.inputs, arguments)
    if spec.subcommands:
        command = arguments["command"]
        args.append(command)
        command_inputs = {
            name: field for name, field in spec.subcommands[command].get("inputs", {}).items()
            if name not in spec.inputs
        }
        args.extend(_flags(command_inputs, arguments))
    return args


def _restrict_file_paths(
    arguments: dict[str, Any], data_root: Path | None
) -> tuple[dict[str, Any], str | None]:
    """*_file 参数必须落在数据目录内，防止任意路径读写。"""
    if data_root is None:
        return arguments, None
    root = Path(data_root).resolve()
    prepared = dict(arguments)
    for name, value in arguments.items():
        if not (name.endswith("_file") and isinstance(value, str)):
            continue
        raw = value.strip()
        if not raw or "\x00" in raw:
            return arguments, f"{name} 路径非法"
        proposed = Path(raw).expanduser()
        try:
            resolved = (proposed if proposed.is_absolute() else root / proposed).resolve()
        except (OSError, ValueError):
            return arguments, f"{name} 路径非法"
        if not resolved.is_relative_to(root):
            return arguments, f"{name} 必须位于数据目录内"
        root.mkdir(parents=True, exist_ok=True)
        prepared[name] = str(resolved)
    return prepared, None


def run_tool(
    spec: WirelessToolSpec,
    arguments: dict[str, Any],
    timeout: float,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """subprocess 执行 CLI，返回 JSON dict（复用 server._run_cli 逻辑，去掉 MCP 层）。"""
    if not isinstance(arguments, dict):
        return {"error": "arguments must be an object"}
    for name, value in arguments.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(value):
            return {"error": f"{name} must be finite"}
        if isinstance(value, str) and "\x00" in value:
            return {"error": f"{name} contains a NUL character"}
    arguments, path_error = _restrict_file_paths(arguments, data_root)
    if path_error:
        return {"error": path_error}

    # mcp_stdin 参数：值经 stdin 传入，命令行该参数传 "-"
    stdin_fields = [name for name, field in spec.inputs.items() if field.get("mcp_stdin") and name in arguments]
    cli_arguments = dict(arguments)
    stdin_payload = None
    if stdin_fields:
        field_name = stdin_fields[0]
        raw = arguments[field_name]
        stdin_payload = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        cli_arguments[field_name] = "-"
    args = [sys.executable, str(spec.script), *_cli_args(spec, cli_arguments)]
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        result = subprocess.run(
            args,
            cwd=_wireless_root(),
            env=env,
            shell=False,
            capture_output=True,
            input=stdin_payload,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"{spec.name} exceeded {timeout:g} seconds"}
    except OSError as exc:
        return {"error": f"could not start {spec.name}: {exc.strerror or exc}"}

    if len(result.stdout.encode("utf-8")) > MAX_OUTPUT_BYTES:
        return {"error": f"{spec.name} output exceeded {MAX_OUTPUT_BYTES} bytes"}
    try:
        output = json.loads(result.stdout, parse_constant=lambda value: value)
    except json.JSONDecodeError:
        return {"error": f"{spec.name} did not return one JSON value"}
    if result.returncode != 0:
        message = output.get("error") if isinstance(output, dict) else None
        return {"error": str(message or f"{spec.name} exited with code {result.returncode}")}
    if not isinstance(output, dict):
        return {"error": f"{spec.name} returned a non-object JSON value"}
    return output
