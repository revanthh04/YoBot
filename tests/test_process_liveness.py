"""Exercise process probes without booting real accounts or model clients."""
import ast
import io
import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from urllib.parse import urlsplit
import os


class ProcessLivenessTests(unittest.TestCase):
    def handler(self, path, storage):
        source = Path(__file__).resolve().parents[1] / "bot.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        probe = next(n for n in tree.body if isinstance(n, ast.ClassDef)
                     and n.name == "HealthCheckHandler")
        env = dict(BaseHTTPRequestHandler=BaseHTTPRequestHandler, urlsplit=urlsplit,
                   sheets_store=SimpleNamespace(health_status=storage),
                   os=os, json=json, last_checkin_tick=0)
        exec(compile(ast.Module(body=[probe], type_ignores=[]), str(source), "exec"), env)
        cls = env["HealthCheckHandler"]
        handler = cls.__new__(cls)
        handler.path = path
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        return handler

    def test_livez_get_does_not_claim_storage_is_ready(self):
        storage = Mock(side_effect=AssertionError("liveness checked storage"))
        handler = self.handler("/livez", storage)
        handler.do_GET()
        handler.send_response.assert_called_once_with(200)
        self.assertEqual(json.loads(handler.wfile.getvalue()), {"status": "alive"})

    def test_livez_head_has_no_body(self):
        storage = Mock(side_effect=AssertionError("liveness checked storage"))
        handler = self.handler("/livez", storage)
        handler.do_HEAD()
        handler.send_response.assert_called_once_with(200)
        self.assertEqual(handler.wfile.getvalue(), b"")

    def test_current_probe_keeps_503_when_storage_is_not_ready(self):
        storage = Mock(return_value={"enabled": True, "ready": False})
        for method in ("do_GET", "do_HEAD"):
            handler = self.handler("/", storage)
            getattr(handler, method)()
            handler.send_response.assert_called_once_with(503)
