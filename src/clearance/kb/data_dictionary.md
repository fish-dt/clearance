# Data dictionary: transactions
## DD-1 Table
transactions holds one row per card or account transaction in 2026. Always filter by txn_date. Query it as the table named transactions.
## DD-2 Dimensions
segment (retail, premium, student, smb), city, age_band (18-24, 25-34, 35-49, 50-64, 65+), merchant_category, merchant_name, channel (online, pos, atm, transfer). These are the columns you may group by.
## DD-3 Measures
amount is the transaction value in USD. It may only be aggregated with SUM, AVG, MIN or MAX.
## DD-4 Customers
customer_id identifies a customer. It may only be used inside COUNT(DISTINCT customer_id), for example to count active customers.
## DD-5 Dates
txn_date is a date. Use DATE_TRUNC('month', txn_date) to group by month. Always include a txn_date filter such as txn_date >= DATE '2026-01-01'.
