# data/

Generators for the two demo datasets. Each one plants a known cause, so you can check whether the agent finds the real answer. The generated CSVs are not committed; run a generator (or `run_demo.py`) to create them.

| File | What it makes |
|---|---|
| `generate_ecommerce.py` | Orders, customers, products and deliveries, with a November revenue drop caused by one city and one delivery partner |
| `generate_saas.py` | Accounts, MRR, usage and support tickets, with a November MRR drop |
