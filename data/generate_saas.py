"""
data/generate_saas.py: makes a fake (synthetic) SaaS subscription business (Day 6).

Why a second demo? To show the tool is not built for one industry. Nothing in
the app knows about orders or cities: the semantic layer, the quality checks
and the tools work from whatever tables you load. This dataset is a software
company selling monthly subscriptions, with product usage and support tickets,
which is also what "product analytics" usually means.

Run it from the project folder:
    python data/generate_saas.py

It writes four CSV files into data/raw_saas/:
    accounts.csv         one row per customer account (company)
    subscriptions.csv    one row per monthly invoice (MRR = monthly recurring revenue)
    product_usage.csv    one row per account per week: active users and sessions
    support_tickets.csv  one row per support ticket

THE PLANTED STORY (the "answer key"):
    On 15 October 2026 the company announced a 25% price rise on the Starter plan
    in EMEA, effective from the November invoice. In November:
      - many EMEA Starter accounts cancel (about 40% instead of the usual 2.5%)
      - the EMEA Starter accounts that stay pay 25% more
    So MRR falls about 3% November vs October (EMEA Starter MRR falls about 27%),
    the cause is EMEA Starter, and the split is
    instructive: VOLUME (invoices) falls while VALUE (MRR per invoice) rises.
    Drilling in separates cause from coincidence: within EMEA, Pro and Enterprise
    hold steady, and Starter outside EMEA holds steady too. So it is the price
    change, not the region or the plan on its own.
    Leading signals: the accounts that cancel use the product less in the weeks
    before, and EMEA billing tickets spike in late October.

THE PLANTED DATA QUALITY PROBLEMS:
    about 0.3% duplicate invoice rows
    about 1% of accounts with a missing region
    about 0.5% refund invoices with negative MRR (VALID: refunds, status "refunded")
    about 0.2% of usage rows for an account that does not exist
    about 0.5% of tickets closed before they were opened

The random seed is fixed, so everyone who runs this gets identical files.
"""

from pathlib import Path

import numpy as np
import pandas as pd

SEED = 7
MONTHS = pd.date_range("2026-06-01", "2026-11-01", freq="MS")
N_ACCOUNTS = 3_200

REGIONS = {"North America": 0.38, "EMEA": 0.30, "APAC": 0.20, "LATAM": 0.12}
INDUSTRIES = ["Software", "Retail", "Healthcare", "Finance", "Education", "Manufacturing"]
SIZES = {"1-10": 0.40, "11-50": 0.33, "51-200": 0.19, "201+": 0.08}
CHANNELS = {"Self-serve": 0.45, "Sales": 0.25, "Partner": 0.15, "Referral": 0.15}
# Plan: (share of accounts, price per seat per month, typical seats by size)
PLANS = {"Starter": (0.55, 29), "Pro": (0.35, 59), "Enterprise": (0.10, 99)}
SEATS = {"1-10": (2, 8), "11-50": (8, 30), "51-200": (25, 90), "201+": (80, 250)}
PROVIDERS = ["PayGate", "CardHub"]

# The planted cause
PRICE_RISE = 1.25
PRICE_REGION, PRICE_PLAN = "EMEA", "Starter"
ANNOUNCED = pd.Timestamp("2026-10-15")
NORMAL_CHURN, PLANTED_CHURN = 0.025, 0.40


def make_accounts(rng: np.random.Generator) -> pd.DataFrame:
    n = N_ACCOUNTS
    size = rng.choice(list(SIZES), n, p=list(SIZES.values()))
    plan = rng.choice(list(PLANS), n, p=[v[0] for v in PLANS.values()])
    # bigger companies lean to bigger plans
    plan = np.where((size == "201+") & (rng.random(n) < 0.6), "Enterprise", plan)
    # signups: most before June, then a steady flow of new accounts through November
    days = rng.integers(-900, 180, n)
    signup = pd.Timestamp("2026-06-01") + pd.to_timedelta(days, unit="D")
    return pd.DataFrame({
        "account_id": [f"A{i:05d}" for i in range(1, n + 1)],
        "region": rng.choice(list(REGIONS), n, p=list(REGIONS.values())),
        "industry": rng.choice(INDUSTRIES, n),
        "company_size": size,
        "acquisition_channel": rng.choice(list(CHANNELS), n, p=list(CHANNELS.values())),
        "signup_date": signup.date,
        "plan": plan,          # helper: the plan, copied onto invoices (dropped from accounts.csv)
    })


