"""Scope, recall and ranking in the product catalog."""
from verification.tests.system import test_catalog_search

catalog = test_catalog_search.catalog


def test_rank_common_fields_by_parent_evidence_before_limiting(catalog):
    _, _, _, search, refresh = catalog
    common = [{"column_name": "amount", "column_comment": "金额"}]
    refresh(
        *[dict(table_schema="archive", table_name=f"order_{i}", columns=common)
          for i in range(80)],
        dict(table_schema="live", table_name="order_events", comment="客户退款记录",
             columns=[*common, *({"column_name": f"attr_{i}"} for i in range(500))]),
    )
    a, b, c = search("live order amount", "每月退款金额", "退款", limit=1).searches
    assert a.results[0]["name"] == b.results[0]["name"] == "order_events.amount"
    assert a.results[0]["matched_fields"] == ["schema_name", "table_name", "column_name"]
    assert b.results[0]["matched_fields"] == ["table_comment", "comment"]
    assert c.results[0]["type"] == "table"
    assert search("退款", limit=20).returned_count == 1


def test_comment_punctuation_and_long_chinese_tail(catalog):
    _, _, _, search, refresh = catalog
    refresh(dict(table_name="transactions", columns=[
        {"column_name": "price", "column_comment": "unit_price"},
        {"column_name": "event_time", "column_comment": "到账日期"},
    ]))
    a, b = search("unit_price", "在最近两个月内找出各个不同地区的首次购买用户分别对应订单的实际到账日期").searches
    assert a.results[0]["reasons"] == ["exact_comment"]
    assert b.results[0]["column_name"] == "event_time"
    assert len(b.tokens) == 32
    refresh(dict(table_name="replacement"))
    assert not search("unit_price", "到账日期").candidates
