import ast
import asyncio
import unittest
from pathlib import Path
from unittest import mock

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import main
from app.main import app


ROOT = Path(__file__).resolve().parents[1]


def _route_paths(method):
    return {
        route.path
        for route in app.routes
        if isinstance(route, APIRoute) and method in (route.methods or set())
    }


class PaymentHoleTests(unittest.TestCase):
    def test_unauthenticated_payment_endpoints_are_removed(self):
        posts = _route_paths("POST")
        self.assertNotIn("/api/telegram/success", posts)
        self.assertNotIn("/api/telegram/precheckout", posts)

    def test_webhook_rejects_requests_when_no_secret_is_configured(self):
        fake_payment = {
            "message": {
                "from": {"id": 42},
                "chat": {"id": 42},
                "successful_payment": {
                    "invoice_payload": "saspro:monthly:42:x",
                    "currency": "XTR",
                    "total_amount": 2100,
                    "telegram_payment_charge_id": "fake",
                },
            }
        }
        client = TestClient(app)
        with mock.patch.object(main.settings, "telegram_webhook_secret", ""), \
                mock.patch.object(main, "process_telegram_update") as process:
            response = client.post("/api/telegram/webhook", json=fake_payment)
        self.assertEqual(response.status_code, 403)
        process.assert_not_called()

    def test_webhook_rejects_wrong_secret(self):
        client = TestClient(app)
        with mock.patch.object(main.settings, "telegram_webhook_secret", "right"), \
                mock.patch.object(main, "process_telegram_update") as process:
            response = client.post(
                "/api/telegram/webhook",
                json={},
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
            )
        self.assertEqual(response.status_code, 403)
        process.assert_not_called()

    def test_polled_payment_update_uses_handler_with_its_own_session(self):
        update = {"message": {"from": {"id": 7}, "successful_payment": {"invoice_payload": "x"}}}
        with mock.patch.object(main, "handle_successful_payment", new=mock.AsyncMock(return_value={"ok": True})) as handler:
            result = asyncio.run(main.process_telegram_update(update))
        handler.assert_awaited_once_with(update["message"])
        self.assertEqual(result, {"ok": True})

    def test_rejected_payment_does_not_raise_so_polling_can_advance(self):
        async def reject(message, db):
            raise ValueError("bad payment")

        with mock.patch.object(main, "apply_successful_payment", new=reject):
            result = asyncio.run(main.handle_successful_payment({"successful_payment": {}}))
        self.assertTrue(result.get("rejected"))


class AccessModeTests(unittest.TestCase):
    def test_access_mode_endpoint_is_registered_and_admin_only(self):
        self.assertIn("/api/admin/access-mode", _route_paths("POST"))
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        fn = next(
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "admin_set_access_mode"
        )
        body = ast.unparse(fn)
        self.assertIn("require_admin_permission(user, 'settings')", body)

    def test_free_mode_is_the_default_and_migrated_once(self):
        source = (ROOT / "app" / "subscriptions.py").read_text(encoding="utf-8")
        self.assertIn('"global_access_open": 1,', source)
        self.assertIn("free_mode_default_20261227_migrated", source)

    def test_paid_mode_is_enforced_server_side(self):
        from app.subscriptions import resolve_user_access

        class FakeResult:
            def scalars(self):
                return self

            def first(self):
                return None

        class FakeDB:
            def __init__(self, open_value):
                self.open_value = open_value

            async def get(self, model, key):
                if key == "global_access_open":
                    return mock.Mock(value=self.open_value)
                return None

            async def execute(self, *_args, **_kwargs):
                return FakeResult()

        user = mock.Mock(free_access=False, status="new", trial_expires=None,
                         subscription_expires=None, telegram_id=1)
        paid = asyncio.run(resolve_user_access(FakeDB("0"), user))
        free = asyncio.run(resolve_user_access(FakeDB("1"), user))
        self.assertFalse(paid["enabled"])
        self.assertTrue(free["enabled"])
        self.assertEqual(free["source"], "global_open")

    def test_admin_panel_has_one_button_switch(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "web" / "assets" / "app-ticker-fix-20261015.js").read_text(encoding="utf-8")
        self.assertIn('id="accessModeToggle"', html)
        self.assertIn("async function toggleAccessMode()", js)
        self.assertIn("/api/admin/access-mode", js)


if __name__ == "__main__":
    unittest.main()
