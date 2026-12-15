"""Read-only before/after of order-board colours against live Business Central.

Writes nothing to the portal database and nothing to Business Central.
The "before" count uses only purchase-order text (no Work Description,
no PurchaseOrderCard). The "after" count runs the stored-board sync in
a throwaway sqlite database.
"""
from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.models import (  # noqa: E402
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    OrderBoardPoNote,
    OrderBoardSyncRun,
)
from app.integrations.bc.client import bc_client  # noqa: E402
from app.services.order_board_service import assemble  # noqa: E402
from app.services.order_board_status import (  # noqa: E402
    classify_row,
    is_upwardor,
    receipt_status,
    sent_signal,
    so_numbers_on_purchase_order,
)
from app.services.late_orders import normalize_so  # noqa: E402
from app.services.order_board_sync import apply_snapshot, merge_purchase_order_cards  # noqa: E402


def _before(sales, purchase_orders) -> dict:
    """Previous linker: v2 purchase-order text only, sent = Open/Released."""
    stripped = []
    for po in purchase_orders:
        copy = dict(po)
        copy.pop("yourReference", None)
        copy.pop("your_reference", None)
        copy.pop("Your_Reference", None)
        copy.pop("vendor_order_no", None)
        copy.pop("vendorOrderNo", None)
        stripped.append(copy)
    linked = {normalize_so(order.get("number")): [] for order in sales}
    for po in stripped:
        if "cancel" in str(po.get("status") or "").lower():
            continue
        for so in so_numbers_on_purchase_order(po, {}):
            if so in linked:
                linked[so].append(po)
    red = 0
    rows = 0
    for so, pos in linked.items():
        group = pos or [None]
        for po in group:
            rows += 1
            sent = bool(po) and bool(sent_signal(po)["sent"])
            received = bool(po) and receipt_status(po) == "Received"
            colour, _badges = classify_row(
                stock="none",
                has_po=po is not None,
                sent=sent,
                received=received,
                upwardor=bool(po) and is_upwardor(po.get("vendorNumber"), po.get("vendorName")),
                packing_slip_in=False,
            )
            if colour == "red":
                red += 1
        del so
    return {"rows": rows, "red": red}


def main() -> int:
    sales = bc_client.list_all_sales_orders()
    purchase_orders = bc_client.list_all_purchase_orders()
    receipts = bc_client.list_purchase_receipt_headers()
    work, wd_error = bc_client.read_order_board_work_descriptions()
    cards, card_error = bc_client.list_purchase_order_cards()
    before = _before(sales, purchase_orders)
    merge_purchase_order_cards(purchase_orders, cards)
    engine = create_engine("sqlite://")
    for table in (
        OrderBoardOrder.__table__,
        OrderBoardOverride.__table__,
        OrderBoardPoLink.__table__,
        OrderBoardPoNote.__table__,
        OrderBoardSyncRun.__table__,
    ):
        table.create(engine)
    db = sessionmaker(bind=engine)()
    apply_snapshot(
        db,
        sales,
        purchase_orders,
        receipts,
        work,
        [],
        purchase_order_cards=cards,
    )
    board = assemble(db)
    pairs = {
        "SO-001241": "PO-000978",
        "SO-001390": "PO-001105",
        "SO-001429": "PO-001146",
        "SO-001437": "PO-001174",
        "SO-001444": "PO-001174",
        "SO-001445": "PO-001157",
    }
    shown = {}
    for row in board["rows"]:
        shown.setdefault(row["sales_order"], set()).add(row["purchase_order"])
    print(f"sales_orders {board['sales_order_count']}")
    print(f"work_description {('failed: ' + wd_error) if wd_error else len(work)}")
    print(f"purchase_order_cards {('failed: ' + card_error) if card_error else len(cards)}")
    print(f"before_rows {before['rows']} before_red {before['red']}")
    print(f"after_rows {board['row_count']} after_red {board['colour_counts'].get('red')}")
    print(f"after_colours {board['colour_counts']}")
    for so, po in pairs.items():
        have = shown.get(so) or set()
        print(f"{so} {po} {'yes' if po in have else 'MISSING'} {sorted(p for p in have if p)}")
    deleted = [row for row in board["rows"] if row["purchase_order"] == "PO-001163"]
    print(f"PO-001163 rows {len(deleted)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
