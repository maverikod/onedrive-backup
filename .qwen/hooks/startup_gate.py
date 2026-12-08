#!/usr/bin/env python3
"""Enforce Qwen Code's startup tool order once this project's hooks are approved."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from uuid import UUID


STARTUP_FILES = (
    ".qwen/roles/common.yaml",
    ".qwen/roles/triggers.yaml",
    ".qwen/ops/session-checkpoint.yaml",
)
PROXY_TOOL = "mcp__mcp-proxy__call_server"
CHECKPOINT = "project_checkpoint_get"
PILOT_APPROVAL = "Разрешаю проверку контрольной точки"
RESET_EVENTS = {"SessionStart", "PostCompact", "SessionEnd"}


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}, ensure_ascii=False))


def read_admitted(root, event, relative):
    args = event.get("tool_input", {})
    path = args.get("file_path")
    return (
        event.get("tool_name") == "read_file"
        and type(path) is str
        and set(args) == {"file_path"}
        and (root / path).resolve() == root / relative
    )


def checkpoint_admitted(event, uuid):
    name, args = event.get("tool_name"), event.get("tool_input", {})
    if name == "tool_call" and args.get("name") == PROXY_TOOL:
        name, args = PROXY_TOOL, args.get("arguments")
    return name == PROXY_TOOL and args == {
        "server_id": "ai-formforge",
        "copy_number": 1,
        "command": CHECKPOINT,
        "params": {"project_uuid": uuid},
    }


def texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from texts(item)
    elif isinstance(value, dict):
        for key in ("llmContent", "content", "text"):
            if key in value:
                yield from texts(value[key])


def checkpoint_ok(response):
    for value in texts(response):
        try:
            result = json.loads(value)
        except ValueError:
            continue
        if isinstance(result, dict) and result.get("success") is True:
            inner = result.get("result")
            if isinstance(inner, dict) and inner.get("success") is True:
                return True
    return False


def project_uuid(root, pilot):
    if not pilot:
        entrypoint = root / "QWEN.md"
        if entrypoint.is_file():
            bindings = re.findall(
                r"^- CAS project ID: `([0-9a-f-]+)`$",
                entrypoint.read_text(encoding="utf-8"),
                flags=re.MULTILINE,
            )
            if len(bindings) > 1:
                raise ValueError("QWEN.md declares multiple project IDs")
            if bindings:
                return str(UUID(bindings[0]))
    origin = root / (".qwen/startup-pilot.json" if pilot else "projectid")
    identity = json.loads(origin.read_text(encoding="utf-8"))["id"]
    return str(UUID(identity))


def handle(root, event, state):
    kind = event["hook_event_name"]
    if event.get("agent_id"):
        return  # Task agents use their assigned read set after the orchestrator dispatches.
    if kind in RESET_EVENTS:
        state.clear()
        return
    step = state.get("step", 0)
    if step == len(STARTUP_FILES) + 1:
        return
    pilot = (root / ".qwen/startup-pilot.json").is_file()
    if kind == "UserPromptSubmit":
        if pilot and event.get("prompt") == PILOT_APPROVAL:
            state["pilot_approved"] = True
        return
    if kind == "Stop" and step < len(STARTUP_FILES):
        print(json.dumps({"decision": "block", "reason": f"Finish the Qwen startup reads. Next: {STARTUP_FILES[step]}"}))
        return
    if kind not in ("PreToolUse", "PostToolUse"):
        return
    if step < len(STARTUP_FILES):
        expected = STARTUP_FILES[step]
        if read_admitted(root, event, expected):
            if kind == "PostToolUse":
                original = (root / expected).read_text(encoding="utf-8").strip()
                if any(value.strip() == original for value in texts(event.get("tool_response"))):
                    state["step"] = step + 1
        elif kind == "PreToolUse":
            deny(f"Qwen startup gate: read {expected} in full with read_file before other tools.")
        return

    if pilot and not state.get("pilot_approved"):
        if kind == "PreToolUse":
            deny(f"Для read-only проверки дождись явной фразы пользователя: «{PILOT_APPROVAL}».")
        return
    if event.get("tool_name") == "tool_search" and event.get("tool_input") == {"query": f"select:{PROXY_TOOL}"}:
        return
    if checkpoint_admitted(event, project_uuid(root, pilot)):
        if kind == "PostToolUse" and checkpoint_ok(event.get("tool_response")):
            state["step"] = step + 1
    elif kind == "PreToolUse":
        deny(f"Qwen startup gate: only the configured Formforge {CHECKPOINT} is allowed until it succeeds.")


def main():
    event = json.load(sys.stdin)
    root = Path(os.environ["QWEN_PROJECT_DIR"]).resolve()
    runtime = Path(tempfile.gettempdir()) / f"qwen-startup-gate-{os.getuid()}"
    runtime.mkdir(mode=0o700, exist_ok=True)
    if runtime.is_symlink() or runtime.stat().st_uid != os.getuid() or runtime.stat().st_mode & 0o077:
        raise ValueError(f"unsafe Qwen startup state directory: {runtime}")
    key = hashlib.sha256(f"{root}\0{event['session_id']}".encode()).hexdigest()
    fd = os.open(runtime / key, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as state_file:
        fcntl.flock(state_file.fileno(), fcntl.LOCK_EX)
        previous = state_file.read()
        state = json.loads(previous) if previous else {}
        handle(root, event, state)
        state_file.seek(0)
        state_file.write(json.dumps(state))
        state_file.truncate()


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, TypeError, ValueError) as exc:
        print(f"Qwen startup gate failed: {exc}", file=sys.stderr)
        sys.exit(2)