def make_subscriptions(rng, accounts: pd.DataFrame) -> tuple[pd.DataFrame, set]:
    """One invoice per active account per month, with monthly cancellations (churn)."""
    rows, churned_in_nov = [], set()
    for a in accounts.itertuples(index=False):
        seats = int(rng.integers(*SEATS[a.company_size]))
        price = PLANS[a.plan][1]
        provider = PROVIDERS[int(rng.random() < 0.4)]
        start = pd.Timestamp(a.signup_date)
        for month in MONTHS:
            if month < start.replace(day=1):
                continue
            planted = a.region == PRICE_REGION and a.plan == PRICE_PLAN
            churn = PLANTED_CHURN if (planted and month == MONTHS[-1]) else NORMAL_CHURN
            if month > start and rng.random() < churn:
                if month == MONTHS[-1]:
                    churned_in_nov.add(a.account_id)
                break
            if rng.random() < 0.05:   # seat changes now and then
                seats = max(1, seats + int(rng.integers(-2, 4)))
            unit = price * (PRICE_RISE if planted and month == MONTHS[-1] else 1)
            status = "failed" if rng.random() < 0.015 else "paid"
            rows.append((a.account_id, month.date(), a.plan, seats, round(seats * unit, 2), status, provider))
    subs = pd.DataFrame(rows, columns=["account_id", "invoice_month", "plan", "seats", "mrr", "status",
                                       "payment_provider"])
    return subs, churned_in_nov


def make_usage(rng, accounts: pd.DataFrame, subs: pd.DataFrame, churned: set) -> pd.DataFrame:
    """Weekly product usage for every account while it is subscribed. Accounts about to cancel use it less."""
    weeks = pd.date_range("2026-06-01", "2026-11-30", freq="W-MON")
    active_months = subs.groupby("account_id")["invoice_month"].agg(["min", "max"])
    seats = subs.groupby("account_id")["seats"].last()
    rows = []
    for account_id, (first, last) in active_months.iterrows():
        first, last = pd.Timestamp(first), pd.Timestamp(last) + pd.offsets.MonthEnd(0)
        base = max(1, int(seats[account_id] * rng.uniform(0.4, 0.9)))
        for w in weeks:
            if w < first or w > last:
                continue
            fading = account_id in churned and w >= ANNOUNCED
            users = max(0, int(rng.normal(base * (0.45 if fading else 1), base * 0.12)))
            sessions = int(users * rng.uniform(2.5, 4.5))
            rows.append((account_id, w.date(), users, sessions, int(sessions * rng.uniform(0.1, 0.3))))
    usage = pd.DataFrame(rows, columns=["account_id", "week_start", "active_users", "sessions", "reports_created"])
    return usage


