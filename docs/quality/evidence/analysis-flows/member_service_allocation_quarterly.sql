-- Reproducible quarterly member-service allocation.
-- Inputs are explicit in params. Features use only data through cutoff.
-- RFM direction is intentional: recent, frequent and high-spend members rank higher.
WITH params AS (
 SELECT date('1998-03-31') AS cutoff, date('1998-06-30') AS horizon, 300 AS capacity
), customer AS (
 SELECT p.member,
 MAX(CASE WHEN date(p.trade_day)<=params.cutoff THEN date(p.trade_day) END) AS last_day,
 COUNT(CASE WHEN date(p.trade_day)<=params.cutoff THEN 1 END) AS orders_to_cutoff,
 SUM(CASE WHEN date(p.trade_day)<=params.cutoff THEN p.value_usd ELSE 0 END) AS spend_to_cutoff,
 SUM(CASE WHEN date(p.trade_day)>params.cutoff AND date(p.trade_day)<=params.horizon THEN p.value_usd ELSE 0 END) AS future_revenue,
 COUNT(CASE WHEN date(p.trade_day)>params.cutoff AND date(p.trade_day)<=params.horizon THEN 1 END) AS future_orders
 FROM main.purchases p CROSS JOIN params GROUP BY p.member
), scored AS (
 SELECT member,last_day,orders_to_cutoff,spend_to_cutoff,future_revenue,future_orders,
 CAST(julianday(params.cutoff)-julianday(last_day) AS INTEGER) AS recency_days,
 NTILE(5) OVER (ORDER BY last_day DESC, member) AS recency_rank,
 NTILE(5) OVER (ORDER BY orders_to_cutoff DESC, member) AS freq_rank,
 NTILE(5) OVER (ORDER BY spend_to_cutoff DESC, member) AS monetary_rank
 FROM customer CROSS JOIN params WHERE last_day IS NOT NULL
), ranked AS (
 SELECT member,future_revenue,future_orders,
 ROW_NUMBER() OVER (ORDER BY recency_days ASC, member) AS recency_order,
 ROW_NUMBER() OVER (ORDER BY recency_rank+freq_rank+monetary_rank ASC, member) AS rfm_order
 FROM scored
), chosen AS (
 SELECT 'recency_only' AS strategy,member,future_revenue,future_orders FROM ranked,params WHERE recency_order<=params.capacity
 UNION ALL SELECT 'rfm',member,future_revenue,future_orders FROM ranked,params WHERE rfm_order<=params.capacity
)
SELECT strategy,COUNT(*) AS selected_members,ROUND(SUM(future_revenue),2) AS next_quarter_revenue,
 ROUND(AVG(future_revenue),2) AS avg_revenue,ROUND(100.0*SUM(CASE WHEN future_revenue>0 THEN 1 ELSE 0 END)/COUNT(*),1) AS buyer_rate,
 SUM(future_orders) AS next_quarter_orders FROM chosen GROUP BY strategy ORDER BY strategy;