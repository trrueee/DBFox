-- Synthetic development fixture. UTC strings are canonical ISO-8601, amounts in
-- currency minor units. Every sale is recorded once; item lines and refund
-- attempts both have finer grains and must not be joined naively.
PRAGMA foreign_keys = ON;
CREATE TABLE t_trade_01(
  trade_no TEXT PRIMARY KEY, buyer_ref TEXT NOT NULL, ccy TEXT NOT NULL,
  payment_state TEXT NOT NULL, opened_utc TEXT NOT NULL, paid_utc TEXT,
  list_cent INTEGER NOT NULL, settled_cent INTEGER NOT NULL
);
CREATE TABLE t_basket_12(
  detail_no INTEGER PRIMARY KEY, trade_no TEXT NOT NULL REFERENCES t_trade_01,
  sku_ref TEXT NOT NULL, units INTEGER NOT NULL, subtotal_cent INTEGER NOT NULL
);
CREATE TABLE t_reverse_03(
  reverse_no TEXT PRIMARY KEY, trade_no TEXT NOT NULL REFERENCES t_trade_01,
  decision TEXT NOT NULL, returned_utc TEXT, returned_cent INTEGER NOT NULL
);

INSERT INTO t_trade_01 VALUES
 ('A00','C0','CNY','paid', '2026-09-20T00:00:00Z','2026-09-30T15:59:59Z',10500,9900),
 ('A01','C1','CNY','paid', '2026-09-30T12:00:00Z','2026-09-30T16:00:00Z', 1200,1000),
 ('A02','C2','CNY','paid', '2026-10-01T11:00:00Z','2026-10-01T15:59:59Z', 2500,2500),
 ('A03','C1','CNY','paid', '2026-10-01T15:30:00Z','2026-10-01T16:00:00Z', 1100,1000),
 ('A04','C3','CNY','paid', '2026-10-07T13:37:00Z','2026-10-07T15:59:59Z', 5300,4500),
 ('A05','C2','CNY','paid', '2026-10-07T15:59:00Z','2026-10-07T16:00:00Z', 9100,8800),
 ('A06','C1','CNY','void', '2026-10-03T08:05:00Z','2026-10-03T12:01:00Z', 9999,9999),
 ('A07','C1','USD','paid', '2026-10-03T08:05:00Z','2026-10-03T12:00:30Z', 1700,1300),
 ('A08','C4','CNY','open', '2026-10-02T01:12:41Z',NULL, 7900,0),
 ('A09','C4','CNY','paid', '2026-10-04T11:00:00Z','2026-10-04T12:00:00Z',  200,0);
INSERT INTO t_basket_12 VALUES
 (1,'A00','0007',1,9900),(2,'A01','0007',2,600),(3,'A01','0088',1,400),
 (4,'A02','0007',2,2500),(5,'A03','7',1,1000),(6,'A04','0007',3,3000),
 (7,'A04','0088',1,1500),(8,'A05','7',1,8800),(9,'A06','0999',5,9999),
 (10,'A07','0007',4,1300),(11,'A08','0088',3,0),(12,'A09','0999',2,0);
INSERT INTO t_reverse_03 VALUES
 ('R01','A00','success','2026-09-30T16:00:00Z',500),
 ('R02','A00','failed', '2026-10-01T03:15:00Z',200),
 ('R03','A01','success','2026-10-01T03:09:00Z',100),
 ('R04','A01','success','2026-10-02T06:09:00Z',200),
 ('R05','A01','pending',NULL,400),
 ('R06','A02','success','2026-10-07T16:00:00Z',2500),
 ('R07','A03','failed', '2026-10-02T05:31:11Z',800),
 ('R08','A04','success','2026-10-07T15:59:59Z',600),
 ('R09','A07','success','2026-10-06T03:14:15Z',200);
