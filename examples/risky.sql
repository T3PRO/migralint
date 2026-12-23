-- A migration that looks harmless in review.
ALTER TABLE item ADD COLUMN sku uuid DEFAULT gen_random_uuid();
CREATE INDEX item_price ON item (price);
ALTER TABLE item ADD CONSTRAINT item_shop FOREIGN KEY (shop_id) REFERENCES shop (id);
UPDATE item SET price = price * 100;
