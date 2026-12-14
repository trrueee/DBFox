-- Full date spine. A day without sales can still have outgoing refunds.
SELECT CAST(d.local_day AS VARCHAR) AS local_day,
       COALESCE(c.order_n, 0)::BIGINT AS orders_paid,
       COALESCE(c.paid, 0)::BIGINT AS paid_cent,
       COALESCE(c.refund, 0)::BIGINT AS cohort_refund_cent,
       (COALESCE(c.paid, 0) - COALESCE(c.refund, 0))::BIGINT AS cohort_net_cent,
       COALESCE(e.refund, 0)::BIGINT AS cash_refund_cent,
       (COALESCE(c.paid, 0) - COALESCE(e.refund, 0))::BIGINT AS cash_net_cent
FROM period_days AS d
LEFT JOIN (
    SELECT paid_day, COUNT(*) AS order_n, SUM(settled_cent) AS paid, SUM(refund) AS refund
    FROM int_cohort GROUP BY paid_day
) AS c ON d.local_day = c.paid_day
LEFT JOIN (
    SELECT returned_day, SUM(returned_cent) AS refund FROM int_returns GROUP BY returned_day
) AS e ON d.local_day = e.returned_day
