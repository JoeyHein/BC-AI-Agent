"""
Customer Portal API Endpoints
Saved quotes, BC quotes, orders, and history for customer users

This module is the aggregator/re-export facade. Route implementations live in
``app.api.customer`` and quote-building helpers live in
``app.services.customer_quote_builder``. Existing import paths, FastAPI route
paths, and tests continue to work through the names re-exported here.
"""
from app.integrations.bc.client import bc_client
from app.api.customer.deps import get_db, logger
from app.api.customer.router import router
from app.api.customer import schemas as _schemas
from app.services import customer_quote_builder as _quote_builder
from app.api.customer import account as _account
from app.api.customer import quotes as _quotes
from app.api.customer import orders as _orders
from app.api.customer import parts as _parts

def _reexport(module):
    for name, value in vars(module).items():
        if name.startswith("__"):
            continue
        globals()[name] = value

_reexport(_schemas)
_reexport(_quote_builder)
_reexport(_account)
_reexport(_quotes)
_reexport(_orders)
_reexport(_parts)

# Keep the combined router (submodule routers share the same prefix).
from app.api.customer.router import router  # noqa: E402,F811
from app.api.customer.deps import get_db, logger  # noqa: E402,F811
from app.integrations.bc.client import bc_client  # noqa: E402,F811
