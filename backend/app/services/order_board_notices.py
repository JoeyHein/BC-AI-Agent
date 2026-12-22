"""Customer "your order shipped" notes. Drafts only.

There is no send path. Joey approves each one before it leaves the building.
"""
from __future__ import annotations


def customer_ship_drafts(rows: list) -> list:
    drafts = []
    seen = set()
    for row in rows or []:
        if not row.get("packing_slip_in"):
            continue
        so = str(row.get("sales_order") or "").strip()
        if not so or so in seen:
            continue
        seen.add(so)
        customer = str(row.get("customer_name") or "").strip()
        po = str(row.get("purchase_order") or "").strip()
        greeting = customer or "there"
        drafts.append({
            "status": "draft",
            "sent": False,
            "sales_order": so,
            "customer_name": customer,
            "purchase_order": po,
            "subject": f"Your order {so} has shipped",
            "body": (
                f"Hello {greeting},\n\n"
                f"Your order {so} has shipped"
                + (f" (purchase order {po})" if po else "")
                + ".\n"
            ),
        })
    return drafts
