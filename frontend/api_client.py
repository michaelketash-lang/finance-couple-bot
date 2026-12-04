import os
import requests
import pandas as pd

BASE_URL = os.getenv('API_BASE_URL', 'http://localhost:8000/api')

# --- PRO SPEED TIP: Use a Session to reuse the TCP/SSL connection ---
# This eliminates the SSL handshake overhead for every single request,
# making the dashboard feel incredibly fast and responsive.
session = requests.Session()

# Categories must match the database constraints
CATEGORIES = [
    "Rent", "Utilities", "Groceries", "Eating Out", "Transport",
    "Maintenance", "Shopping", "Health", "Leisure", "Other"
]


def fetch_raw_expenses(year: int, month: int, split: str = "shared") -> pd.DataFrame:
    """
    Fetches raw expense rows from the API to populate the DataTable and Charts.
    Includes the row id so edits can be saved back to the correct DB record.
    """
    url = f"{BASE_URL}/expenses/raw?year={year}&month={month}&split={split}"
    columns = ["id", "date", "merchant", "amount", "category", "payer", "split"]

    try:
        response = session.get(url)
        response.raise_for_status()
        data = response.json()

        if not data:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(data)
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0.0)
        return df

    except Exception as e:
        print(f"Error fetching raw expenses: {e}")
        return pd.DataFrame(columns=columns)

def fetch_budget_bff(year: int, month: int, payer: str = 'shared') -> dict:
    """Fetch all Budget tab data in a single BFF round-trip.

    :param year: The year to query.
    :param month: The month to query (1–12).
    :param payer: Whose budget to load — ``'shared'``, ``'Michael'``, ``'Ori'``, etc.
    :returns: Dict with ``budgets``, ``category_actuals``, and ``pacing`` keys,
              or ``{}`` on error.
    """
    url = f"{BASE_URL}/bff/budget-data?year={year}&month={month}&payer={payer}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching budget data: {e}")
        return {}

def fetch_dashboard_data(year: int, month: int) -> dict:
    """Fetch all Expenses tab data in a single BFF round-trip.

    :param year: The year to query.
    :param month: The month to query (1–12).
    :returns: Dict with ``expenses``, ``yearly_raw``, ``kpis``, and
              ``payer_summary`` keys, or ``{}`` on error.
    """
    url = f"{BASE_URL}/bff/dashboard-data?year={year}&month={month}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching dashboard data: {e}")
        return {}

def fetch_all_budgets(payer: str = 'shared') -> pd.DataFrame:
    """
    Fetches all category budgets for a given payer from the API.

    :param payer: Whose budget to load — ``'shared'``, ``'Michael'``, ``'Ori'``, etc.
    """
    url = f"{BASE_URL}/budget/all?payer={payer}"
    columns = ["category", "monthly_target"]

    try:
        response = session.get(url)
        response.raise_for_status()
        data = response.json()

        if not data:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(data)
        df["monthly_target"] = pd.to_numeric(df["monthly_target"], errors="coerce").fillna(0.0)
        return df

    except Exception as e:
        print(f"Error fetching budgets: {e}")
        return pd.DataFrame(columns=columns)


def fetch_yearly_expenses_raw(year: int) -> pd.DataFrame:
    """
    Fetches all expense rows for an entire year with no split filter.
    Used by the budget category chart to show spending across payer types.
    """
    url = f"{BASE_URL}/expenses/yearly/raw?year={year}"
    columns = ["date", "merchant", "amount", "category", "payer", "split"]

    try:
        response = session.get(url)
        response.raise_for_status()
        data = response.json()

        if not data:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(data)
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0.0)
        return df

    except Exception as e:
        print(f"Error fetching yearly raw expenses: {e}")
        return pd.DataFrame(columns=columns)


def fetch_yearly_data(year: int, split: str = "shared") -> pd.DataFrame:
    """
    Fetches raw data for all 12 months of a specific year in ONE single HTTP request.
    This eliminates the N+1 query delay and drastically speeds up the dashboard.
    """
    url = f"{BASE_URL}/expenses/yearly/raw?year={year}&split={split}"
    columns = ["date", "merchant", "amount", "category", "payer", "split"]

    try:
        response = session.get(url)
        response.raise_for_status()
        data = response.json()

        if not data:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(data)
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0.0)
        return df

    except Exception as e:
        print(f"Error fetching yearly raw expenses: {e}")
        return pd.DataFrame(columns=columns)


def fetch_yearly_summary(year: int, split: str = "shared") -> dict:
    """
    Fetches pre-calculated yearly aggregates for speed.
    """
    url = f"{BASE_URL}/expenses/yearly/summary?year={year}&split={split}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching yearly summary: {e}")
        return {}


def save_budgets_batch(budgets: list[dict]) -> bool:
    """Saves all category budgets in one POST request."""
    url = f"{BASE_URL}/budget/batch"
    try:
        response = session.post(url, json={"budgets": budgets})
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error saving budgets batch: {e}")
        return False


def save_category_budget(category: str, monthly_target: float) -> bool:
    """
    Saves (upserts) a monthly budget target for a single category.
    Returns True on success, False on failure.
    """
    url = f"{BASE_URL}/budget"
    try:
        response = session.post(url, json={"category": category, "monthly_target": monthly_target})
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error saving budget for {category}: {e}")
        return False


def update_expense(expense_id: int, merchant: str, amount: float,
                   category: str, payer: str) -> bool:
    """
    Saves edits to a single expense record via PUT /expenses/<id>.
    Returns True on success, False on failure.
    """
    url = f"{BASE_URL}/expenses/{expense_id}"
    try:
        response = session.put(url, json={
            "merchant": merchant,
            "amount": amount,
            "category": category,
            "payer": payer,
        })
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error updating expense {expense_id}: {e}")
        return False


