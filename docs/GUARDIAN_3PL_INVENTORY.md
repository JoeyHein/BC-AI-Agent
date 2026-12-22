# Guardian 3PL inventory

Open Distribution stores Guardian operators, rails, and accessories in Redcliff as 3PL stock. Guardian tracks that site as **GUAB – Alberta**. This ledger is the portal copy of that stock.

## Ownership

| Label | What it is | Where it lives |
| --- | --- | --- |
| **Guardian Owned (3PL)** | Consignment stock Guardian still owns in our facility | `guardian_ledger_entries` on-hand |
| **OD Owned (BC)** | Stock Open Distribution already purchased into Business Central | Live BC item inventory, display only |

These quantities are never added together. Business Central is not written by this module.

`od_purchase_from_3pl` is the ownership transfer. It deducts Guardian-owned 3PL on-hand and records SKU, quantity, OD PO, date, optional serials, and notes. The **Transfers to OD** tab is the audit list.

## Catalog

Staff can add, edit, and archive SKUs, including items that are not in Business Central yet.

**Sync Guardian Items from BC** pulls Guardian items from Business Central (name/number search plus the item-vendor map) and creates missing catalog rows. A later sync does not overwrite a SKU that staff have edited.

## Auth

- Staff JWT with inventory or receiving access
- Staff service key with `guardian_inventory:read` or `guardian_inventory:edit`
- TV: `/guardian-inventory/tv?kiosk=gid_...`

Inbox automations should send an `idempotency_key` on every movement so a repeated email cannot double-post.

## Reports

`GET /api/guardian-inventory/reports?start=YYYY-MM-DD&end=YYYY-MM-DD` returns opening balance, receipts, 3PL shipments, transfers to OD, adjustments, and Guardian-owned closing balance. `format=csv` downloads the same range.
