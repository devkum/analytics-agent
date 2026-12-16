"""
data/generate_ecommerce.py: makes a fake (synthetic) e-commerce dataset.

Why fake data? Because we decide the "true answer" in advance. We plant a
specific cause for a revenue drop in November, so later we can check whether
the AI agent finds the real cause or just tells a plausible-sounding story.

Run it from the project folder:
    python data/generate_ecommerce.py

It writes four CSV files into data/raw/:
    customers.csv  one row per customer
    products.csv   one row per product
    orders.csv     one row per order (about 50,000 orders, June to November 2026)
    delivery.csv   one row per shipped order

THE PLANTED STORY (the "answer key"):
    From late October, delivery partner DP03 (the main partner in Pune) gets
    slow: deliveries take 6 to 9 days instead of about 2.5. In November,
    Pune customers order less: Electronics orders in Pune fall about 70%,
    and other Pune orders fall about 25%. Everywhere else, average order
    value rises slightly (+3%). So total November revenue falls versus
    October, and the cause is order VOLUME in Pune (mostly Electronics),
    linked to slow delivery, not lower prices.

THE PLANTED DATA QUALITY PROBLEMS (so the quality checks have something to find):
    about 0.4% duplicate order rows
    about 1.2% of orders with a missing (null) city
    about 0.3% of orders with a negative amount
    about 0.3% of orders pointing at a product_id that does not exist
    about 0.5% of deliveries "delivered" before the order date
    15 orders with the placeholder amount 999999 (outliers), June to September

The random "seed" is fixed, so everyone who runs this gets identical files.
"""

from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Settings for the fake world
# ---------------------------------------------------------------------------

SEED = 42  # fixed seed = same "random" data every time
START_DATE = "2026-06-01"
END_DATE = "2026-11-30"
BASE_ORDERS_PER_DAY = 260  # roughly 50,000 orders over 6 months

# City: (share of customers, main delivery partner)
CITIES = {
    "Mumbai": (0.20, "DP01"),
    "Delhi": (0.18, "DP02"),
    "Bengaluru": (0.16, "DP01"),
    "Pune": (0.16, "DP03"),  # the planted city; DP03 is the partner that gets slow
    "Hyderabad": (0.11, "DP02"),
    "Chennai": (0.10, "DP01"),
    "Kolkata": (0.09, "DP02"),
}

# Category: (number of products, lowest price, highest price, share of orders)
CATEGORIES = {
    "Electronics": (40, 3000, 40000, 0.22),  # the planted category
    "Fashion": (50, 500, 4000, 0.25),
    "Home": (40, 800, 9000, 0.18),
    "Beauty": (30, 200, 2500, 0.15),
    "Grocery": (25, 100, 1500, 0.12),
    "Sports": (15, 600, 7000, 0.08),
}

CHANNELS = ["Organic", "Paid Search", "Social", "Referral", "Email"]
CHANNEL_SHARES = [0.35, 0.25, 0.20, 0.10, 0.10]

N_CUSTOMERS = 12_000

# The planted cause
PLANTED_CITY = "Pune"
PLANTED_CATEGORY = "Electronics"
SLOW_PARTNER = "DP03"
SLOW_FROM = pd.Timestamp("2026-10-25")  # deliveries get slow from this date
DROP_MONTH = 11  # November
DROP_PLANTED_CITY_AND_CATEGORY = 0.70  # 70% of Pune Electronics orders disappear
DROP_PLANTED_CITY_OTHER = 0.25  # 25% of other Pune orders disappear
AOV_UPLIFT_ELSEWHERE = 0.03  # +3% order value elsewhere in November


def make_products(rng: np.random.Generator) -> pd.DataFrame:
    """One row per product: product_id, category, price."""
    rows = []
    number = 1
    for category, (count, low, high, _share) in CATEGORIES.items():
        for _ in range(count):
            price = round(float(rng.uniform(low, high)), -1)  # round to nearest 10
            rows.append({"product_id": f"P{number:04d}", "category": category, "price": price})
            number += 1
    return pd.DataFrame(rows)


