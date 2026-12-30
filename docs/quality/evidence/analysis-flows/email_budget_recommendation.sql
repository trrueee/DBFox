-- Reproducible 60,000-recipient budget comparison.
-- SQLite-safe: every derived column is uniquely named before the final SELECT.
WITH segment_totals AS (
  SELECT segment, COUNT(*) AS customer_count, SUM(spend) AS total_sales
  FROM main.mailing
  GROUP BY segment
), baseline AS (
  SELECT total_sales * 1.0 / customer_count AS baseline_avg_sales
  FROM segment_totals
  WHERE segment = 'No E-Mail'
), offers AS (
  SELECT
    s.segment,
    s.customer_count,
    s.total_sales * 1.0 / s.customer_count AS treatment_avg_sales,
    b.baseline_avg_sales,
    60000 AS recipient_count,
    0.35 AS contribution_rate,
    CASE WHEN s.segment = 'Mens E-Mail' THEN 0.21 ELSE 0.11 END AS unit_price
  FROM segment_totals AS s
  CROSS JOIN baseline AS b
  WHERE s.segment IN ('Mens E-Mail', 'Womens E-Mail')
), metrics AS (
  SELECT
    segment, customer_count, recipient_count, treatment_avg_sales,
    baseline_avg_sales,
    treatment_avg_sales - baseline_avg_sales AS incremental_avg_sales,
    unit_price, contribution_rate,
    unit_price * recipient_count AS total_quote,
    (treatment_avg_sales - baseline_avg_sales) * recipient_count AS incremental_sales,
    (treatment_avg_sales - baseline_avg_sales) * recipient_count * contribution_rate AS expected_contribution
  FROM offers
)
SELECT
  segment, customer_count, recipient_count,
  treatment_avg_sales, baseline_avg_sales, incremental_avg_sales,
  incremental_sales, expected_contribution, unit_price, total_quote,
  unit_price / contribution_rate AS break_even_incremental_avg_sales,
  expected_contribution - total_quote AS expected_net,
  (expected_contribution - total_quote) / total_quote AS roi_on_quote,
  (expected_contribution - total_quote) / expected_contribution AS expected_contribution_cushion
FROM metrics
ORDER BY expected_net DESC;
