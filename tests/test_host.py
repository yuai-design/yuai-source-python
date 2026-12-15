import unittest

from yuai_source import (
    Route,
    SourceBinding,
    Target,
    YuaiHost,
    compile_source,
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
