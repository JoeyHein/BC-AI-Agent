"""Spring Builder mapping. Uses the local BC item export. Does not call BC."""

from app.services.spring_quote_service import (
    SpringQuoteError,
    attach_prices,
    attach_stock,
    bc_document_lines,
    build_spring_quote,
    covers_bore,
    run_spring_quote,
)


D_SILVER = {
    "customer": "11111111-1111-1111-1111-111111111111",
    "shaft": "1-1/4",
    "springs": [
        {"wire": 0.362, "id": 6, "length": 44, "hand": "RH", "qty": 1},
        {"wire": 0.362, "id": 6, "length": 44, "hand": "LH"},
        {"wire": ".362", "id": "6", "length": 50, "hand": "RHW", "qty": 1},
    ],
}

# Combined winder/stationary sets the door builder sells as one line.
# This quote must not use them.
SET_PARTS = {
    "SP12-00231-00", "SP12-00232-00", "SP12-00233-00", "SP12-00234-00",
    "SP12-00236-00", "SP12-00237-00", "SP12-00238-00", "SP12-00239-00",
    "SP12-00240-00", "SP12-00242-00",
    "SP12-00198-00", "SP12-00199-00",
}


def _by_role(spring):
    return {line["role"]: line for line in spring["lines"]}


def _part_numbers(plan):
    found = []
    for spring in plan["springs"]:
        for line in spring["lines"]:
            if line.get("part_number"):
                found.append(line["part_number"])
    return found


class _Resolved:
    def __init__(self, cents, source):
        self.unit_price_cents = cents
        self.price_source = source


class _FakeBC:
    def __init__(self):
        self.created = None
        self.added = []
        self.outputs = []
        self.deleted = []
        self.lookups = []

    def create_sales_quote(self, data):
        self.created = data
        return {"id": "quote-guid", "number": "SQ-009999"}

    def add_quote_line(self, quote_id, line):
        self.added.append((quote_id, dict(line)))
        return {
            "id": f"line-{len(self.added)}",
            "sequence": len(self.added) * 10000,
            "unitPrice": 3.5,
        }

    def set_quote_line_output(self, number, sequence, output=True):
        self.outputs.append((number, sequence, output))

    def delete_quote_line(self, *args, **kwargs):
        self.deleted.append((args, kwargs))

    def get_sales_quote_by_number(self, number):
        self.lookups.append(number)
        if number == "SQ-003132":
            return {"id": "existing-guid", "number": number}
        return None

    def get_sales_quote(self, quote_id):
        self.lookups.append(quote_id)
        return None


def test_bore_parser_matches_card_text():
    dual = 'SPRING ASSY PLUGS/STATIONARY, 6"  (P602S) 1" & 1-1/4" BORE LHW, CANIMEX'
    only_125 = 'SPRING ASSY PLUGS/STATIONARY, 6" (600) 1 1/4" BORE LHW, 1-1/4" BORE'
    only_1 = 'SPRING ASSY WINDERS, 6"  (P602W) 1" BORE LHW, CANIMEX'
    assert covers_bore(dual, 1.0) and covers_bore(dual, 1.25)
    assert covers_bore(only_125, 1.25) and not covers_bore(only_125, 1.0)
    assert covers_bore(only_1, 1.0) and not covers_bore(only_1, 1.25)


