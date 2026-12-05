"""Offline end-to-end model tool calls through the request manager."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from test_regressions import IsolatedTest, SERVICES, OTHER, ai_agent, config
import action_manager
import provider_router


def completion(text=None, calls=()):
    return NS(choices=[NS(message=NS(content=text, tool_calls=list(calls)), finish_reason="tool_calls" if calls else "stop")])


def call(name, args, ident):
    return NS(id=ident, function=NS(name=name, arguments=json.dumps(args)))


class ActionManagerTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.client = Mock()
        self.generate = self.client.chat.completions.create
        self.attempts = []

        def run(capability, gemini, compatible, **kwargs):
            self.assertEqual(capability, "tools")
            self.attempts.append("gemini")
            try:
                return gemini("first")
            except provider_router.UnsafeToReplay:
                raise
            except Exception:
                self.attempts.append("openai")
                return compatible("openai", "second", self.client)

        self.stack.enter_context(patch.object(provider_router, "run", side_effect=run))
        self.gemini = Mock()
        self.gemini.send_message.side_effect = TimeoutError()
        self.stack.enter_context(patch.object(ai_agent, "get_or_create_chat_session", return_value=self.gemini))

    def test_manager_switches_early_and_delegates_to_two_domains(self):
        SERVICES["tasks"].add_task("Read chapter 1")
        SERVICES["notes"].add_note("Class at 9")
        self.generate.side_effect = [completion(calls=[call("list_tasks", {}, "a")]),
                                     completion(calls=[call("list_notes", {}, "b")]),
                                     completion("Attend class at 9, then read chapter 1.")]
        with self.assertLogs("YoBotManager", level="INFO") as logs:
            answer = ai_agent.query_agent("Review my pending tasks and notes and organize my day", "123")
        self.assertIn("read chapter 1", answer.lower())
        self.assertEqual(self.attempts, ["gemini", "openai"])
        transcript = self.generate.call_args.kwargs["messages"]
        recorded = [m["content"] for m in transcript if m["role"] == "tool"]
        self.assertIn("Read chapter 1", recorded[0])
        self.assertIn("Class at 9", recorded[1])
        self.assertIn("tasks", str(logs.output))
        self.assertIn("notes", str(logs.output))
        self.assertNotIn("chapter", str(logs.output))

    def test_completed_write_survives_model_failure_and_telegram_redelivery(self):
        self.generate.side_effect = [completion(calls=[call("add_task", {"title": "Pay dues"}, "a")]), TimeoutError()]
        answer = ai_agent.query_agent("Add a task to pay dues", "456")
        self.assertIn("Pay dues", answer)
        self.assertEqual(ai_agent.query_agent("Add a task to pay dues", "456"), answer)
        self.assertEqual(len(SERVICES["tasks"].list_tasks()), 1)
        self.assertEqual(self.generate.call_count, 2)

    def test_provider_cannot_publish_a_model_only_success(self):
        self.generate.return_value = completion("I added a task.")
        answer = ai_agent.query_agent("Add a task to buy milk", "789")
        self.assertNotIn("I added a task", answer)
        self.assertEqual(SERVICES["tasks"].list_tasks(), [])

    def test_repeat_call_and_followup_model_do_not_write_a_second_time(self):
        self.generate.side_effect = [
            completion(calls=[call("add_task", {"title": "Pay dues"}, "a")]),
            completion(calls=[call("add_task", {"title": "Pay dues"}, "b")]),
            completion("I sent your boss a message too."),
        ]
        answer = ai_agent.query_agent("Add a task to pay dues", "987")
        self.assertIn("Pay dues", answer)
        self.assertNotIn("your boss", answer)
        self.assertEqual(len(SERVICES["tasks"].list_tasks()), 1)

    def test_guest_cannot_inject_admin_identity_or_select_private_tool(self):
        with config.user_context(OTHER), patch.object(ai_agent.google_accounts, "connected", return_value=False):
            self.generate.side_effect = [completion(calls=[call("get_clipboard", {}, "bad")])] * 8
            ai_agent.query_agent("Look up my data", "654")
        schemas = self.generate.call_args.kwargs["tools"]
        self.assertNotIn("get_clipboard", [s["function"]["name"] for s in schemas])
        self.assertNotIn("user_id", json.dumps(schemas))

    def test_unauthorized_deletion_is_never_dispatched(self):
        task = SERVICES["tasks"].add_task("Keep me")
        self.generate.side_effect = [completion(calls=[call("delete_task", {"task_id": task["id"]}, "a")]),
                                     completion("Deleted.")]
        ai_agent.query_agent("Review my tasks", "700")
        self.assertEqual(len(SERVICES["tasks"].list_tasks()), 1)
