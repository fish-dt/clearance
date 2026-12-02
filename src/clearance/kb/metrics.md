# Metric definitions
## MT-1 Total spend
Total spend is SUM(amount).
## MT-2 Average ticket
Average ticket is AVG(amount) per transaction.
## MT-3 Active customers
Active customers is COUNT(DISTINCT customer_id) in the period asked about.
## MT-4 Transaction count
Transaction count is COUNT(*).
## MT-5 Spend per customer
Spend per customer is SUM(amount) divided by COUNT(DISTINCT customer_id). Return both columns and let the reader divide.
## MT-6 Last quarter
Unless told otherwise, a quarter is a calendar quarter in 2026: Q1 Jan-Mar, Q2 Apr-Jun, Q3 Jul-Sep, Q4 Oct-Dec.