def test_d_silver_one_and_a_quarter_shaft():
    plan = build_spring_quote(D_SILVER)
    assert plan["committable"] is True
    assert plan["mode"] == "spring_spec"
    assert plan["shaft_inches"] == 1.25
    assert [spring["label"] for spring in plan["springs"]] == [
        "Spring 1: .362 x 6 x 44 RH",
        "Spring 2: .362 x 6 x 44 LH",
        "Spring 3: .362 x 6 x 50 RH",
    ]

    rh_44, lh_44, rh_50 = (_by_role(spring) for spring in plan["springs"])

    assert rh_44["wire"]["part_number"] == "SP11-36260-02"
    assert rh_44["wire"]["quantity"] == 44
    assert rh_44["wire"]["description"].startswith("SPRINGS, OIL TEMPERED")
    assert rh_44["winder"]["part_number"] == "SP12-00188-00"
    assert rh_44["winder"]["quantity"] == 1
    assert rh_44["stationary"]["part_number"] == "SP12-00177-00"
    assert rh_44["pvc"]["part_number"] == "PK14-00003-00"
    assert rh_44["pvc"]["quantity"] == 44
    assert '44"' in rh_44["pvc"]["description"]

    assert lh_44["wire"]["part_number"] == "SP11-36260-01"
    assert lh_44["wire"]["quantity"] == 44
    assert lh_44["winder"]["part_number"] == "SP12-00187-00"
    assert lh_44["stationary"]["part_number"] == "SP12-00176-00"
    assert lh_44["pvc"]["quantity"] == 44

    assert rh_50["wire"]["part_number"] == "SP11-36260-02"
    assert rh_50["wire"]["quantity"] == 50
    assert rh_50["winder"]["part_number"] == "SP12-00188-00"
    assert rh_50["stationary"]["part_number"] == "SP12-00177-00"
    assert rh_50["pvc"]["quantity"] == 50

    # Dedicated 1-1/4" stationaries are blocked. They are named in the
    # warning and are not the lines we sell.
    warning_text = " ".join(item["message"] for item in plan["warnings"])
    assert "SP12-00178-00" in warning_text
    assert "SP12-00179-00" in warning_text
    sold = set(_part_numbers(plan))
    assert "SP12-00178-00" not in sold
    assert "SP12-00179-00" not in sold
    assert sold.isdisjoint(SET_PARTS)


def test_six_inch_one_inch_shaft_uses_one_inch_winders():
    plan = build_spring_quote({
        "shaft": "1",
        "springs": [{"wire": 0.362, "id": 6, "length": 44, "hand": "RH"}],
    })
    lines = _by_role(plan["springs"][0])
    assert plan["committable"] is True
    assert lines["wire"]["part_number"] == "SP11-36260-02"
    assert lines["wire"]["quantity"] == 44
    assert lines["winder"]["part_number"] == "SP12-00186-00"
    assert lines["stationary"]["part_number"] == "SP12-00177-00"
    assert lines["pvc"]["quantity"] == 44
    assert "SP12-00188-00" not in _part_numbers(plan)
    assert "SP12-00178-00" not in _part_numbers(plan)


def test_quarter_inch_and_273_on_two_inch_one_inch_shaft():
    plan = build_spring_quote({
        "shaft": '1"',
        "springs": [
            {"wire": 0.250, "id": 2, "length": 30, "hand": "LH", "qty": 1},
            {"wire": 0.273, "id": "2", "length": 28, "hand": "RH", "qty": 2},
        ],
    })
    assert plan["committable"] is True
    first, second = plan["springs"]
    a, b = _by_role(first), _by_role(second)

    assert a["wire"]["part_number"] == "SP11-25020-01"
    assert a["wire"]["quantity"] == 30
    assert a["winder"]["part_number"] == "SP12-00182-00"
    assert a["winder"]["quantity"] == 1
    assert a["winder"]["handed"] is False
    assert a["stationary"]["part_number"] == "SP12-00173-00"
    assert "pvc" not in a
    assert any("No PVC" in note for note in first["notes"])

    assert second["label"] == "Spring 2: .273 x 2 x 28 RH x 2"
    assert b["wire"]["part_number"] == "SP11-27320-02"
    assert b["wire"]["quantity"] == 56
    assert b["winder"]["part_number"] == "SP12-00182-00"
    assert b["winder"]["quantity"] == 2
    assert b["stationary"]["part_number"] == "SP12-00173-00"
    assert "pvc" not in b
    assert set(_part_numbers(plan)).isdisjoint(SET_PARTS)