def make_customers(rng: np.random.Generator) -> pd.DataFrame:
    """One row per customer: customer_id, city, acquisition_channel, signup_date."""
    city_names = list(CITIES)
    city_shares = [share for share, _partner in CITIES.values()]

    # Signup dates spread from Jan 2025 to the end of November 2026.
    signup_days = pd.date_range("2025-01-01", END_DATE, freq="D")

    return pd.DataFrame(
        {
            "customer_id": [f"C{i:05d}" for i in range(1, N_CUSTOMERS + 1)],
            "city": rng.choice(city_names, size=N_CUSTOMERS, p=city_shares),
            "acquisition_channel": rng.choice(CHANNELS, size=N_CUSTOMERS, p=CHANNEL_SHARES),
            "signup_date": rng.choice(signup_days, size=N_CUSTOMERS).astype("datetime64[D]"),
        }
    )


def make_orders(rng, customers: pd.DataFrame, products: pd.DataFrame) -> pd.DataFrame:
    """One row per order, before any planted drop or quality problems."""
    days = pd.date_range(START_DATE, END_DATE, freq="D")

    # Orders per day: gentle growth, more on weekends, plus random noise.
    growth = np.linspace(1.0, 1.12, len(days))  # +12% from June to November
    weekend = np.where(days.day_of_week >= 5, 1.15, 1.0)
    expected = BASE_ORDERS_PER_DAY * growth * weekend
    orders_per_day = rng.poisson(expected)

    order_dates = np.repeat(days.values, orders_per_day)
    n = len(order_dates)

    # Pick a customer for each order; the order's city is the customer's city.
    customer_index = rng.integers(0, len(customers), size=n)
    picked_customers = customers.iloc[customer_index]

    # Pick a category (by share), then a product inside that category.
    category_names = list(CATEGORIES)
    category_shares = [c[3] for c in CATEGORIES.values()]
    picked_category = rng.choice(category_names, size=n, p=category_shares)
    product_ids = np.empty(n, dtype=object)
    for category in category_names:
        mask = picked_category == category
        options = products.loc[products["category"] == category, "product_id"].values
        product_ids[mask] = rng.choice(options, size=mask.sum())

    prices = products.set_index("product_id")["price"].reindex(product_ids).values
    quantity = rng.choice([1, 1, 1, 2, 2, 3], size=n)
    discount = rng.uniform(0.85, 1.0, size=n)  # 0% to 15% off
    amount = np.round(prices * quantity * discount, 2)

    status = rng.choice(["delivered", "cancelled", "returned"], size=n, p=[0.90, 0.06, 0.04])

    orders = pd.DataFrame(
        {
            "customer_id": picked_customers["customer_id"].values,
            "product_id": product_ids,
            "category": picked_category,  # helper column, removed before saving
            "city": picked_customers["city"].values,
            "amount": amount,
            "status": status,
            "order_date": pd.to_datetime(order_dates),
        }
    )
    return orders


def plant_november_drop(rng, orders: pd.DataFrame) -> pd.DataFrame:
    """Remove some Pune orders in November and nudge order values up elsewhere."""
    in_november = orders["order_date"].dt.month == DROP_MONTH
    in_city = orders["city"] == PLANTED_CITY
    in_category = orders["category"] == PLANTED_CATEGORY

    # Each order gets a random number between 0 and 1. If it falls below the
    # drop rate for its group, that order "never happened".
    roll = rng.random(len(orders))
    drop = (in_november & in_city & in_category & (roll < DROP_PLANTED_CITY_AND_CATEGORY)) | (
        in_november & in_city & ~in_category & (roll < DROP_PLANTED_CITY_OTHER)
    )
    orders = orders[~drop].copy()

    # Slightly bigger baskets everywhere else in November.
    uplift = (orders["order_date"].dt.month == DROP_MONTH) & (orders["city"] != PLANTED_CITY)
    orders.loc[uplift, "amount"] = (orders.loc[uplift, "amount"] * (1 + AOV_UPLIFT_ELSEWHERE)).round(2)
    return orders


