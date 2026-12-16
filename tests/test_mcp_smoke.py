import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from mcp_smoke.cli import main
from mcp_smoke.core import run_smoke, schema_problems

SERVER = str(Path(__file__).parent / "fake_server.py")


def statuses(rep):
    return {(c.name, c.status) for c in rep.checks}


class SmokeTests(unittest.TestCase):
    def test_good_server(self):
        rep = run_smoke([sys.executable, SERVER, "good"], timeout=5, call=("echo", {"message": "hi"}))
        self.assertTrue(rep.ok, rep.checks)
        self.assertEqual([t["name"] for t in rep.tools], ["echo", "add"])  # both pages
        self.assertEqual(rep.prompts, [{"name": "greet"}])
        self.assertEqual(rep.call_result["content"][0]["text"], "hi")
        self.assertIn(("stdout-clean", "pass"), statuses(rep))
        self.assertEqual(rep.server_info["name"], "fake")

    def test_bad_server(self):
        rep = run_smoke([sys.executable, SERVER, "bad"], timeout=5)
        self.assertFalse(rep.ok)
        s = statuses(rep)
        self.assertIn(("stdout-clean", "fail"), s)
        self.assertIn(("tool-schema", "fail"), s)
        self.assertIn(("tool-name", "fail"), s)  # duplicate
        self.assertIn(("tool-name", "warn"), s)  # bad chars
        self.assertIn(("tool-description", "warn"), s)

    def test_failing_call(self):
        rep = run_smoke([sys.executable, SERVER, "good"], timeout=5, call=("add", {"a": 1, "b": 2}))
        self.assertIn(("tools/call", "fail"), statuses(rep))

    def test_crash_reports_stderr(self):
        rep = run_smoke([sys.executable, SERVER, "crash"], timeout=5)
        self.assertFalse(rep.ok)
        self.assertIn("exited", rep.checks[0].detail)
        self.assertIn("missing API_KEY", rep.stderr_tail)

    def test_missing_binary(self):
        rep = run_smoke(["definitely-not-a-real-binary-xyz"], timeout=2)
        self.assertEqual(rep.checks[0].name, "start")

    def test_timeout(self):
        rep = run_smoke([sys.executable, SERVER, "hang"], timeout=1)
        self.assertIn(("ping", "warn"), statuses(rep))


class SchemaTests(unittest.TestCase):
    def test_problems(self):
        self.assertEqual(schema_problems({"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}), [])
        p = schema_problems({"type": "object", "properties": {"a": {"type": "str"}}, "required": ["b"]})
        self.assertEqual(len(p), 2)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(list(args))
        return code, buf.getvalue()

    def test_cli_command(self):
        code, out = self.run_cli("--json", "--timeout", "5", "--", sys.executable, SERVER, "good")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["server"]["ok"])

    def test_cli_config(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"mcpServers": {
                "ok": {"command": sys.executable, "args": [SERVER, "good"]},
                "broken": {"command": sys.executable, "args": [SERVER, "bad"]},
                "remote": {"url": "https://example.com/mcp"},
            }}, f)
        code, out = self.run_cli("--config", f.name, "--timeout", "5")
        self.assertEqual(code, 1)
        self.assertIn("1/2 server(s) passed; failed: broken", out)
        code, _ = self.run_cli("--config", f.name, "--server", "ok", "--timeout", "5")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
