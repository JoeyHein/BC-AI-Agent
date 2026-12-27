"""Aggregate customer-portal routers."""
from fastapi import APIRouter

from app.api.customer.account import router as account_router
from app.api.customer.orders import router as orders_router
from app.api.customer.parts import router as parts_router
from app.api.customer.quotes import router as quotes_router

router = APIRouter()
router.include_router(account_router)
router.include_router(quotes_router)
router.include_router(orders_router)
router.include_router(parts_router)
