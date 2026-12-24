"""``pokegent mcp``: the bridge as MCP tools over stdio, for any harness that speaks MCP.

JSON-RPC 2.0, one message per line. Standard library only, and it holds no game state: it can be
started before the game, survive its restarts and run on another OS than the emulator.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, BinaryIO

from pokegent.agent.client import DEFAULT_PORT, Bridge, BridgeError, has_frame, needs_eyes
from pokegent.agent.view import GUIDE, OBJECTIVE_HELP, render

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
KINDS = ["reach", "talk", "fight", "collect", "shop", "heal", "dex", "train", "hold", "team-prep"]


def _tool(name: str, description: str, properties: dict | None = None,
          required: tuple[str, ...] = (), *, read_only: bool = True) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties or {},
                        "required": list(required), "additionalProperties": False},
        "annotations": {"readOnlyHint": read_only, "openWorldHint": False},
    }


_TEXT = {"type": "string"}
TOOLS = [
    _tool("observe", "Read the open decision: result of the last action, state and options. "
          "Use it to start; afterwards `act` already returns the next decision. Text with nothing "
          "to choose is paged through first.",
          {"all": {"type": "boolean",
                   "description": "also list legal options hidden as unhelpful"}},
          read_only=False),
    _tool("act", "Choose one offered option, wait until it is done, and get its verified result "
          "with the next decision.",
          {"frame": {**_TEXT, "description": "the frame id you decided on"},
           "option": {**_TEXT, "description": "an option id of that frame, copied exactly, or one "
                       "of its also_accepted forms with the blanks filled in"}},
          ("frame", "option"), read_only=False),
    _tool("set_objective", "Set what to work towards; the route to it is planned and marked.\n"
          + OBJECTIVE_HELP,
          {"kind": {"type": "string", "enum": KINDS},
           "target": {"type": ["object", "string"], "description": "fields for this kind, "
                      "or just the name of its person, item, Pokémon or map"},
           "why": {**_TEXT, "description": "one sentence"},
           "success_probes": {"type": "array", "items": {"type": "object"},
                              "description": "optional RAM facts that prove completion"}},
          ("kind",), read_only=False),
    _tool("clear_objective", "Remove the active objective.", read_only=False),
    _tool("briefing", "Party, bag, badges, position and progress, for planning."),
    _tool("screenshot", "The current screen as an image. Unclear screens come with it anyway."),
    _tool("save", "Keep this moment of the game under a name, for example before a hard fight. "
          "The person at the keyboard can start from it again.",
          {"name": _TEXT}, ("name",), read_only=False),
    _tool("interrupt", "Stop the running action at its next safe point.",
          {"end_run": {"type": "boolean",
                       "description": "while a decision is open: end the run and save"}},
          read_only=False),
]


def _text(value: str, *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": value}], "isError": error}


def _picture(bridge: Bridge) -> dict[str, Any]:
    data = base64.b64encode(bridge.screenshot()).decode("ascii")
    return {"type": "image", "data": data, "mimeType": "image/png"}


def _view(bridge: Bridge, answer: dict[str, Any]) -> dict[str, Any]:
    """The decision as text, with the screen when only the screen explains it."""
    result = _text(render(answer))
    if needs_eyes(answer):
        try:
            result["content"].append(_picture(bridge))
        except BridgeError:
            pass  # the text alone is still a complete decision
    return result


def call(bridge: Bridge, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "observe":
        return _view(bridge, bridge.frame(all_options=args.get("all") is True, auto=True))
    if name == "act":
        answer = bridge.act(str(args["frame"]), str(args["option"]), auto=True)
        if answer.get("accepted"):
            return _view(bridge, answer.get("next") or {})
        text = render(answer.get("next") or {})
        return _text(f"REFUSED, nothing was pressed: {answer.get('error')}\n{text}", error=True)
    if name == "set_objective":
        before = bridge.frame(wait=0).get("frame_id")
        answer = bridge.set_objective(
            str(args["kind"]), args.get("target"), rationale=str(args.get("why") or ""),
            success_probes=args.get("success_probes"),
        )
        if answer.get("accepted"):
            return _text("Objective set.\n" + render(bridge.frame_after(before)))
        why = answer.get("reason") or answer.get("error") or "no reason given"
        return _text(f"Objective refused, nothing changed. {why}", error=True)
    if name == "screenshot":
        return {"content": [_picture(bridge)], "isError": False}
    if name == "save":
        return _text(f"Saved as {bridge.save(str(args['name']))['name']!r}.")
    if name == "interrupt" and not args.get("end_run") and has_frame(bridge.frame(wait=0)):
        return _text("No action is running, a decision is open. Ending the run here takes "
                     "end_run.", error=True)
    plain = {"clear_objective": bridge.clear_objective, "briefing": bridge.briefing,
             "interrupt": bridge.interrupt}
    return _text(json.dumps(plain[name](), ensure_ascii=False, separators=(",", ":")))


def add_shell_parser(sub: Any) -> None:
    """``pokegent agent ...``: the same tools for a harness that only has a shell."""
    parser = sub.add_parser("agent", help="Play from a shell: the MCP tools as short commands")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="agent bridge port")
    parser.add_argument("--player", default=os.environ.get("POKEGENT_PLAYER", ""), metavar="NAME",
                        help="your model or harness, for `pokegent runs` (or POKEGENT_PLAYER)")
    tools = parser.add_subparsers(dest="tool", required=True)
    tools.add_parser("guide", help="how to play; read this first")
    observe = tools.add_parser("observe", help="read the open decision")
    observe.add_argument("--all", action="store_true", help="also list hidden legal options")
    act = tools.add_parser("act", help="choose an option and get its result and the next decision")
    act.add_argument("frame", help="the frame id you decided on")
    act.add_argument("option", help="an option id of that frame, or one of its also_accepted forms")
    objective = tools.add_parser("objective", help="set the objective", epilog=OBJECTIVE_HELP)
    objective.add_argument("kind", choices=KINDS)
    objective.add_argument("target", nargs="*", metavar="NAME | KEY=VALUE",
                           help="the person, item or map, or keys: npc=Brock map=Pewter City")
    objective.add_argument("--why", default="")
    objective.add_argument(
        "--success-probe", action="append", default=[], metavar="JSON",
        help="a success probe (object or list) as JSON, @FILE, or - for stdin; repeatable")
    for name in ("clear_objective", "briefing"):
        tools.add_parser(name)
    interrupt = tools.add_parser("interrupt", help="stop the running action")
    interrupt.add_argument("--end-run", action="store_true",
                           help="while a decision is open: end the run and save")
    save = tools.add_parser("save", help="keep this moment of the game under a name")
    save.add_argument("name")
    screenshot = tools.add_parser("screenshot")
    screenshot.add_argument("file", help="PNG file to write")


def read_target(words: list[str]) -> dict[str, Any]:
    """``KEY=VALUE`` words. A word without ``=`` belongs to the value before it, so that
    ``map=Route 24`` needs no quotes; in front of every key it names what the kind is about."""
    target: dict[str, str] = {}
    key = "name"
    for word in words:
        name, equals, value = word.partition("=")
        if equals:
            key = name.strip()
            target[key] = value
        else:
            target[key] = f"{target[key]} {word}" if key in target else word
    return {key: int(value) if value.isdigit() else value for key, value in target.items()}


def read_probes(values: list[str]) -> list[dict[str, Any]]:
    """The probes of ``--success-probe``. Only the JSON shape is checked; the run does the rest."""
    probes: list[Any] = []
    for value in values:
        try:
            if value == "-":
                text = sys.stdin.buffer.read().decode("utf-8-sig")
            elif value.startswith("@"):
                with open(value[1:], encoding="utf-8-sig") as source:
                    text = source.read()
            else:
                text = value
            parsed = json.loads(text)
        except (OSError, ValueError) as exc:
            raise ValueError(f"--success-probe {value!r} is not readable JSON: {exc}") from None
        probes += parsed if isinstance(parsed, list) else [parsed]
    if not all(isinstance(probe, dict) for probe in probes):
        raise ValueError("--success-probe takes a JSON object or a list of objects")
    return probes


def shell(args: Any) -> int:
    bridge = Bridge(args.port, player=args.player)
    values = vars(args)
    try:
        if args.tool == "guide":
            print(f"{GUIDE}\n\nObjectives. {OBJECTIVE_HELP}")
            return 0
        if args.tool == "screenshot":
            with open(args.file, "wb") as output:
                output.write(bridge.screenshot())
            return 0
        if args.tool == "objective":
            values = {"kind": args.kind, "target": read_target(args.target), "why": args.why,
                      "success_probes": read_probes(args.success_probe)}
        tool = "set_objective" if args.tool == "objective" else args.tool
        result = call(bridge, tool, values)
    except (BridgeError, ValueError) as exc:
        result = _text(str(exc), error=True)
    text = result["content"][0]["text"]
    sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
    return 1 if result["isError"] else 0


def handle(bridge: Bridge, message: Any) -> dict[str, Any] | None:
    """The response to one JSON-RPC message; ``None`` for a notification."""
    if message is None:
        return _error(None, -32700, "parse error")
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        return _error(None, -32600, "invalid request")
    if "id" not in message:
        return None
    key, method = message["id"], message["method"]
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method == "initialize":
        from pokegent.cli import __version__

        asked = params.get("protocolVersion")
        client = params.get("clientInfo")
        if not bridge.player and isinstance(client, dict):
            bridge.player = str(client.get("name") or "")[:80]
        result: dict[str, Any] = {
            "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "pokegent", "version": __version__},
            "instructions": GUIDE,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        tool = next((t for t in TOOLS if t["name"] == params.get("name")), None)
        if tool is None:
            return _error(key, -32602, f"unknown tool {params.get('name')!r}")
        args = params.get("arguments") or {}
        missing = [k for k in tool["inputSchema"]["required"]
                   if not isinstance(args, dict) or k not in args]
        if missing:
            result = _text(f"missing arguments: {', '.join(missing)}", error=True)
        else:
            try:
                result = call(bridge, tool["name"], args)
            except BridgeError as exc:
                result = _text(str(exc), error=True)
            except Exception as exc:  # one bad answer must not end the harness session
                result = _text(f"{type(exc).__name__}: {exc}", error=True)
    else:
        return _error(key, -32601, f"unknown method {method!r}")
    return {"jsonrpc": "2.0", "id": key, "result": result}


def _error(key: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": key, "error": {"code": code, "message": message}}


def serve(bridge: Bridge, source: BinaryIO | None = None, sink: BinaryIO | None = None) -> int:
    # Bytes, not text streams: the protocol is UTF-8 with "\n" on every platform.
    source, sink = source or sys.stdin.buffer, sink or sys.stdout.buffer
    writing = threading.Lock()

    def answer(message: Any) -> None:
        reply = handle(bridge, message)
        if reply is not None:
            with writing:
                sink.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
                sink.flush()

    # One after the other, except an interrupt: it is about the action that is running.
    with ThreadPoolExecutor(1) as in_order:
        waiting = []
        for line in source:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except ValueError:
                message = None
            if _is_interrupt(message):
                answer(message)
            else:
                waiting = [*(one for one in waiting if not one.done()),
                           in_order.submit(answer, message)]
        for one in waiting:
            one.result()
    return 0


def _is_interrupt(message: Any) -> bool:
    params = message.get("params") if isinstance(message, dict) else None
    return isinstance(params, dict) and params.get("name") == "interrupt"
