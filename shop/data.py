"""Tables and made-up data for the demo shop."""
PRODUCTS, CUSTOMERS, ORDERS_EACH, ITEMS_EACH, REVIEWS_EACH = 1000, 200, 100, 3, 100

SQL = f"""
CREATE TABLE settings (key text PRIMARY KEY, value text NOT NULL);
INSERT INTO settings VALUES ('currency', 'USD'), ('tax_percent', '8');

CREATE TABLE products (id int PRIMARY KEY, name text NOT NULL, price_cents int NOT NULL, sold int NOT NULL);
INSERT INTO products SELECT i, 'Product ' || i, 100 + (i * 37) % 9000, (i * 7919) % 10000
  FROM generate_series(1, {PRODUCTS}) i;
CREATE INDEX ON products (sold DESC);

CREATE TABLE orders (id int PRIMARY KEY, customer_id int NOT NULL, day int NOT NULL);
INSERT INTO orders SELECT i, 1 + i % {CUSTOMERS}, i % 365 FROM generate_series(1, {CUSTOMERS * ORDERS_EACH}) i;
CREATE INDEX ON orders (customer_id);

CREATE TABLE order_items (order_id int NOT NULL, product_id int NOT NULL, quantity int NOT NULL);
INSERT INTO order_items SELECT o, 1 + (o * 31 + n * 17) % {PRODUCTS}, 1 + n
  FROM generate_series(1, {CUSTOMERS * ORDERS_EACH}) o, generate_series(1, {ITEMS_EACH}) n;
CREATE INDEX ON order_items (order_id);

CREATE TABLE reviews (id int PRIMARY KEY, product_id int NOT NULL, stars int NOT NULL, body text NOT NULL);
INSERT INTO reviews SELECT i, 1 + i % {PRODUCTS}, 1 + i % 5, 'Made-up review number ' || i
  FROM generate_series(1, {PRODUCTS * REVIEWS_EACH}) i;
CREATE INDEX ON reviews (product_id);
ANALYZE;
"""
