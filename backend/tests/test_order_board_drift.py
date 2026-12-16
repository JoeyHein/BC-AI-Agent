"""Excel snapshot compared with the portal board. The import stays."""
from app.services.order_board_drift import drift_report


def test_colour_and_missing_rows_are_listed():
    board = [
        {"sales_order": "SO-1", "purchase_order": "PO-1", "colour": "blue"},
        {"sales_order": "SO-2", "purchase_order": "PO-2", "colour": "green"},
    ]
    excel = [
        {"sales_order": "SO-1", "purchase_order": "PO-1", "colour": "red"},
        {"sales_order": "SO-3", "purchase_order": "PO-3", "colour": "blue"},
    ]
    report = drift_report(board, excel)
    kinds = {(row["sales_order"], row["kind"]) for row in report["mismatches"]}
    assert report["snapshot"] is True
    assert ("SO-1", "colour") in kinds
    assert ("SO-3", "missing_on_board") in kinds
    assert ("SO-2", "missing_in_excel") in kinds
    assert report["mismatch_count"] == 3


def test_a_matching_snapshot_is_clean():
    rows = [{"sales_order": "SO-1", "purchase_order": "PO-1", "colour": "blue"}]
    report = drift_report(rows, rows)
    assert report["mismatch_count"] == 0