def delete_expense(expense_id: int) -> bool:
    """Permanently deletes a single expense via DELETE /expenses/<id>."""
    try:
        response = session.delete(f"{BASE_URL}/expenses/{expense_id}")
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error deleting expense {expense_id}: {e}")
        return False


def fetch_spending_per_person(year: int, month: int) -> dict:
    """
    Fetches the total financial burden per person for a given month.
    Each person's burden = their personal expenses + half of all shared expenses.
    Returns {payer: total}, e.g. {'Michael': 620.0, 'Ori': 500.0}.
    """
    url = f"{BASE_URL}/expenses/per-person?year={year}&month={month}"
    try:
        response = session.get(url)
        response.raise_for_status()
        data = response.json()
        return {k: float(v) for k, v in data.get("spending", {}).items()}
    except Exception as e:
        print(f"Error fetching spending per person: {e}")
        return {}


def fetch_settlement(year: int, month: int) -> dict:
    """
    Fetches the monthly settlement result.
    Returns {debtor, creditor, amount} or {balanced: True, amount: 0.0}.
    """
    url = f"{BASE_URL}/expenses/settlement?year={year}&month={month}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching settlement: {e}")
        return {"balanced": True, "amount": 0.0}


def fetch_personal_totals(year: int, month: int) -> dict:
    """
    Fetches total personal spending per person for a given month.
    Returns {payer: personal_amount}, e.g. {'Michael': 450.0, 'Ori': 300.0}.
    """
    url = f"{BASE_URL}/expenses/personal?year={year}&month={month}"
    try:
        response = session.get(url)
        response.raise_for_status()
        data = response.json()
        return {k: float(v) for k, v in data.get("spending", {}).items()}
    except Exception as e:
        print(f"Error fetching personal totals: {e}")
        return {}


def fetch_budget_pacing(year: int, month: int) -> dict:
    """
    Fetches the pacing data (status, amount over/under budget).
    Uses existing GET /budget/pacing route.
    """
    url = f"{BASE_URL}/budget/pacing?year={year}&month={month}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching budget pacing: {e}")
        return {"status": "Error", "amount": 0.0}


def fetch_investments_dashboard(payer: str) -> dict:
    """Fetches summary KPIs and holdings list for a payer in one request."""
    url = f"{BASE_URL}/investments/dashboard?payer={payer}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching investments dashboard: {e}")
        return {
            'summary': {'total_invested': 0.0, 'pot_balance': 0.0, 'net_worth': 0.0, 'allocation': {}},
            'holdings': [],
        }


def fetch_investments_summary(payer: str) -> dict:
    """
    Fetches KPI summary for a specific payer: net worth, total invested,
    pot balance, and allocation breakdown by category.
    """
    url = f"{BASE_URL}/investments/summary?payer={payer}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching investments summary: {e}")
        return {'total_invested': 0.0, 'pot_balance': 0.0, 'net_worth': 0.0, 'allocation': {}}


def fetch_all_investments(payer: str) -> list:
    """Fetches all investment records for a specific payer."""
    url = f"{BASE_URL}/investments/all?payer={payer}"
    try:
        response = session.get(url)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching investments list: {e}")
        return []


def add_funds_to_pot(amount: float, payer: str, note: str = None) -> bool:
    """Adds funds to a specific payer's Pot."""
    url = f"{BASE_URL}/investments/add-funds"
    try:
        response = session.post(url, json={"amount": amount, "payer": payer, "note": note})
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error adding funds to pot: {e}")
        return False


def log_investment(category: str, amount: float, name: str, payer: str,
                   ticker: str = None, expense_ratio: float = None) -> bool:
    """Logs a new investment and atomically deducts from the payer's Pot."""
    url = f"{BASE_URL}/investments/new"
    try:
        response = session.post(url, json={
            "category": category,
            "amount": amount,
            "name": name,
            "payer": payer,
            "ticker": ticker,
            "expense_ratio": expense_ratio,
        })
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error logging investment: {e}")
        return False


def delete_investment_record(inv_id: int) -> bool:
    """Deletes an investment and refunds its amount to the payer's Pot."""
    url = f"{BASE_URL}/investments/{inv_id}"
    try:
        response = session.delete(url)
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error deleting investment {inv_id}: {e}")
        return False


def update_investment_record(inv_id: int, amount: float, name: str,
                             ticker: str = None) -> bool:
    """Updates an existing investment's amount, name, and ticker."""
    url = f"{BASE_URL}/investments/{inv_id}"
    try:
        response = session.put(url, json={"amount": amount, "name": name, "ticker": ticker})
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error updating investment {inv_id}: {e}")
        return False


def export_to_sheets(year: int, month: int, split: str) -> dict:
    """Exports the current month's transactions to Google Sheets."""
    url = f"{BASE_URL}/expenses/export-sheets"
    try:
        response = session.post(url, json={"year": year, "month": month, "split": split})
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error exporting to sheets: {e}")
        return {"error": str(e)}


def fetch_recurring() -> list:
    """Fetches the fixed monthly expenses."""
    try:
        response = session.get(f"{BASE_URL}/recurring")
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Error fetching fixed expenses: {e}")
        return []


def save_recurring(rows: list[dict]) -> bool:
    """Replaces the full list of fixed monthly expenses."""
    try:
        response = session.put(f"{BASE_URL}/recurring", json={"recurring": rows})
        response.raise_for_status()
        return response.json().get("success", False)
    except Exception as e:
        print(f"Error saving fixed expenses: {e}")
        return False
