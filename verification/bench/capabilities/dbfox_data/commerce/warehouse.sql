-- Independent, synthetic stock source, keyed by textual SKU and site.
CREATE TABLE inv_07 (
  item_code TEXT NOT NULL, site TEXT NOT NULL, available_units INTEGER NOT NULL,
  PRIMARY KEY(item_code, site)
);
INSERT INTO inv_07 VALUES
 ('0007','east',4),('0007','west',1),('0088','east',3),
 ('7','north',0),('4444','west',20);
