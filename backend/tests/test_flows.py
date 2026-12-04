"""
tests/test_flows.py
===================

Database-backed tests for payer names, budget pacing, fixed expenses and the
Telegram confirmation buttons. Each test runs against an empty SQLite file in
a temp directory — no network, no real keys.

Run with:
    cd backend
    pytest tests -v
"""

import datetime
import os
import sqlite3
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("OPENAI_API_KEY", "test-key")  # ai_parser refuses to import without one

import database_manager as db
import telegram_bot


@pytest.fixture(autouse=True)
def empty_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # every module opens 'finance_bot.db' relative to the cwd
    monkeypatch.setenv("PAYER_1", "Michael")
    monkeypatch.setenv("PAYER_2", "Ofri")
    db.setup_database()


def expenses():
    with sqlite3.connect("finance_bot.db") as conn:
        return conn.execute("SELECT merchant, amount, payer, split, category FROM expenses").fetchall()


def test_payer_is_stored_under_one_spelling():
    assert db.add_expense("Aroma", 50, " ofri ", "shared", "Eating Out")
    assert not db.add_expense("Aroma", 50, "Card_User", "shared", "Eating Out")
    assert [row[2] for row in expenses()] == ["Ofri"]


def test_expense_can_be_saved_for_a_past_date():
    assert db.add_expense("Aroma", 50, "Michael", "personal", "Eating Out", date="2026-05-13")
    assert not db.add_expense("Aroma", 50, "Michael", "personal", "Eating Out", date="13/05/2026")
    assert [r["merchant"] for r in db.get_raw_monthly_expenses(2026, 5)] == ["Aroma"]


def test_delete_expense():
    db.add_expense("Aroma", 50, "Michael", "personal", "Eating Out", date="2026-05-13")
    expense_id = db.get_raw_monthly_expenses(2026, 5)[0]["id"]
    assert db.delete_expense(expense_id)
    assert not db.delete_expense(expense_id)
    assert expenses() == []


def test_pacing_ignores_personal_spending():
    db.set_budgets_batch([{"category": "Groceries", "monthly_target": 1000}])
    with sqlite3.connect("finance_bot.db") as conn:
        conn.executemany(
            "INSERT INTO expenses (merchant, amount, payer, split, category, created_at) "
            "VALUES (?, ?, 'Michael', ?, 'Groceries', '2020-01-15 10:00:00')",
            [("Shufersal", 900, "shared"), ("Laptop", 5000, "personal")])
    assert db.check_total_pacing(2020, 1) == {"status": "On Track", "amount": 100.0}


def test_fixed_expense_is_logged_once_a_month():
    rent = {"merchant": "Rent", "amount": 4500, "payer": "ofri", "split": "shared",
            "category": "Rent", "day_of_month": 31}
    assert db.save_recurring([rent])
    assert not db.save_recurring([{**rent, "payer": "Nobody"}])

    assert db.apply_recurring(datetime.date(2030, 2, 27)) == 0   # not due yet
    assert db.apply_recurring(datetime.date(2030, 2, 28)) == 1   # day 31 → last day of February
    assert db.apply_recurring(datetime.date(2030, 2, 28)) == 0   # never twice
    assert db.apply_recurring(datetime.date(2030, 3, 31)) == 1
    assert expenses() == [("Rent", 4500.0, "Ofri", "shared", "Rent")] * 2

    # Saving the list again keeps the "already logged this month" mark.
    assert db.save_recurring(db.get_recurring())
    assert db.apply_recurring(datetime.date(2030, 3, 31)) == 0


class FakeBot:
    """Collects what the handlers send instead of calling Telegram."""

    def __init__(self):
        self.sent, self.alerts = [], []

    def message_handler(self, **_):
        return lambda fn: fn

    def callback_query_handler(self, **_):
        def register(fn):
            self.press = lambda data: fn(SimpleNamespace(
                id="1", data=data, message=SimpleNamespace(chat=SimpleNamespace(id=1), message_id=1)))
            return fn
        return register

    def send_message(self, chat_id, text, reply_markup=None, **_):
        self.sent.append(text)
        self.txn_id = reply_markup.keyboard[0][0].callback_data.split("|")[1]

    def edit_message_text(self, text, **_):
        self.sent.append(text)

    def answer_callback_query(self, call_id, text=None, **_):
        self.alerts.append(text)


@pytest.fixture
def bot():
    bot = FakeBot()
    telegram_bot.register_handlers(bot)
    return bot


def test_switch_payer_then_confirm(bot):
    # A Telegram first name that is neither payer falls back to the first one.
    telegram_bot.send_transaction_ui(bot, 1, "Aroma", 50, "Eating Out", "מיכאל")
    bot.press(f"swap|{bot.txn_id}")
    assert "Ofri" in bot.sent[-1]
    bot.press(f"priv|{bot.txn_id}")
    assert expenses() == [("Aroma", 50.0, "Ofri", "personal", "Eating Out")]
    assert db.load_pending_txn(bot.txn_id) is None


def test_unknown_category_is_saved_as_other(bot):
    telegram_bot.send_transaction_ui(bot, 1, "Bank", 12, "Fees", "Michael")
    bot.press(f"shrd|{bot.txn_id}")
    assert expenses() == [("Bank", 12.0, "Michael", "shared", "Other")]


def test_failed_save_keeps_the_button_alive(bot, monkeypatch):
    telegram_bot.send_transaction_ui(bot, 1, "Aroma", 50, "Eating Out", "Michael")
    with monkeypatch.context() as patch:
        patch.setattr(telegram_bot, "add_expense", lambda **_: False)
        bot.press(f"shrd|{bot.txn_id}")
    assert db.load_pending_txn(bot.txn_id) is not None
    bot.press(f"shrd|{bot.txn_id}")
    assert len(expenses()) == 1


def test_telegram_webhook_answers_200_when_a_handler_fails(monkeypatch):
    """A 500 makes Telegram re-send the update and block the ones behind it."""
    import flask_app

    def boom(_updates):
        raise RuntimeError("query is too old")

    monkeypatch.setattr(flask_app.bot, "process_new_updates", boom)
    response = flask_app.app.test_client().post(
        "/telegram", json={"update_id": 1}, headers={"content-type": "application/json"})
    assert response.status_code == 200
