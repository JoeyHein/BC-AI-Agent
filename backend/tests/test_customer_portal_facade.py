"""The customer_portal facade keeps existing import paths and route prefixes."""
from fastapi import FastAPI

from app.api import customer_portal as portal
from app.api.customer.router import router as split_router


def test_facade_reexports_router_and_helpers():
    assert portal.router is split_router
    assert callable(portal.get_db)
    assert callable(portal._generate_bc_quote_with_items)
    assert callable(portal._diff_doors)
    # FastAPI 0.109 flattens included routes onto router.routes. The unpinned
    # FastAPI that Deploy to Production installs keeps _IncludedRouter wrappers
    # with no .path, so read the mounted OpenAPI paths instead.
    app = FastAPI()
    app.include_router(portal.router)
    paths = set(app.openapi().get("paths", {}))
    assert "/api/customer/portal/saved-quotes" in paths
    assert "/api/customer/portal/orders" in paths
    assert "/api/customer/portal/catalog" in paths
    assert "/api/customer/portal/ordering-profile" in paths
