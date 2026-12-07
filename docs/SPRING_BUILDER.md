# Spring Builder

Staff page: **Spring Builder**, next to the door configurator.

`POST /api/spring-builder/quote`

A staff login with `configurator.use` or `quotes.edit` can call it. A service
key can call it only when the key includes `quotes:spring_builder`. That scope
is not part of the automation preset, so the hourly job does not gain it.

The call does not write to Business Central unless `commit` is true.

## Spring spec (default)

Customers bring a measured spring. No door weight is required.

```json
{
  "customer": "BC-CUSTOMER-GUID",
  "shaft": "1-1/4",
  "finish": "oil_tempered",
  "springs": [
    {"wire": 0.362, "id": 6, "length": 44, "hand": "RH", "qty": 1},
    {"wire": 0.362, "id": 6, "length": 44, "hand": "LH", "qty": 1},
    {"wire": 0.362, "id": 6, "length": 50, "hand": "RH", "qty": 1}
  ],
  "commit": true
}
```

`shaft` is `1` or `1-1/4` (also `1.25`). It is the shaft bore for every spring
in the call. `finish` is `oil_tempered` (SP11, the default) or `galvanized`
(SP10). `qty` defaults to 1.

`customer` is the same BC customer id the door configurator sends. A BC
customer number stored on the synced customer is accepted too. Prices come
from BC SalesPriceLists for that customer: customer, then their price group
(for example GOLD-02), then all-customers. The portal does not write its own
unit price onto the line.

`commit: false` (or omitted) previews parts, prices, and stock. `commit: true`
creates a sales quote. `quote_number` (`SQ-003132` or `3132`) appends lines to
that quote and does not clear it.

Each spring is a comment, then one item line each for the wire (inches), the
winding cone, the stationary cone, and — for a 6" spring — the PVC filler
tube (inches). The response includes `extended_price` on each component,
`subtotal` on each spring (the sum of those lines), and `grand_total`.

On the BC quote the spring comment gets the same Output check a door header
gets. That prints one package price for the spring and hides the component
prices. The part-numbered item lines stay on the quote under that header.
The staff preview still shows every unit price, extended price, the spring
subtotal, and the grand total.

Nothing about cost, vendors, or margin is written on the quote.

## Size from a door

```json
{
  "customer": "BC-CUSTOMER-GUID",
  "mode": "door",
  "door": {
    "weight": 280,
    "width": 120,
    "height": 96,
    "lift": "standard",
    "cycles": 10000,
    "drum": null
  }
}
```

`width` and `height` are inches. `weight` is pounds. `lift` is `standard`,
`high_lift`, `vertical`, or `low_headroom`. `cycles` defaults to 10,000.
Omitted `shaft` follows the door quote: over 2,000 lb uses 1-1/4", otherwise
1". The existing Canimex calculator picks the spring. The same part mapping
turns that spring into lines.

1-3/4" inside diameter is rejected. Open Distribution does not carry it.

## How the item numbers were derived

Source: `backend/data/bc_analysis/bc_items.json` (the BC item export), checked
against `spring_patterns.json`. A part is used only when the card exists, is
not blocked, and the description names the wire, inside diameter, hand, and
bore. Nothing is stepped up to a nearby size.

### Wire, sold by the inch

`SP11-{wire}{coil}-{wind}` for oil tempered, `SP10-` for galvanized.

- Wire is the three-digit thousandths: `.362` → `362`, `.250` → `250`, `.273` → `273`.
- Inside diameter is two digits: 2" → `20`, 2-5/8" → `25`, 3-3/4" → `36`, 6" → `60`.
- Wind: LH → `01`, RH → `02`.

So `.362 x 6 RH` is `SP11-36260-02` and LH is `SP11-36260-01`. The card
descriptions match (`SPRINGS, OIL TEMPERED, .362 X 6" RH`). Quantity is
length in inches times the spring quantity. The base unit on the card is IN.

