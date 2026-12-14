-- One row per successful CNY refund; attribution and movement have different dates.
SELECT r.reverse_no, p.trade_no, r.returned_cent, p.paid_day,
       CAST(strptime(r.returned_utc, '%Y-%m-%dT%H:%M:%SZ')
       + INTERVAL '8 hours' AS DATE) AS returned_day
FROM t_reverse_03 AS r
JOIN int_paid AS p USING (trade_no)
WHERE r.decision = 'success'