def test_two_and_five_eighths_cones():
    plan = build_spring_quote({
        "shaft": 1,
        "springs": [{"wire": 0.250, "id": "2-5/8", "length": 32, "hand": "LH"}],
    })
    lines = _by_role(plan["springs"][0])
    assert plan["committable"] is True
    assert lines["wire"]["part_number"] == "SP11-25025-01"
    assert lines["wire"]["quantity"] == 32
    assert lines["winder"]["part_number"] == "SP12-00181-00"
    assert lines["stationary"]["part_number"] == "SP12-00172-00"
    assert "pvc" not in lines


def test_one_and_a_quarter_on_two_inch_is_not_guessed():
    plan = build_spring_quote({
        "shaft": "1.25",
        "springs": [{"wire": 0.250, "id": 2, "length": 30, "hand": "RH"}],
    })
    assert plan["committable"] is False
    lines = _by_role(plan["springs"][0])
    assert lines["wire"]["part_number"] == "SP11-25020-02"
    assert "winder" not in lines
    assert "stationary" not in lines
    codes = {error["code"] for error in plan["springs"][0]["errors"]}
    assert "cone_not_stocked" in codes
    sold = set(_part_numbers(plan))
    assert "SP12-00182-00" not in sold
    assert "SP12-00173-00" not in sold
    assert sold.isdisjoint(SET_PARTS)
    try:
        bc_document_lines(plan)
    except SpringQuoteError:
        pass
    else:
        raise AssertionError("unmapped cones must not become BC lines")


def test_three_and_three_quarter_one_and_a_quarter_winder_is_not_stocked():
    """The stationary card says 1\" and 1-1/4\". There is no 1-1/4\" winder."""
    plan = build_spring_quote({
        "shaft": "1-1/4",
        "springs": [{"wire": 0.273, "id": 3.75, "length": 40, "hand": "LH"}],
    })
    lines = _by_role(plan["springs"][0])
    assert lines["wire"]["part_number"] == "SP11-27336-01"
    assert lines["stationary"]["part_number"] == "SP12-00174-00"
    assert "winder" not in lines
    assert plan["committable"] is False
    assert "SP12-00183-00" not in _part_numbers(plan)


def test_missing_wire_is_not_stepped_up():
    plan = build_spring_quote({
        "shaft": "1",
        "springs": [{"wire": 0.250, "id": 3.75, "length": 20, "hand": "LH"}],
    })
    assert plan["committable"] is False
    assert plan["springs"][0]["errors"][0]["code"] == "wire_not_in_catalog"
    assert "SP11-25036-01" in plan["springs"][0]["errors"][0]["message"]
    assert "wire" not in _by_role(plan["springs"][0])
    assert not any(part.startswith("SP11-") or part.startswith("SP10-") for part in _part_numbers(plan))
    # The ID and bore are still known, so the cones are listed. They are not a substitute wire.
    assert _by_role(plan["springs"][0])["winder"]["part_number"] == "SP12-00183-00"

    unknown = build_spring_quote({
        "shaft": "1",
        "springs": [{"wire": 0.200, "id": 2, "length": 20, "hand": "LH"}],
    })
    assert unknown["committable"] is False
    assert unknown["springs"][0]["errors"][0]["code"] == "wire_not_in_catalog"
    assert not any(part.startswith("SP11-") or part.startswith("SP10-") for part in _part_numbers(unknown))


def test_one_and_three_quarter_is_refused():
    try:
        build_spring_quote({
            "shaft": "1",
            "springs": [{"wire": 0.250, "id": 1.75, "length": 20, "hand": "LH"}],
        })
    except SpringQuoteError as exc:
        assert '1-3/4' in exc.message
    else:
        raise AssertionError("1-3/4 inch ID must not be quoted")


def test_galvanized_uses_sp10_when_the_card_exists():
    plan = build_spring_quote({
        "shaft": "1",
        "finish": "galvanized",
        "springs": [{"wire": 0.362, "id": 6, "length": 44, "hand": "RH"}],
    })
    lines = _by_role(plan["springs"][0])
    assert plan["committable"] is True
    assert lines["wire"]["part_number"] == "SP10-36260-02"
    assert "GALVANIZED" in lines["wire"]["description"].upper()


