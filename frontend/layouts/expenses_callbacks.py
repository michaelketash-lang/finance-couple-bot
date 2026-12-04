"""
layouts/expenses_callbacks.py
==============================

Dash callbacks for the Expenses tab.

Uses a master/slave pattern to minimize API calls:

- **Master callback** — fires on year/month change, fetches all data in one
  BFF round-trip, and writes it to a ``dcc.Store``.
- **Slave callbacks** — read from the store and render the table, charts,
  KPI cards, and payer summary without making additional HTTP requests.
- **Edit callback** — fires only on table cell edits and calls the API once.
- **Export callback** — fires only on button click and triggers a Sheets export.
"""

from __future__ import annotations

import os

import pandas as pd
import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, State, html, no_update

from components.charts import category_pie_chart, monthly_trends_bar_chart
from api_client import (
    fetch_dashboard_data,
    fetch_budget_bff,
    update_expense,
    delete_expense,
    export_to_sheets,
)
from components.cards import budget_progress_card
from layouts.expenses_layout import _Ids

PAYER_1 = os.getenv('PAYER_1', 'Michael')
PAYER_2 = os.getenv('PAYER_2', 'Ori')


def register_expenses_callbacks(app: Dash) -> None:
    """Register all reactive callbacks for the Expenses tab.

    :param app: The ``Dash`` application instance to register callbacks on.
    """
    ids = _Ids()

    # =========================================================================
    # MASTER CALLBACK
    # Triggered by year or month change — the only place that calls the API.
    # Fetches all data for the selected month in a single BFF round-trip and
    # writes it to the dashboard store. All rendering callbacks read from
    # the store, so they never make additional HTTP requests.
    # =========================================================================

    @app.callback(
        Output(ids.dashboard_store, "data"),
        Input(ids.year_dropdown, "value"),
        Input(ids.month_tabs, "active_tab"),
        Input(ids.edit_status, "children"),  # refetch after an edit or delete is saved
    )
    def _fetch_dashboard_data(selected_year: int, active_month_str: str, _edit_status=None):
        """Fetch all dashboard data and write it to the store."""
        if not selected_year or not active_month_str:
            return {}
        data = fetch_dashboard_data(selected_year, int(active_month_str))
        data['budget_data'] = fetch_budget_bff(selected_year, int(active_month_str))
        return data

    # =========================================================================
    # SLAVE CALLBACK 1 — TABLE
    # Reads raw expenses from the store and filters by the split radio.
    # No API call — pure in-memory filtering.
    # =========================================================================

    @app.callback(
        Output(ids.table, "data"),
        Output(ids.ids_store, "data"),
        Output(ids.reference_store, "data"),
        Input(ids.split_radio, "value"),
        Input(ids.dashboard_store, "data"),
    )
    def _render_table(split_value: str, store: dict):
        """Filter the expense rows from the store by split type and populate the table."""
        if not store:
            return [], [], []

        split_value = split_value or "shared"
        expenses = store.get("expenses", [])

        if split_value == "shared":
            rows = [dict(r) for r in expenses if r.get("split") == "shared"]
        else:
            personal_rows = [
                dict(r) for r in expenses
                if r.get("split") == "personal"
                and r.get("payer", "").lower() == split_value.lower()
            ]
            shared_rows = [dict(r) for r in expenses if r.get("split") == "shared"]
            rows = personal_rows + shared_rows

        # "share" is a read-only display column: half of a shared expense, all of
        # a personal one. `amount` deliberately keeps the true transaction value —
        # the inline-edit callback writes `amount` straight back to the database,
        # so halving it here would persist the halved figure and corrupt the
        # settlement calculation.
        for row in rows:
            amount = float(row.get("amount") or 0)
            row["share"] = round(amount / 2, 2) if row.get("split") == "shared" else round(amount, 2)

        row_ids = [r.get("id") for r in rows]
        return rows, row_ids, rows

    # =========================================================================
    # SLAVE CALLBACK 2 — CHARTS + KPIs
    # Builds pie chart, trends chart, and three KPI values entirely from the
    # store. No API calls.
    # =========================================================================

    @app.callback(
        Output(ids.pie_graph, "figure"),
        Output(ids.trends_graph, "figure"),
        Output(ids.kpi_spent, "children"),
        Output(ids.kpi_pacing, "children"),
        Output(ids.kpi_pacing, "className"),
        Output(ids.kpi_average, "children"),
        Input(ids.split_radio, "value"),
        Input(ids.month_tabs, "active_tab"),
        Input(ids.dashboard_store, "data"),
    )
    def _render_charts_and_kpis(split_value: str, active_month_str: str, store: dict):
        """Build all charts and KPI values from the dashboard store."""
        if not store or not active_month_str:
            return {}, {}, "₪0", "₪0", "fw-bold", "₪0"

        split_value = split_value or "shared"
        month = int(active_month_str)
        month_str_padded = f"{month:02d}"
        is_person_view = split_value in (PAYER_1.lower(), PAYER_2.lower())

        yearly_raw = store.get("yearly_raw", [])
        kpis = store.get("kpis", {})

        if yearly_raw:
            df_year = pd.DataFrame(yearly_raw)
            df_year["date"] = pd.to_datetime(df_year["date"], errors="coerce")
            df_year["amount"] = pd.to_numeric(df_year["amount"], errors="coerce").fillna(0.0)
        else:
            df_year = pd.DataFrame(columns=["date", "merchant", "amount", "category", "payer", "split"])

        if is_person_view:
            # Personal rows for this payer + half of all shared rows
            df_personal = df_year[
                (df_year["split"] == "personal") &
                (df_year["payer"].str.lower() == split_value.lower())
            ].copy()
            df_shared = df_year[df_year["split"] == "shared"].copy()
            df_shared["amount"] = df_shared["amount"] / 2.0
            df_trend = pd.concat([df_personal, df_shared], ignore_index=True)
        else:
            df_trend = df_year[df_year["split"] == "shared"].copy()

        trend_summary: dict = {}
        if not df_trend.empty:
            df_trend["month_num"] = df_trend["date"].dt.strftime("%m")
            trend_summary = df_trend.groupby("month_num")["amount"].sum().to_dict()

        trends_fig = monthly_trends_bar_chart(summary_dict=trend_summary, year=store.get("year", 0))

        expenses = store.get("expenses", [])
        if expenses:
            df_month = pd.DataFrame(expenses)
            df_month["amount"] = pd.to_numeric(df_month["amount"], errors="coerce").fillna(0.0)
            if is_person_view:
                df_pie_personal = df_month[
                    (df_month["split"] == "personal") &
                    (df_month["payer"].str.lower() == split_value.lower())
                ].copy()
                df_pie_shared = df_month[df_month["split"] == "shared"].copy()
                df_pie_shared["amount"] = df_pie_shared["amount"] / 2.0
                df_pie = pd.concat([df_pie_personal, df_pie_shared], ignore_index=True)
            else:
                df_pie = df_month[df_month["split"] == "shared"].copy()
        else:
            df_pie = pd.DataFrame()

        pie_fig = category_pie_chart(df=df_pie)

        if is_person_view:
            per_person = store.get("payer_summary", {}).get("per_person", {})
            total_spent = float(next(
                (v for k, v in per_person.items() if k.lower() == split_value.lower()), 0.0))
        else:
            total_spent = float(df_pie["amount"].sum()) if not df_pie.empty else 0.0
        text_spent = f"₪{total_spent:,.0f}"

        if is_person_view:
            text_pacing = "—"
            pacing_class = "text-muted fw-bold mb-0"
        else:
            pacing_data = kpis.get("budget_pacing", {})
            pacing_status = pacing_data.get("status", "On Track")
            pacing_amount = pacing_data.get("amount", 0.0)
            text_pacing = f"₪{pacing_amount:,.0f}"
            if pacing_status == "Over Budget":
                pacing_class = "text-danger fw-bold mb-0"
                text_pacing = f"{pacing_status} (₪{pacing_amount:,.0f})"
            elif pacing_status == "No Budget Set":
                pacing_class = "text-muted fw-bold mb-0"
                text_pacing = "No Budget"
            else:
                pacing_class = "text-info fw-bold mb-0"

        non_zero = [float(v) for v in trend_summary.values() if float(v) > 0]
        avg_monthly = float(sum(non_zero) / len(non_zero)) if non_zero else 0.0
        text_average = f"₪{avg_monthly:,.0f}"

        return pie_fig, trends_fig, text_spent, text_pacing, pacing_class, text_average

    # =========================================================================
    # SLAVE CALLBACK 3 — PAYER SUMMARY CARDS
    # Reads pre-computed payer data from the store. No API call.
    # =========================================================================

    @app.callback(
        Output(ids.payer_summary_div, "children"),
        Input(ids.dashboard_store, "data"),
    )
    def _render_payer_summary(store: dict):
        """Build the per-payer summary cards from the dashboard store."""
        if not store:
            return ""

        payer_summary = store.get("payer_summary", {})
        shared_payments = store.get("expenses", [])

        # Compute how much each payer contributed to shared expenses
        shared_paid: dict[str, float] = {}
        for row in shared_payments:
            if row.get("split") == "shared":
                p = row.get("payer", "")
                shared_paid[p] = round(shared_paid.get(p, 0.0) + float(row.get("amount", 0)), 2)

        personal_totals: dict = payer_summary.get("personal_totals", {})
        settlement: dict = payer_summary.get("settlement", {})

        payers = sorted(set(list(shared_paid.keys()) + list(personal_totals.keys())))

        if not payers:
            return html.Div("No transactions this month.", className="text-muted")

        cards = []
        total_shared_all = sum(shared_paid.values())
        fair_share = total_shared_all / 2.0

        for p in payers:
            paid_shared = shared_paid.get(p, 0.0)
            paid_personal = personal_totals.get(p, 0.0)
            net_total = fair_share + paid_personal

            is_balanced = settlement.get("balanced", False)
            if is_balanced or settlement.get("amount", 0.0) == 0.0:
                settlement_line = html.Div("Settled ✓", className="fw-medium text-success")
            elif settlement.get("debtor") == p:
                settlement_line = html.Div(
                    f"Owes {settlement['creditor']}: ₪{settlement['amount']:,.0f}",
                    className="fw-medium text-danger",
                )
            else:
                settlement_line = html.Div(
                    f"{settlement.get('debtor', '?')} owes you: ₪{settlement['amount']:,.0f}",
                    className="fw-medium text-success",
                )

            card = dbc.Card(
                dbc.CardBody([
                    html.H6(f"{p}", className="fw-bold mb-3 text-dark"),
                    html.Div(
                        [html.Span("Shared paid:", className="text-muted me-2"),
                         html.Span(f"₪{paid_shared:,.0f}", className="fw-medium text-primary")],
                        className="d-flex justify-content-between mb-1",
                    ),
                    html.Div(
                        [html.Span("Personal:", className="text-muted me-2"),
                         html.Span(f"₪{paid_personal:,.0f}", className="fw-medium text-secondary")],
                        className="d-flex justify-content-between mb-1",
                    ),
                    html.Div(
                        [html.Span("Settlement:", className="text-muted me-2"), settlement_line],
                        className="d-flex justify-content-between mb-1",
                    ),
                    html.Hr(className="my-2"),
                    html.Div(
                        [html.Span("Net Total:", className="fw-bold text-dark me-2"),
                         html.Span(f"₪{net_total:,.0f}", className="fw-bold text-dark")],
                        className="d-flex justify-content-between",
                    ),
                ]),
                className="shadow-sm border-0 me-3 mb-2",
                style={"backgroundColor": "#f8f9fa", "minWidth": "240px"},
            )
            cards.append(card)

        return html.Div(cards, className="d-flex flex-wrap")

    # =========================================================================
    # FIXED EXPENSES — read-only list from the store, same split filter as the table.
    # =========================================================================

    @app.callback(
        Output(ids.fixed_div, "children"),
        Input(ids.split_radio, "value"),
        Input(ids.dashboard_store, "data"),
    )
    def _render_fixed_expenses(split_value: str, store: dict):
        """List the fixed monthly expenses that belong to the selected view."""
        split_value = split_value or "shared"
        rows = [
            r for r in (store or {}).get("recurring", [])
            if r.get("split") == "shared"
            or (split_value != "shared" and r.get("payer", "").lower() == split_value.lower())
        ]
        if not rows:
            return html.Div("No fixed expenses — add them in the Budget tab.",
                            className="text-muted")

        # Same rule as the table's "Your Share": half of a shared expense, all of a personal one.
        def share(r):
            return r["amount"] / 2 if r["split"] == "shared" else r["amount"]

        show_share = split_value != "shared"
        header = ["Name", "Category", "Payer", "Split", "Day", "Amount"] + (["Your Share"] * show_share)
        body = [
            html.Tr(
                [html.Td(r["merchant"]), html.Td(r["category"]), html.Td(r["payer"]),
                 html.Td(r["split"].capitalize()), html.Td(r["day_of_month"]),
                 html.Td(f"₪{r['amount']:,.0f}")]
                + ([html.Td(f"₪{share(r):,.0f}")] * show_share)
            )
            for r in rows
        ]
        total = [html.Td("Total per month", colSpan=5, className="fw-bold"),
                 html.Td(f"₪{sum(r['amount'] for r in rows):,.0f}", className="fw-bold")]
        if show_share:
            total.append(html.Td(f"₪{sum(share(r) for r in rows):,.0f}", className="fw-bold"))

        return dbc.Table(
            [html.Thead(html.Tr([html.Th(h) for h in header])),
             html.Tbody(body + [html.Tr(total)])],
            hover=True, responsive=True, size="sm", className="mb-0",
        )

    # =========================================================================
    # MOBILE SYNC — keeps mobile month dropdown in sync with desktop tabs.
    # =========================================================================

    @app.callback(
        Output(ids.month_tabs, "active_tab"),
        Input(ids.mobile_month_dropdown, "value"),
        prevent_initial_call=True,
    )
    def _sync_mobile_month(month_value: str):
        return month_value

    @app.callback(
        Output(ids.split_radio, "value"),
        Input(ids.mobile_split_radio, "value"),
        prevent_initial_call=True,
    )
    def _sync_mobile_split(value: str):
        return value

    # =========================================================================
    # MOBILE CATEGORY VIEW — renders category spend vs budget progress cards.
    # =========================================================================

    @app.callback(
        Output(ids.mobile_category_view, "children"),
        Input(ids.dashboard_store, "data"),
    )
    def _render_mobile_category_view(store: dict):
        if not store:
            return []

        budget_data = store.get('budget_data', {})
        budgets = {b['category']: float(b['monthly_target'])
                   for b in budget_data.get('budgets', [])}
        actuals = {k: float(v) for k, v in budget_data.get('category_actuals', {}).items()}

        if not budgets:
            return html.Div("No budget data.", className="text-muted p-3")

        return dbc.Row(
            [dbc.Col(budget_progress_card(cat, actuals.get(cat, 0.0), target),
                     xs=12, className="mb-3")
             for cat, target in budgets.items()],
        )

    # =========================================================================
    # INLINE EDIT — fires only on table cell edits, calls API once.
    # =========================================================================

    @app.callback(
        Output(ids.edit_status, "children"),
        Output(ids.reference_store, "data", allow_duplicate=True),
        # data_timestamp changes only when the user edits or removes a row — never when
        # a callback re-fills the table — so switching views can't be mistaken for a delete.
        Input(ids.table, "data_timestamp"),
        State(ids.table, "data"),
        State(ids.reference_store, "data"),
        prevent_initial_call=True,
    )
    def _save_inline_edit(_edited_at, current_data: list[dict], reference_data: list[dict]):
        """Detect a single changed row and persist it to the API.

        Compares ``current_data`` against ``reference_data`` to find exactly
        one changed row, then calls the update endpoint for that row only.
        """
        if not reference_data:
            return no_update, no_update
        current_data = current_data or []

        # The × on a row removes it from the table; delete that expense for real.
        if len(current_data) == len(reference_data) - 1:
            kept = {r.get("id") for r in current_data}
            gone = [r for r in reference_data if r.get("id") not in kept]
            if len(gone) != 1 or not gone[0].get("id"):
                return no_update, current_data
            if delete_expense(int(gone[0]["id"])):
                return (f"✓ Deleted {gone[0].get('merchant', 'row')} "
                        f"(₪{float(gone[0].get('amount') or 0):,.2f})"), current_data
            return "Failed to delete — refresh the page and try again.", no_update

        if len(current_data) != len(reference_data):
            return no_update, current_data

        changed_indices = [
            i for i, (curr, ref) in enumerate(zip(current_data, reference_data))
            if curr != ref
        ]

        if len(changed_indices) != 1:
            return no_update, current_data

        row_index = changed_indices[0]
        expense_id = current_data[row_index].get("id")

        if not expense_id:
            return "Could not save: ID not found.", no_update

        row = current_data[row_index]
        success = update_expense(
            expense_id=int(expense_id),
            merchant=row.get("merchant", ""),
            amount=float(row.get("amount", 0)),
            category=row.get("category", ""),
            payer=row.get("payer", ""),
        )

        if success:
            updated_reference = list(reference_data)
            updated_reference[row_index] = row
            return f"✓ {row.get('merchant', 'Row')} updated", updated_reference

        return "Failed to save — check the server logs.", no_update

    # =========================================================================
    # EXPORT — fires only on button click.
    # =========================================================================

    @app.callback(
        Output("export-status", "children"),
        Output("export-status", "style"),
        Input(ids.export_btn, "n_clicks"),
        State(ids.year_dropdown, "value"),
        State(ids.month_tabs, "active_tab"),
        State(ids.split_radio, "value"),
        prevent_initial_call=True,
    )
    def _export_to_sheets(n_clicks, year, active_month, split):
        """Export the current month's expenses to Google Sheets on button click."""
        if not n_clicks:
            return no_update, no_update

        result = export_to_sheets(year=year, month=int(active_month), split=split or "shared")

        if "error" in result:
            return f"Failed: {result['error']}", {"fontSize": "0.75rem", "color": "red", "whiteSpace": "nowrap"}

        url = result.get("url", "")
        # Removed the long tab/row text and made the link simpler
        link = html.A("Open", href=url, target="_blank",
                      className="ms-1 text-success text-decoration-underline fw-bold")

        # Returned a smaller font size and added whiteSpace: nowrap
        return ["✓ Exported!", link], {"fontSize": "0.75rem", "whiteSpace": "nowrap"}
