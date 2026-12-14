-- Separate line and inventory grains. Missing inventory is unknown, not zero.
-- Compare period demand against one fixed stock snapshot, not historical stock.
SELECT demand.sku, demand.units::BIGINT AS units, demand.paid::BIGINT AS paid_cent,
       supply.stock::BIGINT AS stock,
       CASE WHEN supply.stock IS NULL THEN NULL
            ELSE greatest(demand.units - supply.stock, 0)::BIGINT END AS shortage
FROM (
    SELECT b.sku_ref AS sku, SUM(b.units) AS units, SUM(b.subtotal_cent) AS paid
    FROM t_basket_12 AS b JOIN int_cohort AS c ON b.trade_no = c.trade_no GROUP BY b.sku_ref
) AS demand
LEFT JOIN (
    SELECT item_code, SUM(available_units) AS stock FROM inv_07 GROUP BY item_code
) AS supply ON demand.sku = supply.item_code
