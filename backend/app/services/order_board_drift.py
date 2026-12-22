"""Compare the portal board with an Excel-shaped snapshot.

This does not read or remove the Excel import. A snapshot is a list of
rows with sales_order, purchase_order, and colour. Two clean weeks of
this report are the evidence for retiring the spreadsheet later.
"""
from __future__ import annotations


def drift_report(board_rows: list, snapshot_rows: list) -> dict:
    board = {_key(row): row for row in board_rows or []}
    snapshot = {_key(row): row for row in snapshot_rows or []}
    mismatches = []
    for key, excel in sorted(snapshot.items()):
        live = board.get(key)
        so, po = key
        if live is None:
            mismatches.append(_row(so, po, "missing_on_board", excel.get("colour"), None))
            continue
        excel_colour = str(excel.get("colour") or "")
        live_colour = str(live.get("colour") or "")
        if excel_colour and live_colour and excel_colour != live_colour:
            mismatches.append(_row(so, po, "colour", excel_colour, live_colour))
    for key, live in sorted(board.items()):
        if key not in snapshot:
            so, po = key
            mismatches.append(_row(so, po, "missing_in_excel", None, live.get("colour")))
    return {
        "snapshot": True,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }


def empty_drift() -> dict:
    return {"snapshot": False, "mismatch_count": 0, "mismatches": []}


def _key(row: dict) -> tuple:
    return (str(row.get("sales_order") or ""), str(row.get("purchase_order") or ""))


def _row(so: str, po: str, kind: str, excel, board) -> dict:
    return {
        "sales_order": so,
        "purchase_order": po,
        "kind": kind,
        "excel_colour": excel,
        "board_colour": board,
    }
