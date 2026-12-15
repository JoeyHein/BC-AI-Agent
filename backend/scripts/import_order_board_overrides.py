"""Import Joey's Excel order-board overrides. Does not touch Business Central.

    python scripts/import_order_board_overrides.py
    python scripts/import_order_board_overrides.py --apply --base https://portal.opendc.ca

Without --apply the script only prints how many stock marks, links, ignored
purchase orders, and notes are in the file. --apply POSTs that file to
/api/order-board/import. It asks for the staff email and password and does
not print the token.
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "data" / "order_board_excel_overrides.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="Import Excel order-board overrides")
    parser.add_argument("--file", type=Path, default=DEFAULT)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--base", default="https://portal.opendc.ca")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    payload = json.loads(args.file.read_text(encoding="utf-8"))
    print(f"file {args.file.name}")
    print(f"stock {len(payload.get('stock') or {})}")
    print(f"links {sum(len(v) for v in (payload.get('links') or {}).values())}")
    print(f"ignore_pos {sum(len(v) for v in (payload.get('ignore_pos') or {}).values())}")
    print(f"ignored_pos_global {len(payload.get('ignored_pos_global') or [])}")
    print(f"po_status {len(payload.get('po_status') or {})}")
    print(f"so_status {len(payload.get('so_status') or {})}")
    if not args.apply:
        print("dry-run only. Pass --apply to POST /api/order-board/import.")
        return 0
    email = input("staff email: ").strip()
    password = getpass.getpass("staff password: ")
    base = args.base.rstrip("/")
    login = requests.post(
        f"{base}/api/auth/login",
        json={"email": email, "password": password},
        timeout=30,
    )
    login.raise_for_status()
    token = login.json().get("access_token")
    if not token:
        print("login did not return a token", file=sys.stderr)
        return 1
    response = requests.post(
        f"{base}/api/order-board/import",
        json={**payload, "overwrite": args.overwrite},
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    )
    print(response.status_code)
    body = response.json()
    print({key: body.get(key) for key in ("added", "kept", "manual_links", "po_notes")})
    return 0 if response.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