def make_delivery(rng, orders: pd.DataFrame) -> pd.DataFrame:
    """One row per shipped order (cancelled orders never ship)."""
    shipped = orders[orders["status"] != "cancelled"]
    n = len(shipped)

    partner_for_city = {city: partner for city, (_share, partner) in CITIES.items()}
    partner = shipped["city"].map(partner_for_city).values

    # Orders are placed at a random time of day.
    placed_at = shipped["order_date"] + pd.to_timedelta(rng.uniform(8, 22, size=n), unit="h")
    promised_at = placed_at + pd.Timedelta(days=3)

    # Normal delivery takes about 2.5 days. The slow partner, from SLOW_FROM,
    # takes 6 to 9 days.
    days_taken = np.clip(rng.normal(2.5, 0.8, size=n), 0.5, None)
    is_slow = (partner == SLOW_PARTNER) & (shipped["order_date"] >= SLOW_FROM).values
    days_taken[is_slow] = rng.uniform(6, 9, size=is_slow.sum())
    delivered_at = placed_at + pd.to_timedelta(days_taken, unit="D")

    return pd.DataFrame(
        {
            "order_id": shipped["order_id"].values,
            "partner_id": partner,
            "promised_at": promised_at.dt.floor("min").values,
            "delivered_at": delivered_at.dt.floor("min").values,
        }
    )


def plant_quality_problems(rng, orders: pd.DataFrame, delivery: pd.DataFrame):
    """Deliberately damage a small share of rows, like real-world messy data."""
    orders = orders.copy()
    delivery = delivery.copy()
    n = len(orders)

    def pick(share: float, size: int) -> np.ndarray:
        """Pick a random set of row positions covering `share` of `size` rows."""
        return rng.choice(size, size=int(size * share), replace=False)

    # 1. Missing city on about 1.2% of orders.
    orders.iloc[pick(0.012, n), orders.columns.get_loc("city")] = None

    # 2. Negative amounts on about 0.3% of orders (a refund typed into the wrong column).
    rows = pick(0.003, n)
    col = orders.columns.get_loc("amount")
    orders.iloc[rows, col] = -orders.iloc[rows, col]

    # 3. Unknown products on about 0.3% of orders (product_id not in products.csv).
    rows = pick(0.003, n)
    orders.iloc[rows, orders.columns.get_loc("product_id")] = [f"P9{i:03d}" for i in range(len(rows))]

    # 4. 15 orders where someone typed the placeholder 999999 because the real
    #    amount was unknown. Placed in June to September only, so they don't
    #    blur the October vs November comparison in the demo.
    summer = np.flatnonzero((orders["order_date"].dt.month <= 9).values)
    rows = rng.choice(summer, size=15, replace=False)
    orders.iloc[rows, col] = 999999.0

    # 5. Deliveries recorded before the order was even placed (about 0.5%).
    rows = pick(0.005, len(delivery))
    order_day = orders.set_index("order_id")["order_date"].reindex(delivery.iloc[rows]["order_id"]).values
    early = pd.to_datetime(order_day) - pd.to_timedelta(rng.integers(1, 4, size=len(rows)), unit="D")
    delivery.iloc[rows, delivery.columns.get_loc("delivered_at")] = early

    # 6. Duplicate order rows (about 0.4%): the same row copied twice.
    duplicates = orders.iloc[pick(0.004, n)]
    orders = pd.concat([orders, duplicates]).sort_values("order_date", kind="stable")

    return orders, delivery


def generate(output_dir: Path) -> dict[str, pd.DataFrame]:
    """Build every table and write each to a CSV file. Returns the tables."""
    rng = np.random.default_rng(SEED)

    products = make_products(rng)
    customers = make_customers(rng)
    orders = make_orders(rng, customers, products)
    orders = plant_november_drop(rng, orders)

    # Give every order an id like O000001, in date order.
    orders = orders.sort_values("order_date", kind="stable").reset_index(drop=True)
    orders.insert(0, "order_id", [f"O{i:06d}" for i in range(1, len(orders) + 1)])

    delivery = make_delivery(rng, orders)
    orders, delivery = plant_quality_problems(rng, orders, delivery)

    # The category lives in products.csv; drop the helper copy from orders.
    orders = orders.drop(columns=["category"])
    orders["order_date"] = orders["order_date"].dt.date

    # customers.city is only used to place orders; keep the table to the plan's columns.
    customers = customers.drop(columns=["city"])

    tables = {"customers": customers, "products": products, "orders": orders, "delivery": delivery}

    output_dir.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        table.to_csv(output_dir / f"{name}.csv", index=False)
    return tables


if __name__ == "__main__":
    # This block runs only when you run the file directly
    # (python data/generate_ecommerce.py), not when another file imports it.
    out = Path(__file__).parent / "raw"
    tables = generate(out)
    for name, table in tables.items():
        print(f"wrote {out / (name + '.csv')}: {len(table):,} rows")