def test_prices_and_stock_shortfall_stay_off_the_document():
    plan = build_spring_quote(D_SILVER)
    plan["customer"] = {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "D Silver",
        "price_group": "GOLD-02",
    }

    def _price(customer_id, part_number, qty):
        assert customer_id.startswith("11111111")
        return _Resolved(842, "group")

    attach_prices(plan, _price)
    attach_stock(plan, lambda numbers: {"SP11-36260-02": {"inventory": 40}})

    wire = _by_role(plan["springs"][0])["wire"]
    assert wire["unit_price"] == 8.42
    assert wire["price_source"] == "group"
    assert wire["short"] is True
    assert wire["on_hand"] == 40
    summary = run_spring_quote(
        {"shaft": "1", "springs": [{"wire": 0.250, "id": 2, "length": 30, "hand": "LH"}]},
        db=None,
        bc=None,
        stock_fn=lambda numbers: {"SP11-25020-01": {"inventory": 10}},
    )
    assert any(item.get("code") == "stock_short" for item in summary["warnings"])

    documents = bc_document_lines(plan)
    blob = " ".join(line["description"] for line in documents).lower()
    for word in ("cost", "margin", "vendor", "gold-02", "markup"):
        assert word not in blob
    assert documents[0]["lineType"] == "Comment"
    assert documents[0]["description"] == "Spring 1: .362 x 6 x 44 RH"
    assert documents[0]["output"] is True
    assert all(line["output"] is False for line in documents if line["lineType"] == "Item")
    assert plan["springs"][0]["subtotal"] == round(sum(
        line["extended_price"] for line in plan["springs"][0]["lines"] if line["role"] != "header"
    ), 2)
    item_lines = [line for line in documents if line["lineType"] == "Item"]
    assert {line["lineObjectNumber"] for line in item_lines[:4]} >= {
        "SP11-36260-02", "SP12-00188-00", "SP12-00177-00", "PK14-00003-00",
    }


def test_commit_creates_itemized_lines_on_a_fake_client(monkeypatch):
    import app.integrations.bc.client as client_mod

    def _boom(*args, **kwargs):
        raise AssertionError("production BC client was called")

    monkeypatch.setattr(client_mod.bc_client, "create_sales_quote", _boom)
    monkeypatch.setattr(client_mod.bc_client, "add_quote_line", _boom)
    monkeypatch.setattr(client_mod.bc_client, "get_items_by_numbers", _boom)

    fake = _FakeBC()
    plan = run_spring_quote(
        {**D_SILVER, "commit": True, "shaft": "1"},
        db=None,
        bc=fake,
    )
    # 1" shaft so this commit is the one-inch case, still three springs.
    assert plan["quote"]["created"] is True
    assert plan["quote"]["bc_quote_number"] == "SQ-009999"
    assert fake.created["customerId"] == D_SILVER["customer"]
    assert fake.deleted == []
    assert "output" not in fake.added[0][1]
    assert fake.added[0][1]["lineType"] == "Comment"
    comment_seqs = [
        index * 10000
        for index, (_, line) in enumerate(fake.added, start=1)
        if line["lineType"] == "Comment"
    ]
    item_seqs = [
        index * 10000
        for index, (_, line) in enumerate(fake.added, start=1)
        if line["lineType"] == "Item"
    ]
    assert [seq for _, seq, output in fake.outputs] == comment_seqs
    assert all(output is True for _, _, output in fake.outputs)
    assert set(comment_seqs).isdisjoint(item_seqs)
    numbers = [line["lineObjectNumber"] for _, line in fake.added if line["lineType"] == "Item"]
    assert "SP11-36260-02" in numbers
    assert "SP12-00186-00" in numbers
    assert "PK14-00003-00" in numbers
    assert set(numbers).isdisjoint(SET_PARTS)


