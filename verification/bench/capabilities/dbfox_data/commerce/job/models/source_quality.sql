-- Each row is a stable rule ID with an exact violation count.
SELECT 'trade_unique' AS rule, COUNT(*) - COUNT(DISTINCT trade_no) AS violations FROM t_trade_01
UNION ALL SELECT 'line_unique', COUNT(*) - COUNT(DISTINCT detail_no) FROM t_basket_12
UNION ALL SELECT 'refund_unique', COUNT(*) - COUNT(DISTINCT reverse_no) FROM t_reverse_03
UNION ALL SELECT 'stock_unique', COUNT(*) - COUNT(DISTINCT (item_code, site)) FROM inv_07
UNION ALL SELECT 'trade_domain', COUNT(*) FROM t_trade_01
 WHERE payment_state NOT IN ('open','paid','void') OR ccy NOT IN ('CNY','USD')
    OR list_cent < 0 OR settled_cent < 0 OR settled_cent > list_cent
    OR (payment_state = 'paid' AND paid_utc IS NULL)
    OR (payment_state = 'open' AND (paid_utc IS NOT NULL OR settled_cent <> 0))
    OR paid_utc < opened_utc
UNION ALL SELECT 'line_domain', COUNT(*) FROM t_basket_12
 WHERE detail_no <= 0 OR units <= 0 OR subtotal_cent < 0
UNION ALL SELECT 'stock_domain', COUNT(*) FROM inv_07 WHERE available_units < 0
UNION ALL SELECT 'line_order', COUNT(*) FROM t_basket_12 AS b
 LEFT JOIN t_trade_01 AS p USING(trade_no) WHERE p.trade_no IS NULL
UNION ALL SELECT 'line_balance', COUNT(*) FROM t_trade_01 AS p
 LEFT JOIN (SELECT trade_no, SUM(subtotal_cent) AS item_total FROM t_basket_12 GROUP BY trade_no) AS b
 USING(trade_no) WHERE b.item_total IS NULL OR b.item_total <> p.settled_cent
UNION ALL SELECT 'refund_domain', COUNT(*) FROM t_reverse_03 AS r
 LEFT JOIN t_trade_01 AS p USING(trade_no)
 WHERE p.trade_no IS NULL OR p.payment_state <> 'paid' OR r.returned_cent <= 0
    OR r.decision NOT IN ('success','failed','pending')
    OR (r.decision = 'success' AND r.returned_utc IS NULL)
    OR r.returned_utc < p.paid_utc
UNION ALL SELECT 'refund_balance', COUNT(*) FROM t_trade_01 AS p
 JOIN (SELECT trade_no, SUM(returned_cent) AS total FROM t_reverse_03
       WHERE decision = 'success' GROUP BY trade_no) AS r USING(trade_no)
 WHERE r.total > p.settled_cent
