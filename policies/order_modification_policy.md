---
{
  "id": "MOD",
  "version": 1,
  "category": "address",
  "start": "2024-01-01",
  "end": "2035-12-31",
  "regions": [
    "US"
  ],
  "products": [
    "apparel",
    "footwear",
    "accessories"
  ],
  "conditions": "A verified owner may change a US address on created, confirmed or processing orders before the four-hour fulfillment cutoff. Supply street number and name, city, state and five-digit ZIP.",
  "exceptions": "Dispatched and locked orders are excluded. Alaska and Hawaii add $15.00 to standard shipping.",
  "approval": "Recalculate shipping and obtain separate confirmation for a price change.",
  "terms": {
    "allowed": [
      "Created",
      "Confirmed",
      "Processing"
    ],
    "cutoff_hours": 4,
    "pattern": "^\\d{1,6} [A-Za-z][A-Za-z .'-]{1,60}, [A-Za-z .'-]+, [A-Z]{2} \\d{5}$",
    "surcharges": {
      "AK": 1500,
      "HI": 1500
    }
  }
}
---
# MOD-1 Shipping address changes

A verified owner may change a US address on created, confirmed or processing orders before the four-hour fulfillment cutoff. Supply street number and name, city, state and five-digit ZIP.

Dispatched and locked orders are excluded. Alaska and Hawaii add $15.00 to standard shipping.

Recalculate shipping and obtain separate confirmation for a price change.
