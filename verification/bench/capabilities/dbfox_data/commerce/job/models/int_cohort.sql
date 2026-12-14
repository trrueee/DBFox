-- Aggregate refund attempts to order grain before adding payment amounts.
-- All successful events before the exclusive cut-off of this reporting week.
SELECT p.trade_no, p.paid_day, p.settled_cent, COALESCE(r.refund, 0)::BIGINT AS refund
FROM int_paid AS p
JOIN period_days AS d ON p.paid_day = d.local_day
LEFT JOIN (
    SELECT trade_no, SUM(returned_cent) AS refund
    FROM int_returns
    WHERE returned_day < (SELECT MAX(local_day) + 1 FROM period_days)
    GROUP BY trade_no
) AS r ON p.trade_no = r.trade_no
