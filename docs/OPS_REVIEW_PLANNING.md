# Ops review — late orders, supplier dates, customer drafts, packing slips

Four changes from the weekly ops review. None of them email a customer or a supplier on their own. A supplier date or Vendor Order No. is written to Business Central only after that one change is approved.

## 1. Morning planning email

The 04:00 planning email no longer counts material-short orders as "behind". The subject is the number of **late** sales orders among those **not fully shipped**.

A sales order is in that count when outstanding quantity is still greater than zero (quantity minus shipped or invoiced, ignoring freight and other non-stock lines) and the status is not invoiced, shipped, cancelled, or closed, and either:

- the customer's requested date or promised date is already past, or
- a linked supplier PO's expected receipt date, plus `PLANNING_INTERNAL_LEAD_DAYS` Alberta business days (default **3**), lands after the customer's requested date.

The email and the workbook tabs **Late Orders** and **Supplier Flags** list the sales order, customer, requested date, and the reason (including the supplier date and PO). Placeholder expected dates — the same date on three or more open POs, such as a shared Nov 3 — are not a supplier date.

The workbook's red/amber/green material watchlist is unchanged. It is not the late count.

## 2. Supplier confirmation tracking

Parsed, without a model call:

- Upwardor S-ORD acknowledgements (upwardor.com), including `PO-001107` and `PO 1107`
- Elton Manufacturing confirmations
- Upwardor / Michael open-order lists (xlsx, csv, or pasted lines)

The supplier's own order number is stored on `supplier_confirmations`. Every date decision is a row in `supplier_date_changes`.

A purchase order still to receive is flagged **3 Alberta business days** after it was sent when it has no confirmation or no real expected date. Flags show in the planning email and on **Planning Flags** (`/ops-dispatch`).

Open Distribution normally leaves a sent purchase order in Draft. Draft is not "unsent". A PO counts as sent when Business Central status is no longer Draft, **or** the portal has a send: the order tracker `sent_at`, an activity row `po_emailed`, or `POAgentLog.emailed_at`. The clock starts on that send date. An unsent Draft (nightly auto-PO, an Outlook review draft that has not been sent) is not flagged. PO-001103, PO-001104, PO-001085, PO-001108, and PO-001114 are included once one of those send records exists, even while Business Central still says Draft.

The mailbox poll stores the supplier's order number, the promised date, and the status on `supplier_confirmations`. The same fields are copied onto the order tracker, with a link to the source email. Business Central is not patched by the poll. Each new expected receipt date and each Vendor Order No. is a pending row Joey approves on Planning Flags. Approving one row writes that one field. Rejecting writes nothing.

Status mail covered:

- Upwardor order acknowledgements (`S-ORD`, including PDF filenames) and "orders queued for picking"
- Nice, Ultra-Lite, Cardinal, Guardian, and Elton confirmations and "ready for pickup" notices
- Shipped notices (`has shipped`, `shipment notice`, `in transit`)

A purchase order that is ready for pickup and still has no freight booked after 2 Alberta business days is flagged. Marking freight booked on the purchase order, or a later email that says freight is booked, clears it. Repeating the same email does not create a second row.

| Variable | Default | What it does |
|---|---|---|
| `SUPPLIER_CONFIRM_INTAKE_ENABLED` | `true` | Scheduled mailbox poll. Set `false` to stop it. `POST /api/admin/ops-dispatch/supplier-confirmations/run` works either way. If production already has this set to `false` in the environment, remove that line or set it to `true`. |
| `SUPPLIER_CONFIRM_BC_WRITE` | `false` | Kept so older environments still parse. It does not patch Business Central. Approval is the only write. |
| `SUPPLIER_CONFIRM_LOOKBACK_HOURS` | `72` | How far back each poll looks. |
| `PLANNING_INTERNAL_LEAD_DAYS` | `3` | Business days added to the supplier date when deciding lateness. |

`write_bc=true` on the run or ingest route does not patch Business Central. `POST /api/admin/ops-dispatch/bc-changes/{id}/approve` writes that one expected receipt date or Vendor Order No. The run, ingest, and approve routes are admin-only (`users.manage`). Reading Planning Flags is not.

The older Upwardor acknowledgement job (`VENDOR_ACK_BC_WRITEBACK`) can still write Vendor Order No. on its own when that flag is on. This reader's suggestions are separate and stay pending until approved.

## 3. Customer update when a date moves

When a newly stored supplier date pushes an open sales order past the customer's requested date, a short draft is queued on `ops_outbound_messages` (`kind=customer_update`, `status=pending`). Separately, every open sales order whose requested date is already past, and that does not already have a pending draft, gets one too. The order tracker approval button is still the only way that email goes out. This job never calls send.

The recipient is the sales order contact email, then any customer email on the sales order, then the customer card (the cached Business Central customer, profile contacts, or one customer lookup). The O'Regan draft (SO-001295, expected 2026-12-04, PO-000959 and PO-001049) is filled the same way. Approving a draft that still has no address is refused.

## 4. Packing slips