`.250 x 2` is `SP11-25020-01` / `-02`. `.273 x 2` is `SP11-27320-01` / `-02`.
`.250 x 2-5/8` is `SP11-25025-01`. Galvanized `.362 x 6` is `SP10-36260-01` / `-02`.

If that exact item is missing or blocked, the spring is not quoted. Example:
`.250 x 3-3/4` would be `SP11-25036-01`, and that number is not in the item
master. It is not replaced with another wire.

### Cones, one winding plug and one stationary cone

These are the individual `SPRING ASSY WINDERS` and `SPRING ASSY PLUGS/STATIONARY`
cards, not the combined `WINDERS & STATIONARY PLUGS SET` items (`SP12-002xx`)
the door builder puts on a door quote. Quantity is one of each per spring.

| ID | Bore | Hand | Winding plug | Stationary cone |
| --- | --- | --- | --- | --- |
| 2" | 1" | either | SP12-00182-00 | SP12-00173-00 |
| 2-5/8" | 1" | either | SP12-00181-00 | SP12-00172-00 |
| 3-3/4" | 1" | either | SP12-00183-00 | SP12-00174-00 |
| 3-3/4" | 1-1/4" | either | none | SP12-00174-00 |
| 6" | 1" | LH | SP12-00185-00 | SP12-00176-00 |
| 6" | 1" | RH | SP12-00186-00 | SP12-00177-00 |
| 6" | 1-1/4" | LH | SP12-00187-00 | SP12-00176-00 |
| 6" | 1-1/4" | RH | SP12-00188-00 | SP12-00177-00 |

The 2", 2-5/8", and 3-3/4" cone cards are not marked LH or RH.

6" on a 1-1/4" shaft does **not** sell `SP12-00178-00` / `SP12-00179-00`, even
though those descriptions are the 6" (600) 1-1/4" LHW and RHW stationaries.
Both cards are blocked. The unblocked stationaries `SP12-00176-00` and
`SP12-00177-00` say `1" & 1-1/4" BORE` plus the hand, so they are the lines
for either bore. The preview says the dedicated cards were blocked.

There is no 1-1/4" winding or stationary card for 2" or 2-5/8". There is no
1-1/4" winding card for 3-3/4". Those requests are flagged and the 1" cone is
not substituted. `SP12-00174-00` does say `1" & 1-1/4"`, so the 3-3/4"
stationary is used for both bores and the missing winder still blocks the quote.

Universal cards `SP12-00198-00` and `SP12-00199-00` are not used. A handed
6" card exists. The short 3-3/4" stationary `SP12-00174-03` is not the
standard cone.

### PVC filler

Only `PK14-00003-00`, `PVC TUBE FOR 6" SPRING, 4-1/4" X 12'`. Base unit is
IN, so the quantity is the spring length in inches (times quantity). The
line description states the cut length, for example `PVC TUBE FOR 6" SPRING, 44" LONG`.
No filler item exists for 2", 2-5/8", or 3-3/4". None is added. A duplex
outer 6" spring also gets no tube, because the inner spring fills it. That
is the same rule the door quote uses.

## Uncertain

- `SP12-00178-00` and `SP12-00179-00` match Joey's example of a 6" 1-1/4"
  stationary, and they are blocked. The quote uses the unblocked dual-bore
  cards instead and says so.
- `SP12-00187-00` and `SP12-00188-00` (6" 1-1/4" winders) are unblocked, but
  the item card unit price is $0. The customer price still comes from
  SalesPriceLists. The price book has $19.69 for both.
- `SP12-00174-00` is the only 3-3/4" stationary, and its description covers
  both bores. There is still no 1-1/4" winder for that ID, so a 1-1/4" shaft
  on a 3-3/4" spring cannot be committed.
- `spring_patterns.json` still describes `SP12-00176-00` as 1" only. The item
  export's display name says `1" & 1-1/4"`. The export is what this mapping
  trusts.
- `.250 x 3-3/4` (`SP11-25036-01`) and `.250 x 6` (`SP11-25060-01`) are not
  in the item master.
