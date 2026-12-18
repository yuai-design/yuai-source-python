import base64
import json
import unittest

from yuai_source import (
    Route,
    SourceBinding,
    StreamHub,
    Target,
    YuaiHost,
    compile_source,
    format_sse_frame,
    sign_snapshot,
    verify_snapshot,
)
from yuai_source.codegen import generate_python


def find_tag(nodes, tag):
    for n in nodes:
        if n.tag == tag:
            return n.id
        found = find_tag(n.children, tag)
        if found is not None:
            return found
    return None


class TestYuaiSourcePython(unittest.TestCase):
    def test_end_to_end_ffi_host_and_signing(self):
        src = """
use generic.*
source Metrics {
  query summary(env: String) : String
  command reset(env: String) : Result(String, String) invalidates [summary]
}

component Main {
  fun render {
    <Column>
      {when Metrics.summary(env: "prod") {
        Ready(msg) => <Text>{msg}</Text>
      }}
      <Button onClick={Metrics.reset(env: "prod")}>"Reset"</Button>
    </Column>
  }
}
"""
        bundle = compile_source(src)
        state = {"count": 42}
        sources = {
            "Metrics": SourceBinding()
            .query("summary", lambda args: f"{args['env']}:{state['count']}")
            .command("reset", lambda args: (state.update(count=0) or f"cleared:{args['env']}"))
        }

        with YuaiHost(bundle, Route("/"), Target(), sources) as host:
            tree = host.tree_snapshot()
            self.assertIn("prod:42", tree.nodes[0].inline_text())

            btn_id = find_tag(tree.nodes, "Button")
            self.assertIsNotNone(btn_id)
            host.send_user_event(btn_id, "click")

            tree2 = host.tree_snapshot()
            self.assertIn("prod:0", tree2.nodes[0].inline_text())

            snap = host.snapshot()
            signed = sign_snapshot(snap, b"top-secret")
            verified = verify_snapshot(signed, b"top-secret")
            self.assertEqual(verified, snap)

            env = host.handoff(b"top-secret", "/assets/app.ybc", "/_yuai/bridge")
            self.assertEqual(env["version"], 1)
            self.assertEqual(env["bundle_url"], "/assets/app.ybc")
            self.assertEqual(env["bridge_url"], "/_yuai/bridge")
            self.assertEqual(env["mode"], "hydrate")
            self.assertEqual(verify_snapshot(base64.b64decode(env["snapshot"]), b"top-secret"), snap)

            state["count"] = 10
            bridge_res = host.handle_bridge_batch(
                {
                    "requests": [
                        {
                            "op": "subscribe",
                            "demand_id": "d-1",
                            "source": "Metrics",
                            "query": "summary",
                            "args": {"env": "stage"},
                        },
                        {
                            "op": "command",
                            "command_id": 5,
                            "source": "Metrics",
                            "command": "reset",
                            "args": {"env": "stage"},
                        },
                        {
                            "op": "refresh",
                            "demand_id": "d-1",
                            "source": "Metrics",
                            "query": "summary",
                            "args": {"env": "stage"},
                        },
                        {"op": "unsubscribe", "demand_id": "d-1"},
                    ]
                }
            )
            self.assertEqual(
                bridge_res["responses"],
                [
                    {"type": "data_result", "demand_id": "d-1", "ok": True, "value": "stage:10"},
                    {"type": "command_result", "command_id": 5, "ok": True, "value": "cleared:stage"},
                    {"type": "data_result", "demand_id": "d-1", "ok": True, "value": "stage:0"},
                ],
            )

            # Real-time push streaming: push_stream_delta, format_sse_frame, StreamHub
            host.push_stream_delta("d-1", "append", {"msg": "live"})

            hub = StreamHub()
            seen_a = []
            seen_b = []
            cid_a = hub.subscribe(seen_a.append)
            cid_b = hub.subscribe(seen_b.append)

            self.assertEqual(hub.push_stream_delta("d-1", "append", "hello"), 2)
            self.assertEqual(len(seen_a), 1)
            self.assertEqual(len(seen_b), 1)
            self.assertEqual(
                seen_a[0],
                {"type": "stream_delta", "demand_id": "d-1", "op": "append", "value": "hello"},
            )

            sse = format_sse_frame(seen_a[0])
            self.assertTrue(sse.startswith("event: yuai\ndata: "))
            self.assertTrue(sse.endswith("\n\n"))
            parsed = json.loads(sse.removeprefix("event: yuai\ndata: ").removesuffix("\n\n"))
            self.assertEqual(parsed, seen_a[0])

            hub.unsubscribe(cid_b)
            self.assertEqual(hub.invalidate(["d-1", "d-2"]), 1)
            self.assertEqual(seen_a[1], {"type": "invalidate", "demands": ["d-1", "d-2"]})
            self.assertEqual(len(seen_b), 1)
            hub.unsubscribe(cid_a)
            self.assertEqual(hub.invalidate(["d-1"]), 0)

    def test_codegen_python(self):
        code = generate_python(
            {
                "enums": [{"name": "Status", "variants": ["Open", "Closed"]}],
                "schemas": [
                    {
                        "name": "Ticket",
                        "fields": [
                            {"name": "id", "ty": {"kind": "primitive", "name": "ID"}},
                            {"name": "status", "ty": {"kind": "enum", "name": "Status"}},
                        ],
                    }
                ],
                "sources": [
                    {
                        "name": "Tickets",
                        "queries": [
                            {
                                "name": "list",
                                "params": [],
                                "returns": {
                                    "kind": "list",
                                    "item": {"kind": "schema", "name": "Ticket"},
                                },
                            }
                        ],
                    }
                ],
            }
        )
        self.assertIn("class Status(str, Enum):", code)
        self.assertIn("class Ticket:", code)
        self.assertIn("def query_list(self) -> list[Ticket]: ...", code)


if __name__ == "__main__":
    unittest.main()
