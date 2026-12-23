-- The same result without stopping the application.
SET lock_timeout = '3s';
ALTER TABLE item ADD COLUMN sku uuid;
ALTER TABLE item ALTER COLUMN sku SET DEFAULT gen_random_uuid();
CREATE INDEX CONCURRENTLY item_price ON item (price);
ALTER TABLE item ADD CONSTRAINT item_shop FOREIGN KEY (shop_id) REFERENCES shop (id) NOT VALID;
ALTER TABLE item VALIDATE CONSTRAINT item_shop;
-- Old rows are filled by a job, 1000 at a time.
UPDATE item SET sku = gen_random_uuid() WHERE sku IS NULL AND id BETWEEN 1 AND 1000;
