"""A correct semantic layer for the SaaS demo (data/generate_saas.py), as Claude would propose it. Used by tests."""


def col(table, column, role, description=""):
    return {"table": table, "column": column, "role": role, "description": description or column}


SAAS_CONTEXT = {
    "domain_summary": "A software company selling monthly subscriptions to businesses, with product usage and support.",
    "tables": [
        {"table": "accounts", "grain": "one row per customer account", "description": "Accounts", "time_column": "signup_date"},
        {"table": "subscriptions", "grain": "one row per monthly invoice", "description": "Invoices", "time_column": "invoice_month"},
        {"table": "product_usage", "grain": "one row per account per week", "description": "Usage", "time_column": "week_start"},
        {"table": "support_tickets", "grain": "one row per ticket", "description": "Tickets", "time_column": "opened_at"},
    ],
    "columns": [
        col("accounts", "account_id", "id"), col("accounts", "region", "dimension"),
        col("accounts", "industry", "dimension"), col("accounts", "company_size", "dimension"),
        col("accounts", "acquisition_channel", "dimension"), col("accounts", "signup_date", "timestamp"),
        col("subscriptions", "invoice_id", "id"), col("subscriptions", "account_id", "id"),
        col("subscriptions", "invoice_month", "timestamp"), col("subscriptions", "plan", "dimension"),
        col("subscriptions", "seats", "measure"), col("subscriptions", "mrr", "measure"),
        col("subscriptions", "status", "status"), col("subscriptions", "payment_provider", "dimension"),
        col("product_usage", "usage_id", "id"), col("product_usage", "account_id", "id"),
        col("product_usage", "week_start", "timestamp"), col("product_usage", "active_users", "measure"),
        col("product_usage", "sessions", "measure"), col("product_usage", "reports_created", "measure"),
        col("support_tickets", "ticket_id", "id"), col("support_tickets", "account_id", "id"),
        col("support_tickets", "opened_at", "timestamp"), col("support_tickets", "category", "dimension"),
        col("support_tickets", "priority", "dimension"), col("support_tickets", "closed_at", "timestamp"),
    ],
    "relationships": [
        {"from_table": "subscriptions", "from_column": "account_id", "to_table": "accounts", "to_column": "account_id"},
        {"from_table": "product_usage", "from_column": "account_id", "to_table": "accounts", "to_column": "account_id"},
        {"from_table": "support_tickets", "from_column": "account_id", "to_table": "accounts", "to_column": "account_id"},
    ],
    "metrics": [
        {"name": "mrr", "description": "Monthly recurring revenue from paid invoices", "table": "subscriptions",
         "expression": "SUM(mrr)", "filter": "status = 'paid'", "unit": "currency", "additive": True},
        {"name": "paid_invoices", "description": "Paid invoices (one per paying account per month)",
         "table": "subscriptions", "expression": "COUNT(*)", "filter": "status = 'paid'", "unit": "count",
         "additive": True},
        {"name": "sessions", "description": "Product sessions", "table": "product_usage",
         "expression": "SUM(sessions)", "filter": None, "unit": "count", "additive": True},
        {"name": "tickets", "description": "Support tickets opened", "table": "support_tickets",
         "expression": "COUNT(*)", "filter": None, "unit": "count", "additive": True},
    ],
    "default_grain": "month",
    "date_rules": [{"earlier_table": "support_tickets", "earlier_column": "opened_at",
                    "later_table": "support_tickets", "later_column": "closed_at", "join_column": None}],
}
