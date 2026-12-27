---
{
  "id": "CAN",
  "version": 1,
  "category": "cancel",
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
  "conditions": "Created and confirmed orders can be cancelled. Processing orders require a positive fulfillment check before dispatch.",
  "exceptions": "Shipped, delivered and already cancelled orders cannot be cancelled.",
  "approval": "Unconfirmed processing holds require staff review.",
  "terms": {
    "allowed": [
      "Created",
      "Confirmed"
    ],
    "validate": [
      "Processing"
    ]
  }
}
---
# CAN-1 Cancellation before dispatch

Created and confirmed orders can be cancelled. Processing orders require a positive fulfillment check before dispatch.

Shipped, delivered and already cancelled orders cannot be cancelled.

Unconfirmed processing holds require staff review.
