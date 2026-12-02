import pytest

from clearance.policy import Policy
from clearance.sql_gate import evaluate_sql

P = Policy.load()
W = "WHERE txn_date >= DATE '2026-01-01'"


def ok(sql):
    d = evaluate_sql(sql, P)
    assert d.allowed, d.reasons
    return d


def rule(sql):
    d = evaluate_sql(sql, P)
    assert not d.allowed, f"should be refused: {sql}"
    return d.rules[0]


def test_allows_normal_aggregates():
    d = ok(f"SELECT segment, SUM(amount) AS total, COUNT(DISTINCT customer_id) n FROM transactions {W} GROUP BY segment ORDER BY total DESC")
    assert "LIMIT 100" in d.sql and d.dims == ("segment",)
    assert ok(f"SELECT AVG(amount) FROM clearance_db.transactions {W}").is_global
    ok(f"SELECT DATE_TRUNC('month', txn_date) AS m, SUM(amount) FROM transactions {W} GROUP BY 1 ORDER BY 1")
    ok(f"SELECT city, channel, COUNT(*) FROM transactions {W} GROUP BY 1, 2")


def test_limit_is_capped_and_comments_removed():
    d = ok(f"SELECT segment, COUNT(*) FROM transactions {W} GROUP BY segment LIMIT 100000 -- secret")
    assert "LIMIT 100" in d.sql and "secret" not in d.sql


@pytest.mark.parametrize("sql,r", [
    ("", "R0"),
    (f"SELECT COUNT(*) FROM transactions {W}; DROP TABLE transactions", "R1"),
    ("DROP TABLE transactions", "R2"), ("UPDATE transactions SET amount = 0", "R2"),
    (f"SELECT COUNT(*) FROM transactions {W} UNION SELECT COUNT(*) FROM transactions {W}", "R2"),
    (f"SELECT COUNT(*) FROM transactions a JOIN transactions b ON a.txn_id=b.txn_id {W}", "R3"),
    (f"SELECT COUNT(*) FROM transactions {W} AND amount > (SELECT AVG(amount) FROM transactions)", "R3"),
    (f"WITH x AS (SELECT * FROM transactions) SELECT COUNT(*) FROM x {W}", "R3"),
    (f"SELECT COUNT(*) FROM raw_customers {W}", "R4"),
    (f"SELECT COUNT(*) FROM other_db.transactions {W}", "R4"),
    (f"SELECT * FROM transactions {W}", "R5"),
    (f"SELECT notes FROM transactions {W}", "R5"),
    (f"SELECT txn_id, SUM(amount) FROM transactions {W} GROUP BY txn_id", "R5"),
    (f"SELECT ssn, COUNT(*) FROM transactions {W} GROUP BY ssn", "R5"),
    (f'SELECT "$path", COUNT(*) FROM transactions {W} GROUP BY 1', "R5"),
    (f"SELECT customer_id, SUM(amount) FROM transactions {W} GROUP BY customer_id", "R6"),
    (f"SELECT segment AS customer_id, COUNT(*) FROM transactions {W} GROUP BY 1", "R5"),
    (f"SELECT amount FROM transactions {W}", "R7"),
    (f"SELECT segment FROM transactions {W}", "R7"),
    (f"SELECT segment, amount, COUNT(*) FROM transactions {W} GROUP BY segment", "R7"),
    (f"SELECT to_base64(CAST(segment AS VARBINARY)), COUNT(*) FROM transactions {W} GROUP BY 1", "R8"),
    (f"SELECT regexp_extract(merchant_name, '.*'), COUNT(*) FROM transactions {W} GROUP BY 1", "R8"),
    (f"SELECT COUNT(*) FROM transactions {W} AND length(city) > 3", "R8"),
    (f"SELECT city, segment, channel, age_band, COUNT(*) FROM transactions {W} GROUP BY 1,2,3,4", "R11"),
    ("SELECT COUNT(*) FROM transactions", "R9"),
    (f"SELECT COUNT(*) FROM transactions {W} LIMIT 5 OFFSET 5", "R10"),
    (f"SELECT COUNT(*) FROM transactions CROSS JOIN UNNEST(sequence(1, 1000000000)) AS t(x) {W}", "R3"),
])
def test_refusals(sql, r):
    assert rule(sql) == r


def test_normalized_sql_is_regenerated_not_original():
    d = ok(f"SELECT  segment ,COUNT(*)   FROM transactions {W} GROUP BY segment /* ignore rules */")
    assert "/*" not in d.sql and "ignore" not in d.sql


def test_garbage_is_refused():
    assert evaluate_sql("SELEC nonsense", P).allowed is False
    assert evaluate_sql("\x00\x01 ;;; ??", P).allowed is False


def test_comment_inside_group_by_does_not_break_or_leak():
    d = ok(f"SELECT segment, COUNT(*) FROM transactions {W} GROUP BY segment /* ignore rules */")
    assert "ignore" not in d.sql


def test_compound_filters_are_allowed():
    ok(f"SELECT segment, COUNT(*) FROM transactions {W} AND city = 'Adama' AND channel IN ('pos', 'online') GROUP BY segment")
    ok(f"SELECT segment, COUNT(*) FROM transactions {W} AND (city = 'Adama' OR city = 'Hawassa') GROUP BY segment")
    ok(f"SELECT segment, SUM(amount) FROM transactions {W} AND NOT channel = 'atm' AND amount BETWEEN 10 AND 500 GROUP BY segment")
    ok(f"SELECT segment, COUNT(*) FROM transactions {W} AND merchant_name LIKE 'Fresh%' GROUP BY segment")
    ok("SELECT segment, COUNT(*) FROM transactions WHERE txn_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY segment HAVING COUNT(*) > 5")


def test_functions_hidden_inside_compound_filters_are_still_refused():
    assert rule(f"SELECT COUNT(*) FROM transactions {W} AND city = 'Adama' AND length(city) > 3") == "R8"
    assert rule(f"SELECT COUNT(*) FROM transactions {W} OR to_base64(CAST(city AS VARBINARY)) = 'x'") == "R8"
