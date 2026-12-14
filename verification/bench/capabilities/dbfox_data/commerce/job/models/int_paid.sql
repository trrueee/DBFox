-- One row per paid CNY order. Keep prior purchases for cash-basis returns.
SELECT trade_no, settled_cent, CAST(strptime(paid_utc, '%Y-%m-%dT%H:%M:%SZ')
       + INTERVAL '8 hours' AS DATE) AS paid_day
FROM t_trade_01
WHERE ccy = 'CNY' AND payment_state = 'paid'
