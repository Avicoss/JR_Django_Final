# 9. The variant is the sellable unit, not the product

Status: accepted (2026-08-28)

## Context

The assignment puts price and stock directly on the product, which assumes that a
product and a thing a customer can buy are the same object.

Fishing tackle does not work that way. A reel is sold by spool size, line by diameter
and spool length, hooks by size, rods by length and casting weight. Those differ in
price, in what is left on the shelf and in barcode. They are not different products: the
customer looks for one reel and then chooses which one of it to buy. Modelling them as
separate products duplicates the description, the images and the reviews, and splits the
search result for one item into six.

Putting price and stock on the product forces that duplication, and unwinding it later
means touching the cart, orders, stock and every URL in the catalogue at once.

## Decision

A product is the catalogue entry: name, description, category, brand, images. It carries
no price.

A variant is what is bought: SKU, distinguishing attributes, price. Every product has at
least one variant, including a product sold in only one form.

The cart, orders and the stock ledger reference the variant. Nothing in the purchase path
references a product.

The attributes that distinguish variants live in a JSONB column rather than an attribute
model. Neither the assignment nor the storefront needs faceted filtering over them, and
one column with a GIN index answers that question if it is ever asked.

## Consequences

Price and stock sit on the object that actually has them, and the invariant that a
customer buys a specific thing holds without the checkout having to guess.

The listing has to show a price for a product that has several, so the catalogue query
annotates the lowest one. That annotation is the price the customer sees before opening
the card, and it must not be mistaken for the price they pay.

The assignment's checklist reads `price` and `stock` on the product. The deviation is
recorded in `docs/CHECKLIST.md` with the reasoning, and the storefront still shows a
price on every product listing, so the behaviour it checks is present.

JSONB attributes are unvalidated. Nothing stops one variant carrying `spool_size` and
another `spoolSize`, and nothing will notice until a filter over them returns half the
rows. The controlled vocabulary belongs with the faceted filtering that would need it;
until then the admin is the only writer and the risk is accepted knowingly.

A single-variant product costs one extra row and one extra join. That is the price of not
having two shapes of product in the same table.
