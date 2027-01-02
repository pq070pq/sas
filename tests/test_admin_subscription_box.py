import asyncio
import copy
import unittest
from unittest import mock

from fastapi import HTTPException

from app import main, subscriptions

PLANS = {key: {"sar": 100, "days": 30, "stars": 2100, "visible": key == "monthly"} for key in ("monthly", "3month", "6month", "yearly")}


class SubscriptionBoxTests(unittest.TestCase):
    def save(self, body, allowed=True):
        saved, db = {}, mock.AsyncMock()

        async def setting_set(_db, key, value):
            saved[key] = value

        request = mock.Mock(json=mock.AsyncMock(return_value=body))
        gate = mock.AsyncMock(side_effect=None if allowed else HTTPException(403, "no"))
        with mock.patch.multiple(main, setting_set=setting_set, get_plans=mock.AsyncMock(return_value=PLANS),
                                 require_admin_permission=gate, audit=mock.AsyncMock()):
            try:
                result = asyncio.run(main.admin_save_subscription_box(request, {"id": 1}, db))
            except HTTPException as exc:
                self.assertEqual(saved, {})
                db.commit.assert_not_awaited()
                return exc.status_code, saved
        db.commit.assert_awaited_once()
        return result, saved

    def test_everything_is_saved_together_without_touching_access_mode(self):
        _, saved = self.save({"plans": PLANS, "trial_days": 7})
        self.assertEqual((saved["monthly_stars"], saved["monthly_sar"], saved["trial_days"]), (2100, 100, 7))
        self.assertEqual((saved["plan_monthly_visible"], saved["plan_yearly_visible"], saved["paid_plans_visible"]), ("1", "0", "1"))
        self.assertNotIn("global_access_open", saved)

    def test_one_wrong_number_saves_nothing(self):
        for field, value in (("stars", 0), ("sar", 0), ("days", 4000), ("stars", 1.5), ("sar", "100"), ("stars", True)):
            plans = copy.deepcopy(PLANS)
            plans["monthly"][field] = value
            self.assertEqual(self.save({"plans": plans, "trial_days": 3})[0], 400, (field, value))
        self.assertEqual(self.save({"plans": {"monthly": PLANS["monthly"]}, "trial_days": 3})[0], 400)
        self.assertEqual(self.save({"plans": PLANS, "trial_days": 0})[0], 400)
        self.assertEqual(self.save(None)[0], 400)

    def test_permission_is_required(self):
        self.assertEqual(self.save({"plans": PLANS, "trial_days": 3}, allowed=False)[0], 403)

    def test_hidden_plan_cannot_be_bought(self):
        config = {"global_access_open": False, "paid_plans_visible": True}
        bot = mock.AsyncMock(return_value="https://t.me/$x")
        with mock.patch.multiple(subscriptions, get_subscription_config=mock.AsyncMock(return_value=config), bot_api=bot,
                                 get_plans=mock.AsyncMock(return_value={k: {**v, "label": k} for k, v in PLANS.items()})):
            with self.assertRaises(ValueError):
                asyncio.run(subscriptions.create_invoice_for_user({"id": 5}, "yearly"))
            bot.assert_not_awaited()
            self.assertEqual(asyncio.run(subscriptions.create_invoice_for_user({"id": 5}, "monthly"))["invoice_link"], "https://t.me/$x")


if __name__ == "__main__":
    unittest.main()
