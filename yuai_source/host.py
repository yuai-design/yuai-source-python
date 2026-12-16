from __future__ import annotations

import base64
import ctypes
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from .ffi import load_lib, take_c_bytes, take_c_string

Handler = Callable[[dict[str, Any]], Any]


@dataclass(frozen=True)
class Route:
    path: str = "/"
    params: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps({"path": self.path, "params": self.params})


@dataclass(frozen=True)
class Target:
    port: str = "web"
    form: str = "desktop"
    scheme: str = "light"
    width: int = 1280
    capabilities: tuple[str, ...] = ("hover", "pointer", "rich_layout")

    def to_json(self) -> str:
        return json.dumps(
            {
                "port": self.port,
                "form": self.form,
                "scheme": self.scheme,
                "width": self.width,
                "capabilities": list(self.capabilities),
            }
        )


@dataclass
class SourceBinding:
    queries: dict[str, Handler] = field(default_factory=dict)
    streams: dict[str, Handler] = field(default_factory=dict)
    commands: dict[str, Handler] = field(default_factory=dict)

    def query(self, name: str, fn: Handler) -> SourceBinding:
        self.queries[name] = fn
        return self

    def stream(self, name: str, fn: Handler) -> SourceBinding:
        self.streams[name] = fn
        return self

    def command(self, name: str, fn: Handler) -> SourceBinding:
        self.commands[name] = fn
        return self


@dataclass(frozen=True)
class YuaiNode:
    id: int
    kind: str
    tag: str | None = None
    text: str | None = None
    style_id: str | None = None
    extra_style_ids: list[str] = field(default_factory=list)
    style_props: dict[str, str] = field(default_factory=dict)
    attrs: dict[str, str] = field(default_factory=dict)
    props: dict[str, Any] = field(default_factory=dict)
    events: list[str] = field(default_factory=list)
    children: list[YuaiNode] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> YuaiNode:
        return cls(
            id=int(data.get("id", 0)),
            kind=str(data.get("kind", "element")),
            tag=data.get("tag"),
            text=data.get("text"),
            style_id=data.get("style_id"),
            extra_style_ids=list(data.get("extra_style_ids") or []),
            style_props=dict(data.get("style_props") or {}),
            attrs=dict(data.get("attrs") or {}),
            props=dict(data.get("props") or {}),
            events=list(data.get("events") or []),
            children=[cls.from_dict(c) for c in (data.get("children") or [])],
        )

    def inline_text(self) -> str:
        if self.kind == "text":
            return self.text or ""
        return " ".join(filter(None, (c.inline_text() for c in self.children)))


@dataclass(frozen=True)
class Listener:
    listener_id: str
    kind: str
    spec: str | None = None


@dataclass(frozen=True)
class TreeSnapshot:
    nodes: list[YuaiNode]
    styles: dict[str, dict[str, str]]
    style_states: dict[str, dict[str, dict[str, str]]]
    theme: dict[str, str]
    active_listeners: list[Listener]

    @classmethod
    def from_json(cls, raw: str) -> TreeSnapshot:
        data = json.loads(raw)
        return cls(
            nodes=[YuaiNode.from_dict(n) for n in data.get("nodes", [])],
            styles=data.get("styles", {}),
            style_states=data.get("style_states", {}),
            theme=data.get("theme", {}),
            active_listeners=[
                Listener(l["listener_id"], l["kind"], l.get("spec"))
                for l in data.get("active_listeners", [])
            ],
        )

    def resolve_styles(self, node: YuaiNode) -> dict[str, str]:
        merged: dict[str, str] = {}
        if node.style_id and node.style_id in self.styles:
            merged.update(self.styles[node.style_id])
        for extra in node.extra_style_ids:
            if extra in self.styles:
                merged.update(self.styles[extra])
        for k, v in node.style_props.items():
            merged[k.split("--")[-1]] = v
        return merged


def compile_source(source: str) -> bytes:
    lib = load_lib()
    raw = source.encode("utf-8")
    out_len = ctypes.c_size_t(0)
    ptr = lib.yuai_compile(raw, len(raw), ctypes.byref(out_len))
    if not ptr:
        raise ValueError("Failed to compile Yuai source")
    return take_c_bytes(lib, ptr, out_len.value)


def sign_snapshot(snapshot: bytes, secret: bytes) -> bytes:
    lib = load_lib()
    out_len = ctypes.c_size_t(0)
    ptr = lib.yuai_snapshot_sign(snapshot, len(snapshot), secret, len(secret), ctypes.byref(out_len))
    if not ptr:
        raise ValueError("Failed to sign snapshot")
    return take_c_bytes(lib, ptr, out_len.value)