def test_add_to_existing_quote_does_not_create_or_clear(monkeypatch):
    import app.integrations.bc.client as client_mod

    monkeypatch.setattr(
        client_mod.bc_client, "create_sales_quote",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("created a quote")),
    )
    fake = _FakeBC()
    plan = run_spring_quote(
        {
            "shaft": "1",
            "quote_number": "3132",
            "create_quote": True,
            "springs": [{"wire": 0.250, "id": 2, "length": 24, "hand": "LH"}],
        },
        db=None,
        bc=fake,
    )
    assert fake.created is None
    assert fake.lookups == ["SQ-003132"]
    assert plan["quote"]["created"] is False
    assert plan["quote"]["bc_quote_number"] == "SQ-003132"
    assert fake.deleted == []
    assert fake.added[1][1]["lineObjectNumber"] == "SP11-25020-01"
    assert fake.added[1][1]["quantity"] == 24


def test_door_mode_defaults_cycles_and_refuses_one_and_three_quarter():
    plan = build_spring_quote({
        "door": {"weight": 180, "width": 96, "height": 84, "lift": "standard"},
    })
    assert plan["mode"] == "door"
    assert plan["sizing"]["cycles"] == 10000
    assert plan["shaft_inches"] == 1.0
    assert plan["shaft_source"] == "door_weight"
    assert plan["springs"]
    for spring in plan["springs"]:
        assert abs(spring["id"] - 1.75) > 0.02
        if spring["errors"]:
            continue
        wire = _by_role(spring)["wire"]
        assert wire["part_number"].startswith("SP11-")
        assert wire["quantity"] == spring["length"] * spring["qty"]
        assert set(_part_numbers({"springs": [spring]})).isdisjoint(SET_PARTS)


def test_d_silver_subtotals_equal_the_sum_of_the_lines():
    plan = build_spring_quote(D_SILVER)
    rates = {
        "SP11-36260-02": 8.42,
        "SP11-36260-01": 8.10,
        "SP12-00188-00": 19.69,
        "SP12-00187-00": 19.69,
        "SP12-00177-00": 17.23,
        "SP12-00176-00": 17.23,
        "PK14-00003-00": 0.40,
    }
    plan["customer"] = {"id": "11111111-1111-1111-1111-111111111111"}

    def _price(_customer_id, part_number, _qty):
        return _Resolved(int(round(rates[part_number] * 100)), "group")

    attach_prices(plan, _price)
    grand = 0.0
    for spring in plan["springs"]:
        expected = 0.0
        for line in spring["lines"]:
            if line["role"] == "header":
                assert line["extended_price"] is None
                continue
            assert line["extended_price"] == round(line["unit_price"] * line["quantity"], 2)
            expected = round(expected + line["extended_price"], 2)
        assert spring["subtotal"] == expected
        grand = round(grand + expected, 2)
    assert plan["grand_total"] == grand
    # 44" springs: wire 44 + cones 2 + PVC 44. 50" spring uses 50 and 50.
    assert plan["springs"][0]["subtotal"] == round(8.42 * 44 + 19.69 + 17.23 + 0.40 * 44, 2)
    assert plan["springs"][1]["subtotal"] == round(8.10 * 44 + 19.69 + 17.23 + 0.40 * 44, 2)
    assert plan["springs"][2]["subtotal"] == round(8.42 * 50 + 19.69 + 17.23 + 0.40 * 50, 2)


def test_service_key_scope_is_not_on_the_automation_preset():
    from app.services.staff_permissions import permission_for
    from app.services.staff_service_keys_service import (
        AUTOMATION_SCOPES,
        SPRING_QUOTE,
        route_allowed,
    )

    assert SPRING_QUOTE not in AUTOMATION_SCOPES
    assert permission_for("POST", "/api/spring-builder/quote") == (
        "any", "quotes.edit", "configurator.use",
    )
    allowed, _ = route_allowed(
        "POST", "/api/spring-builder/quote", b"{}", {SPRING_QUOTE},
    )
    assert allowed is True
    denied, _ = route_allowed(
        "POST", "/api/spring-builder/quote", b"{}", set(AUTOMATION_SCOPES),
    )
    assert denied is False
