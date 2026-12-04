"""
db_recurring.py
===============

Fixed monthly expenses (rent, subscriptions, ...).

Each row is a template. ``apply_recurring()`` copies it into ``expenses`` once
per month, on or after its ``day_of_month``.
"""

import calendar
import datetime
import sqlite3

from db_expenses import canonical_payer


def get_recurring() -> list[dict]:
    """Return every fixed-expense template."""
    try:
        with sqlite3.connect('finance_bot.db') as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, merchant, amount, payer, split, category, day_of_month "
                "FROM recurring_expenses ORDER BY day_of_month, merchant")
            return [dict(r) for r in rows]
    except sqlite3.Error as e:
        print(f"❌ Database Error in get_recurring: {e}")
        return []


def save_recurring(rows: list[dict]) -> bool:
    """Replace the full list of templates: rows with an ``id`` are updated,
    rows without one are inserted, and templates missing from ``rows`` are deleted.

    :returns: ``False`` (and nothing is changed) if any row is invalid.
    """
    try:
        clean = []
        for r in rows:
            merchant = str(r.get('merchant') or '').strip()
            payer = canonical_payer(r.get('payer'))
            amount, day = float(r['amount']), int(r['day_of_month'])
            if not merchant or not payer or amount <= 0 or not 1 <= day <= 31:
                return False
            clean.append((r.get('id'), merchant, amount, payer, r['split'], r['category'], day))
    except (KeyError, TypeError, ValueError):
        return False

    try:
        with sqlite3.connect('finance_bot.db') as conn:
            keep = [c[0] for c in clean if c[0]]
            conn.execute(
                f"DELETE FROM recurring_expenses WHERE id NOT IN ({','.join('?' * len(keep))})",
                keep)
            for row_id, *values in clean:
                if row_id:
                    conn.execute(
                        "UPDATE recurring_expenses SET merchant = ?, amount = ?, payer = ?, "
                        "split = ?, category = ?, day_of_month = ? WHERE id = ?",
                        (*values, row_id))
                else:
                    conn.execute(
                        "INSERT INTO recurring_expenses "
                        "(merchant, amount, payer, split, category, day_of_month) "
                        "VALUES (?, ?, ?, ?, ?, ?)", values)
            return True
    except sqlite3.Error as e:  # includes the split/category CHECK constraints
        print(f"❌ Database Error in save_recurring: {e}")
        return False


def apply_recurring(today: datetime.date | None = None) -> int:
    """Log every fixed expense that is due this month and not logged yet.

    shortcut: only the current month is filled in, a month in which this never
    runs is skipped; loop over missed months if that ever happens.

    :returns: Number of expenses added.
    """
    today = today or datetime.date.today()
    month_key = today.strftime('%Y-%m')
    last_day = calendar.monthrange(today.year, today.month)[1]
    added = 0
    try:
        with sqlite3.connect('finance_bot.db') as conn:
            due = conn.execute(
                "SELECT id, merchant, amount, payer, split, category, day_of_month "
                "FROM recurring_expenses WHERE last_applied IS NOT ?", (month_key,)).fetchall()
            for row_id, merchant, amount, payer, split, category, day in due:
                # A template set to the 31st is due on the last day of a shorter month.
                if min(day, last_day) > today.day:
                    continue
                # Claim the month first, in the same transaction, so two requests can't both insert.
                claimed = conn.execute(
                    "UPDATE recurring_expenses SET last_applied = ? "
                    "WHERE id = ? AND last_applied IS NOT ?", (month_key, row_id, month_key))
                if claimed.rowcount:
                    conn.execute(
                        "INSERT INTO expenses (merchant, amount, payer, split, category) "
                        "VALUES (?, ?, ?, ?, ?)", (merchant, amount, payer, split, category))
                    added += 1
    except sqlite3.Error as e:
        print(f"❌ Database Error in apply_recurring: {e}")
        return 0
    return added