def verify_snapshot(signed: bytes, secret: bytes) -> bytes:
    lib = load_lib()
    out_len = ctypes.c_size_t(0)
    ptr = lib.yuai_snapshot_verify(signed, len(signed), secret, len(secret), ctypes.byref(out_len))
    if not ptr:
        raise ValueError("Snapshot verification failed")
    return take_c_bytes(lib, ptr, out_len.value)


def format_sse_frame(response: dict[str, Any]) -> str:
    """Format a `yuai-wire/v1` `BridgeResponse` dict as an SSE frame (`event: yuai`)."""
    return f"event: yuai\ndata: {json.dumps(response)}\n\n"


class StreamHub:
    """Thread-safe broadcast hub for real-time `BridgeResponse` push streaming."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next_id = 0
        self._clients: dict[int, Callable[[dict[str, Any]], Any]] = {}

    def subscribe(self, listener: Callable[[dict[str, Any]], Any]) -> int:
        with self._lock:
            self._next_id += 1
            client_id = self._next_id
            self._clients[client_id] = listener
            return client_id

    def unsubscribe(self, client_id: int) -> None:
        with self._lock:
            self._clients.pop(client_id, None)

    def _broadcast(self, response: dict[str, Any]) -> int:
        with self._lock:
            listeners = list(self._clients.values())
        for listener in listeners:
            listener(response)
        return len(listeners)

    def push_stream_delta(
        self, demand_id: str, op: str = "delta", value: Any = None
    ) -> int:
        return self._broadcast(
            {
                "type": "stream_delta",
                "demand_id": demand_id,
                "op": op or "delta",
                "value": value,
            }
        )

    def invalidate(self, demands: list[str]) -> int:
        return self._broadcast({"type": "invalidate", "demands": list(demands)})


class YuaiHost:
    """Pure Python source host driving the Rust Yuai bytecode VM via ctypes FFI."""

    def __init__(
        self,
        bundle: bytes,
        route: Route | None = None,
        target: Target | None = None,
        sources: dict[str, SourceBinding] | None = None,
    ) -> None:
        self._lib = load_lib()
        self._bundle = bundle
        self._sources = sources or {}
        out_batch = ctypes.c_void_p(0)
        route_bytes = (route or Route()).to_json().encode("utf-8")
        target_bytes = (target or Target()).to_json().encode("utf-8")
        handle = self._lib.yuai_vm_init_with_target(
            bundle, len(bundle), route_bytes, target_bytes, ctypes.byref(out_batch)
        )
        if not handle:
            raise RuntimeError("Failed to initialize Yuai VM")
        self._handle: int | None = handle
        init_json = take_c_string(self._lib, out_batch.value)
        if init_json:
            self._resolve_batch(init_json)

    def __enter__(self) -> YuaiHost:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._handle:
            self._lib.yuai_vm_free(self._handle)
            self._handle = None

    def send_user_event(self, node_id: int, event: str, payload: Any = None) -> None:
        self._dispatch_obj(
            {"type": "user_event", "node_id": node_id, "event": event, "payload": payload}
        )

    def send_host_event(self, listener_id: str, payload: Any = None) -> None:
        self._dispatch_obj(
            {"type": "host_event", "listener_id": listener_id, "payload": payload}
        )

    def push_stream_delta(
        self, demand_id: str, op: str = "delta", value: Any = None
    ) -> None:
        self._dispatch_obj(
            {
                "type": "stream_delta",
                "demand_id": demand_id,
                "op": op or "delta",
                "value": value,
            }
        )

    def set_target(self, target: Target) -> None:
        self._ensure_open()
        ptr = self._lib.yuai_vm_set_target(self._handle, target.to_json().encode("utf-8"))
        batch = take_c_string(self._lib, ptr)
        if batch:
            self._resolve_batch(batch)

    def tree_snapshot(self) -> TreeSnapshot:
        self._ensure_open()
        raw = take_c_string(self._lib, self._lib.yuai_vm_tree_json(self._handle))
        if not raw:
            raise RuntimeError("Failed to read tree_json")
        return TreeSnapshot.from_json(raw)

    def stats(self) -> dict[str, int]:
        self._ensure_open()
        raw = take_c_string(self._lib, self._lib.yuai_vm_stats_json(self._handle))
        return json.loads(raw) if raw else {}

    def snapshot(self) -> bytes:
        self._ensure_open()
        out_len = ctypes.c_size_t(0)
        ptr = self._lib.yuai_vm_snapshot(self._handle, ctypes.byref(out_len))
        return take_c_bytes(self._lib, ptr, out_len.value)

    def handoff(
        self,
        secret: bytes | str,
        bundle_url: str,
        bridge_url: str,
        mode: str = "hydrate",
    ) -> dict[str, Any]:
        secret_bytes = secret.encode("utf-8") if isinstance(secret, str) else secret
        snap = self.snapshot()
        signed = sign_snapshot(snap, secret_bytes)
        return {
            "version": 1,
            "bundle_url": bundle_url,
            "snapshot": base64.b64encode(signed).decode("ascii"),
            "bridge_url": bridge_url,
            "mode": mode or "hydrate",
        }

    def handle_bridge_batch(
        self, requests_or_envelope: dict[str, Any] | list[dict[str, Any]]
    ) -> dict[str, list[dict[str, Any]]]:
        requests = (
            requests_or_envelope.get("requests", [])
            if isinstance(requests_or_envelope, dict)
            else list(requests_or_envelope)
        )
        responses: list[dict[str, Any]] = []
        for req in requests:
            op = req.get("op")
            if op in ("subscribe", "refresh"):
                source_name = req.get("source", "")
                query_name = req.get("query", "")
                demand_id = req.get("demand_id", "")
                args = req.get("args") or {}
                src = self._sources.get(source_name)
                if not src:
                    fn = None
                elif req.get("kind") == "stream":
                    fn = src.streams.get(query_name, src.queries.get(query_name))
                else:
                    fn = src.queries.get(query_name, src.streams.get(query_name))
                if fn is None:
                    ok, val = False, f"Unbound query {source_name}.{query_name}"
                else:
                    try:
                        val, ok = fn(args), True
                    except Exception as exc:
                        val, ok = str(exc), False
                responses.append(
                    {
                        "type": "data_result",
                        "demand_id": demand_id,
                        "ok": ok,
                        "value": val,
                    }
                )
            elif op == "command":
                source_name = req.get("source", "")
                command_name = req.get("command", "")
                command_id = req.get("command_id", 0)
                args = req.get("args") or {}
                src = self._sources.get(source_name)
                fn = src.commands.get(command_name) if src else None
                if fn is None:
                    ok, val = False, f"Unbound command {source_name}.{command_name}"
                else:
                    try:
                        val, ok = fn(args), True
                    except Exception as exc:
                        val, ok = str(exc), False
                responses.append(
                    {
                        "type": "command_result",
                        "command_id": command_id,
                        "ok": ok,
                        "value": val,
                    }
                )
        return {"responses": responses}

    def _ensure_open(self) -> None:
        if not self._handle:
            raise RuntimeError("YuaiHost is closed")

    def _dispatch_raw(self, payload_json: str) -> str | None:
        self._ensure_open()
        ptr = self._lib.yuai_vm_dispatch(self._handle, payload_json.encode("utf-8"))
        return take_c_string(self._lib, ptr)

    def _dispatch_obj(self, obj: dict[str, Any]) -> None:
        batch = self._dispatch_raw(json.dumps(obj))
        if batch:
            self._resolve_batch(batch)

    def _resolve_batch(self, initial_json: str) -> None:
        current = initial_json
        for _ in range(8):
            batch = json.loads(current)
            next_json: str | None = None

            for cmd in batch.get("commands", []):
                src = self._sources.get(cmd["source"])
                fn = src.commands.get(cmd["command"]) if src else None
                if fn is None:
                    ok, val = False, f"Unbound command {cmd['source']}.{cmd['command']}"
                else:
                    try:
                        val, ok = fn(cmd.get("args", {})), True
                    except Exception as exc:
                        val, ok = str(exc), False
                next_json = self._dispatch_raw(
                    json.dumps(
                        {
                            "type": "command_result",
                            "command_id": cmd["command_id"],
                            "ok": ok,
                            "value": val,
                        }
                    )
                )

            for d in batch.get("demands", []):
                if d.get("op") not in ("subscribe", "refresh"):
                    continue
                src = self._sources.get(d["source"])
                if not src:
                    continue
                fn = (
                    src.streams.get(d["query"], src.queries.get(d["query"]))
                    if d.get("kind") == "stream"
                    else src.queries.get(d["query"])
                )
                if fn is None:
                    continue
                try:
                    val, ok = fn(d.get("args", {})), True
                except Exception as exc:
                    val, ok = str(exc), False
                next_json = self._dispatch_raw(
                    json.dumps(
                        {
                            "type": "data_result",
                            "demand_id": d["demand_id"],
                            "ok": ok,
                            "value": val,
                        }
                    )
                )

            if not next_json:
                break
            current = next_json