When a sales shipment is posted, the portal can build a PDF (sales order, customer PO, lines shipped, backorders, Open Distribution, Bay 2, 125 Lockwood St NE, Redcliff AB) and queue it. The PDF route is for printing into the box.

| Variable | Default | What Joey turns on |
|---|---|---|
| `PACKING_SLIP_ENABLED` | `false` | Scheduled check of posted shipments. `POST /api/admin/ops-dispatch/packing-slips/run` works either way and still queues drafts. |
| `PACKING_SLIP_AUTO_SEND` | `false` | Email the PDF to the customer contact without an approval click. Leave this off. |
| `PACKING_SLIP_LOOKBACK_DAYS` | `14` | How recent a shipment must be. |

`POST /api/admin/ops-dispatch/packing-slips/{id}/approve` sends that one slip. Reject does not email.

## 5. Daily follow-ups and missing purchase orders

**Planning Flags** (`/ops-dispatch`) and the morning planning email include two more sections.

Waiting on us:

- Customer and supplier email threads with no reply from Open Distribution for more than 1 Alberta business day. The morning email reads the mailbox when Outlook is connected. The page also uses reply tasks the order tracker already stored.
- Purchase orders whose supplier promised date has passed and nothing has been received. A date shared across the open book is not a promised date. A Draft counts once it was emailed.

No purchase order:

- An open sales order, at least 1 Alberta business day after its order date, with no linked purchase order and no on-hand coverage for the outstanding items.
- A link is the sales order number on the purchase order (external document, your reference, or a line), the same customer PO on both documents, a portal allocation, or a tracker line. Business Central does not return PO comment lines in this tenant, so a hand-keyed PO whose only reference is a comment is not an automatic link.
- When the open items line up with one purchase order that is not already tied to several other sales orders, the row names that PO as a possible link. Babe Builders SO-001336 / Janus PO-001031 is that shape. The suggestion is not written to Business Central.

## 6. Weekly late-order customer email

Monday at 07:30 America/Edmonton the portal drafts **one email per customer** for open sales orders whose requested delivery date is already past. America/Edmonton is Mountain Time: UTC-7 in winter and UTC-6 in summer. The job only reads Business Central (open sales orders, open purchase orders, and a customer lookup when the sales order has no email). It does not write to Business Central and it does not send mail.

The date in the draft comes from the order tracker when that is better than the purchase-order date: a supplier confirmation, then a tracker expected date, then a real purchase-order expected receipt. A date shared across the open book is not used. If any linked purchase order has no date, the email says the date is unknown.

Drafts are `ops_outbound_messages` with `kind=weekly_late_update`. Review them on **Order Tracker → Late updates** or on **Planning Flags**. Edit, approve, or skip each one. Approve is the only send, and it goes from joey@opendc.ca through the same Graph mail path as the other tracker emails. Skip leaves it unsent for that week. A customer who is still late the next Monday gets a new draft.

Orders with no contact email on the sales order are listed on that page so the address can be fixed in Business Central. A draft with no recipient at all cannot be approved until an address is typed in.

`POST /api/ops/weekly-late-updates/run` writes the drafts immediately. `GET /api/ops/weekly-late-updates` reads the queue. Reading is allowed for `production.view`, `purchase_orders.view`, or `sales_orders.view`. Drafting and sending need `production.edit`. A service key can read the queue and cannot run or approve it.

The older one-order customer drafts (`kind=customer_update`) still queue when a supplier date moves. Those are separate from this weekly email.

No new migration. The drafts use `ops_outbound_messages`.

## Migration

`g2h3i4j5k6l7` creates `supplier_confirmations`, `supplier_confirmation_sources`, `supplier_date_changes`, and `packing_slips`, and inserts the O'Regan draft when `ops_outbound_messages` already exists.

`h4i5j6k7l8m9` adds supplier status and the source-email link, the freight-booked time on the order tracker, and `supplier_bc_changes` for the approval queue.

No new migration for the follow-ups, the link check, the Draft-sent rule, or the customer-update recipient. Those use the tables above plus the order tracker.

## Who can read the tracker

The weekly review was denied on the order tracker, the approval queue, and the planning-flag switches. That was a gap, not a rule we meant to keep.

- A staff login with `production.view`, `purchase_orders.view`, or `sales_orders.view` can GET `/api/ops/tracker`, `/api/ops/messages`, `/api/ops/weekly-summary`, `/api/ops/weekly-late-updates`, and `/api/admin/ops-dispatch`.
- An automation service key with `orders:read` or `purchasing:read` can GET those same routes. It cannot POST `/api/ops/weekly-late-updates/run` or approve a draft.
- POST approve, reject, and the supplier-confirmation run stay off the service-key list. For a staff login they also require `users.manage`. A purchasing or production login can read Planning Flags and cannot approve a packing slip or a Business Central change.
- Approving a customer update still requires the existing send permission, and it still refuses a draft with no recipient. Supplier mail does not write to Business Central until that one change is approved.

```bash
cd backend && python -m alembic upgrade head
```

Production runs that upgrade from `scripts/deploy.sh` after `git push origin main`. No Business Central permission change is required. The expected-receipt write uses the existing purchase-order line API.