def make_tickets(rng, accounts: pd.DataFrame, churned: set) -> pd.DataFrame:
    n = 5_200
    acc = accounts.sample(n, replace=True, random_state=SEED).reset_index(drop=True)
    opened = pd.Timestamp("2026-06-01") + pd.to_timedelta(rng.integers(0, 183 * 24, n), unit="h")
    category = rng.choice(["How-to", "Bug", "Billing", "Feature request"], n, p=[0.4, 0.3, 0.15, 0.15])
    # the planted billing spike: EMEA Starter accounts write in after the announcement
    extra = accounts[(accounts.region == PRICE_REGION) & (accounts.plan == PRICE_PLAN)].sample(
        420, replace=True, random_state=SEED + 1).reset_index(drop=True)
    extra_opened = ANNOUNCED + pd.to_timedelta(rng.integers(0, 30 * 24, len(extra)), unit="h")
    acc = pd.concat([acc, extra], ignore_index=True)
    opened = pd.DatetimeIndex(np.concatenate([opened.values, extra_opened.values]))
    category = np.concatenate([category, np.full(len(extra), "Billing")])
    total = len(acc)
    hours = rng.gamma(2.0, 14.0, total)
    tickets = pd.DataFrame({
        "account_id": acc["account_id"],
        "opened_at": pd.DatetimeIndex(opened).floor("min"),
        "category": category,
        "priority": rng.choice(["Low", "Normal", "High", "Urgent"], total, p=[0.3, 0.45, 0.2, 0.05]),
    })
    tickets["closed_at"] = (tickets["opened_at"] + pd.to_timedelta(hours, unit="h")).dt.floor("min")
    tickets = tickets.sort_values("opened_at", kind="stable").reset_index(drop=True)
    tickets.insert(0, "ticket_id", [f"T{i:05d}" for i in range(1, len(tickets) + 1)])
    return tickets


def plant_quality_problems(rng, accounts, subs, usage, tickets):
    def pick(n_rows: int, share: float) -> np.ndarray:
        return rng.choice(n_rows, size=max(1, int(n_rows * share)), replace=False)

    # refunds: negative MRR, status "refunded" (valid data that looks like an error)
    refunds = subs.iloc[pick(len(subs), 0.005)].copy()
    refunds["mrr"] = -refunds["mrr"]
    refunds["status"] = "refunded"
    refunds["invoice_id"] = [f"REF{i:05d}" for i in range(1, len(refunds) + 1)]
    subs = pd.concat([subs, refunds], ignore_index=True)
    # exact duplicate invoice rows
    subs = pd.concat([subs, subs.iloc[pick(len(subs), 0.003)]], ignore_index=True)
    # missing regions
    accounts.loc[pick(len(accounts), 0.01), "region"] = None
    # usage for accounts that don't exist
    ghost = usage.iloc[pick(len(usage), 0.002)].copy()
    ghost["account_id"] = [f"A9{i:04d}" for i in range(len(ghost))]
    ghost["usage_id"] = [f"UX{i:05d}" for i in range(len(ghost))]
    usage = pd.concat([usage, ghost], ignore_index=True)
    # tickets closed before they were opened
    bad = pick(len(tickets), 0.005)
    tickets.loc[bad, "closed_at"] = tickets.loc[bad, "opened_at"] - pd.Timedelta(hours=3)
    return accounts, subs, usage, tickets


def generate(output_dir: Path) -> dict[str, pd.DataFrame]:
    """Build every table and write each to a CSV file. Returns the tables."""
    rng = np.random.default_rng(SEED)
    accounts = make_accounts(rng)
    subs, churned = make_subscriptions(rng, accounts)
    usage = make_usage(rng, accounts, subs, churned)
    tickets = make_tickets(rng, accounts, churned)
    subs = subs.sort_values(["invoice_month", "account_id"], kind="stable").reset_index(drop=True)
    subs.insert(0, "invoice_id", [f"INV{i:06d}" for i in range(1, len(subs) + 1)])
    usage = usage.sort_values(["week_start", "account_id"], kind="stable").reset_index(drop=True)
    usage.insert(0, "usage_id", [f"U{i:06d}" for i in range(1, len(usage) + 1)])
    accounts, subs, usage, tickets = plant_quality_problems(rng, accounts, subs, usage, tickets)
    subs = subs.sort_values(["invoice_month", "invoice_id"], kind="stable").reset_index(drop=True)
    accounts = accounts.drop(columns=["plan"])   # the plan lives on each invoice (it can change over time)

    tables = {"accounts": accounts, "subscriptions": subs, "product_usage": usage, "support_tickets": tickets}
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        table.to_csv(output_dir / f"{name}.csv", index=False)
    return tables


if __name__ == "__main__":
    out = Path(__file__).parent / "raw_saas"
    for name, table in generate(out).items():
        print(f"wrote {out / (name + '.csv')}: {len(table):,} rows")
