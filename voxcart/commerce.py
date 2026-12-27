"""Read-only commerce adapters. All amounts are integer minor units."""

import json
import os
from datetime import date, timedelta
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from .knowledge import ROOT


def commerce():
    return json.loads(
        Path(os.getenv("COMMERCE_FILE", ROOT / "config/commerce.json")).read_text()
    )


def seed_examples(db):
    data = commerce()
    with db.transaction() as run:
        for oid, info in data["orders"].items():
            if "sku" not in info:
                continue
            body = dict(
                info,
                id=oid,
                status=info.get("status", "Delivered"),
                size=info.get("size", data["catalog"][info["sku"]][2]),
                delivered=str(date.today() - timedelta(days=info["days"]))
                if "days" in info
                else None,
            )
            run(
                "INSERT INTO vc_orders VALUES (?,?,0,?) ON CONFLICT DO NOTHING",
                oid,
                "C1",
                json.dumps(body),
            )


class Item(BaseModel):
    item_id: str
    product: str
    sku: str
    size: str
    color: str
    unit: int = Field(ge=0)
    quantity: int = Field(gt=0)
    returned: int = Field(ge=0)
    discount: int = Field(ge=0)
    tax: int = Field(ge=0)
    paid: int = Field(ge=0)
    prior: int = Field(ge=0)
    final: bool

    @model_validator(mode="after")
    def totals(self):
        if (
            self.paid != self.unit * self.quantity - self.discount + self.tax
            or self.prior > self.paid
            or self.returned > self.quantity
            or self.discount > self.unit * self.quantity
        ):
            raise ValueError("Inconsistent order totals")
        return self


def facts(order, cid, data, manifest, *, action=None):
    if not order:
        return None
    profile = data["customers"][cid]
    raw = {**data["orders"].get(order["id"], {}), **order}
    items = []
    for index, line in enumerate(raw.get("items", [raw]), 1):
        sku = line["sku"]
        category, price, size, color = data["catalog"][sku]
        qty = line.get("quantity", 1)
        items.append(
            Item(
                item_id=str(index),
                product=category,
                sku=sku,
                size=line.get("size") or size,
                color=line.get("color", color),
                unit=line.get("unit", price),
                quantity=qty,
                returned=line.get("returned", 0)
                + (
                    line.get("awaiting_receipt", 0) + line.get("inspected", 0)
                    if action in {"return", "exchange", "damage"}
                    else 0
                ),
                discount=line.get("discount", 0),
                tax=line.get("tax", 0),
                paid=line.get("paid", price * qty),
                prior=line.get("prior", 0),
                final=line.get("final", False),
            ).model_dump()
        )
    date_key = raw.get("purchased", "")[5:10]
    period = manifest["holiday"]["terms"]
    holiday = (
        period["start"] <= date_key <= period["end"]
        if date_key
        else raw.get("holiday", False)
    )
    delivered = raw.get("delivered")
    age = (date.today() - date.fromisoformat(delivered)).days if delivered else None
    if age is not None and age < 0:
        raise ValueError("Future delivery")
    return {
        "id": raw["id"],
        "version": raw["version"],
        "status": raw["status"].title(),
        "items": items,
        "verified": profile["verified"],
        "region": profile["region"],
        "age": age,
        "holiday": holiday,
        "age_hours": raw.get("age_hours"),
        "clear": raw.get("fulfillment_clear"),
        "shipping": raw.get("shipping", 0),
    }


class Availability(BaseModel):
    available: bool
    known: bool
    requested: str
    atp: int = Field(ge=0)
    alternatives: list[str]
    difference: int | None
    same: bool


def inventory(item, request, terms):
    variants = commerce()["inventory"]
    original = f"{item['sku']}-{item['size']}-{item['color']}"
    desired = (
        request.get("sku")
        or f"{item['sku']}-{request.get('size') or item['size']}-{request.get('color') or item['color']}"
    )
    if request["action"] == "damage":
        desired = original
    allowed = [
        v for v in variants if v["product"] == item["sku"] or not terms["same_product"]
    ]
    found = next((v for v in allowed if v["sku"].lower() == desired.lower()), None)
    qty = request["quantity"]
    if found and (
        request["action"] == "exchange"
        and (
            (request.get("size") and found["size"] != request["size"])
            or (request.get("color") and found["color"] != request["color"])
        )
    ):
        found = None
    return Availability(
        available=bool(found and (found["atp"] >= qty or not terms["require_stock"])),
        known=bool(found),
        requested=desired,
        atp=found["atp"] if found else 0,
        alternatives=[
            v["sku"]
            for v in allowed
            if v["atp"] >= qty and v["sku"] not in {original, desired}
        ],
        difference=(found["price"] - item["unit"]) * qty if found else None,
        same=desired.lower() == original.lower(),
    ).model_dump()


class Estimate(BaseModel):
    original: int
    discount: int
    tax: int
    fee: int
    prior: int
    estimated: int
    currency: str
    approval: bool
    method: str


def refund(item, qty, terms):
    if not 0 < qty <= item["quantity"] - item["returned"]:
        raise ValueError("Invalid quantity")

    def share(total):
        # Allocate residual cents to the earliest units, including earlier returns.
        units, remainder = divmod(total, item["quantity"])
        return units * qty + min(qty, max(0, remainder - item["returned"]))

    original = item["unit"] * qty
    discount, tax = share(item["discount"]), share(item["tax"])
    fee = terms["fee"]
    if fee < 0:
        raise ValueError("Invalid fee")
    amount = max(0, min(item["paid"] - item["prior"], original - discount + tax - fee))
    return Estimate(
        original=original,
        discount=discount,
        tax=tax,
        fee=fee,
        prior=item["prior"],
        estimated=amount,
        currency=terms["currency"],
        approval=amount > terms["limit"],
        method=terms["method"],
    ).model_dump()
