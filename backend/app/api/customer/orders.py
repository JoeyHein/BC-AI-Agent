"""Customer portal orders, tracking, and history routes."""
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy.orm import Session
from typing import Optional, List, Any, Dict

from app.db.models import User, SavedQuoteConfig, SalesOrder, OrderStatus, Shipment, Invoice, BCCustomer, Part, SpecialOrderRequest, AppSettings
from app.api.customer_auth import get_current_customer
from app.api.customer.deps import get_db, bc_client, logger, raise_bc_http, BC_BUSY_DETAIL
from app.api.customer import schemas as _schemas
from app.services import customer_quote_builder as _quote_builder


def _pull(module):
    for name in dir(module):
        if not name.startswith("__"):
            globals()[name] = getattr(module, name)


_pull(_schemas)
_pull(_quote_builder)

from app.services.customer_quote_presentation import (
    annotate_customer_groups,
    build_customer_quote_pdf,
    collapse_customer_line_pricing,
    present_customer_pricing,
)
from app.services.install_pricing_service import install_pricing_service
from app.integrations.ai.client import ai_client

router = APIRouter(prefix="/api/customer/portal", tags=["customer-portal"])

# ============================================================================
# ORDERS ENDPOINTS
# ============================================================================

def _map_bc_order_status(bc_status: str) -> str:
    """Map BC order status to portal status"""
    mapping = {
        "Draft": "draft",
        "Open": "open",
        "Released": "released",
        "Pending Approval": "pending_approval",
        "Pending Prepayment": "pending_prepayment",
    }
    return mapping.get(bc_status, bc_status.lower() if bc_status else "unknown")


def _customer_number_for_user(db: Session, current_user: User) -> Optional[str]:
    if not current_user.bc_customer_id:
        return None
    customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == current_user.bc_customer_id).first()
    if customer is None:
        return None
    number = str(customer.customer_number or (customer.customer_metadata or {}).get("number") or "").strip()
    return number or None


def _status_map_for_user(db: Session, current_user: User) -> dict:
    from app.services.customer_order_status import load_status_for_customer

    return load_status_for_customer(
        db,
        _customer_number_for_user(db, current_user),
        current_user.bc_customer_id,
    )


@router.get("/orders", response_model=List[OrderResponse])
def list_orders(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """List all orders for current customer — fetched live from BC"""
    if not current_user.bc_customer_id:
        return []

    from app.services.customer_order_status import public_status_fields
    from app.services.late_orders import normalize_so
    from app.services.customer_order_lookup import list_local_orders

    statuses = _status_map_for_user(db, current_user)
    try:
        bc_orders = bc_client.get_customer_orders(current_user.bc_customer_id)
    except Exception as e:
        logger.error(f"Error fetching orders from BC: {e}")
        local_rows = list_local_orders(db, current_user)
        if not local_rows:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Business Central is busy — retry",
            )
        payload = []
        for row in local_rows:
            so = normalize_so(str(row.bc_order_number or ""))
            extra = public_status_fields(statuses.get(so))
            payload.append(OrderResponse(
                id=row.bc_id or row.bc_order_id or str(row.id),
                number=row.bc_order_number,
                status=(row.status.value if row.status is not None else "open"),
                total_amount=float(row.total_amount) if row.total_amount is not None else None,
                currency=row.currency or "CAD",
                order_date=row.order_date.isoformat() if row.order_date else None,
                requested_delivery_date=row.requested_delivery_date.isoformat() if row.requested_delivery_date else None,
                stage=extra.get("stage"),
                stage_label=extra.get("stage_label"),
                stage_at=extra.get("stage_at"),
                eta=extra.get("eta"),
                flow=extra.get("flow"),
            ))
        return payload

    payload = []
    for o in bc_orders:
        so = normalize_so(str(o.get("number") or ""))
        extra = public_status_fields(statuses.get(so))
        payload.append(OrderResponse(
            id=o.get("id", ""),
            number=o.get("number"),
            status=_map_bc_order_status(o.get("status", "")),
            total_amount=o.get("totalAmountIncludingTax"),
            currency=o.get("currencyCode") or "CAD",
            order_date=o.get("orderDate"),
            requested_delivery_date=o.get("requestedDeliveryDate"),
            stage=extra.get("stage"),
            stage_label=extra.get("stage_label"),
            stage_at=extra.get("stage_at"),
            eta=extra.get("eta"),
            flow=extra.get("flow"),
        ))
    return payload


@router.get("/orders/estimated-timelines")
def get_estimated_timelines(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Lead-time ETAs for each customer-facing stage.

    Upwardor acknowledgement to warehouse ship is 3 weeks. These figures
    replace the generic 1/3/10/2/1-day defaults.
    """
    from app.services.customer_order_status import estimated_lead_times

    return estimated_lead_times()


@router.get("/orders/{order_id}", response_model=OrderDetailResponse)
def get_order_detail(
    order_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Get order detail with lines, shipments and invoices — fetched live from BC"""
    if not current_user.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account not linked to Business Central customer"
        )

    try:
        order_data = bc_client.get_customer_order_details(order_id, current_user.bc_customer_id)
    except Exception as e:
        logger.error(f"Error fetching order details from BC: {e}")
        order_data = None
        bc_failed = True
    else:
        bc_failed = False

    if not order_data:
        from app.services.customer_order_lookup import local_sales_order
        from app.db.models import Invoice as LocalInvoice, PackingSlip
        local = local_sales_order(db, current_user, order_id)
        if local is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE if bc_failed else status.HTTP_404_NOT_FOUND,
                detail="Business Central is busy — retry" if bc_failed else "Order not found",
            )
        from app.services.customer_order_status import public_status_fields, redact_customer_text
        from app.services.late_orders import normalize_so
        so = normalize_so(str(local.bc_order_number or ""))
        extra = public_status_fields(_status_map_for_user(db, current_user).get(so))
        local_invoices = db.query(LocalInvoice).filter(LocalInvoice.sales_order_id == local.id).all()
        slips = db.query(PackingSlip).filter(PackingSlip.so_number == so).all() if so else []
        return OrderDetailResponse(
            order=OrderResponse(
                id=local.bc_id or local.bc_order_id or str(local.id),
                number=local.bc_order_number,
                status=(local.status.value if local.status is not None else "open"),
                total_amount=float(local.total_amount) if local.total_amount is not None else None,
                currency=local.currency or "CAD",
                order_date=local.order_date.isoformat() if local.order_date else None,
                requested_delivery_date=local.requested_delivery_date.isoformat() if local.requested_delivery_date else None,
                stage=extra.get("stage"),
                stage_label=extra.get("stage_label"),
                stage_at=extra.get("stage_at"),
                eta=extra.get("eta"),
                flow=extra.get("flow"),
            ),
            lines=[
                OrderLineResponse(
                    line_number=item.bc_line_no,
                    item_number=item.item_no,
                    description=redact_customer_text(item.description),
                    quantity=item.quantity,
                    unit_price=float(item.unit_price) if item.unit_price is not None else None,
                    line_amount=float(item.line_amount) if item.line_amount is not None else None,
                )
                for item in (local.line_items or [])
            ],
            shipments=[
                ShipmentResponse(
                    id=str(slip.id),
                    number=slip.shipment_number,
                    shipment_date=slip.posting_date.isoformat() if slip.posting_date else None,
                    ship_to_name=None,
                )
                for slip in slips
            ],
            invoices=[
                InvoiceResponse(
                    id=inv.bc_invoice_id or str(inv.id),
                    number=inv.invoice_number,
                    status=inv.status.value if inv.status is not None else None,
                    total_amount=float(inv.total_amount) if inv.total_amount is not None else None,
                    due_date=inv.due_date.isoformat() if inv.due_date else None,
                    invoice_date=inv.posted_at.isoformat() if inv.posted_at else None,
                )
                for inv in local_invoices
            ],
        )

    # Map order lines
    lines = [
        OrderLineResponse(
            line_number=ln.get("lineObjectNumber") or ln.get("sequence"),
            item_number=ln.get("lineObjectNumber"),
            description=ln.get("description"),
            quantity=ln.get("quantity"),
            unit_price=ln.get("unitPrice"),
            line_amount=ln.get("amountIncludingTax") or ln.get("netAmount"),
        )
        for ln in order_data.get("lines", [])
    ]

    # Map shipments
    shipments = [
        ShipmentResponse(
            id=s.get("id", ""),
            number=s.get("number"),
            shipment_date=s.get("shipmentDate"),
            ship_to_name=s.get("shipToName"),
        )
        for s in order_data.get("shipments", [])
    ]

    # Map invoices
    invoices = [
        InvoiceResponse(
            id=inv.get("id", ""),
            number=inv.get("number"),
            status=inv.get("status"),
            total_amount=inv.get("totalAmountIncludingTax"),
            due_date=inv.get("dueDate"),
            invoice_date=inv.get("invoiceDate"),
        )
        for inv in order_data.get("invoices", [])
    ]

    from app.services.customer_order_status import public_status_fields
    from app.services.late_orders import normalize_so

    so = normalize_so(str(order_data.get("number") or ""))
    extra = public_status_fields(_status_map_for_user(db, current_user).get(so))
    return OrderDetailResponse(
        order=OrderResponse(
            id=order_data.get("id", ""),
            number=order_data.get("number"),
            status=_map_bc_order_status(order_data.get("status", "")),
            total_amount=order_data.get("totalAmountIncludingTax"),
            currency=order_data.get("currencyCode") or "CAD",
            order_date=order_data.get("orderDate"),
            requested_delivery_date=order_data.get("requestedDeliveryDate"),
            stage=extra.get("stage"),
            stage_label=extra.get("stage_label"),
            stage_at=extra.get("stage_at"),
            eta=extra.get("eta"),
            flow=extra.get("flow"),
        ),
        lines=lines,
        shipments=shipments,
        invoices=invoices,
    )


def _board_order_for_customer(db: Session, current_user: User, order_id: str):
    from app.db.models import OrderBoardOrder
    from app.services.late_orders import normalize_so

    token = str(order_id or "").strip()
    so = normalize_so(token)
    row = None
    if so:
        row = db.query(OrderBoardOrder).filter(OrderBoardOrder.so_number == so).one_or_none()
    if row is None and token:
        row = db.query(OrderBoardOrder).filter(OrderBoardOrder.bc_id == token).one_or_none()
    if row is None:
        return None
    customer_number = _customer_number_for_user(db, current_user)
    if customer_number and row.customer_number and row.customer_number != customer_number:
        return None
    if customer_number and row.customer_number == customer_number:
        return row
    return None


@router.get("/orders/{order_id}/tracking", response_model=OrderTrackingResponse)
def get_order_tracking(
    order_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Customer tracking from the stored order-status engine."""
    if not current_user.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account not linked to Business Central customer"
        )

    from app.db.models import CustomerOrderEvent, CustomerOrderStatus, PackingSlip
    from app.services.customer_order_status import (
        customer_timeline,
        public_status_fields,
        redact_detail,
        stage_label,
    )
    from app.services.late_orders import normalize_so

    board_row = _board_order_for_customer(db, current_user, order_id)
    order_data = None
    so_number = board_row.so_number if board_row is not None else normalize_so(order_id)
    if board_row is None:
        try:
            order_data = bc_client.get_customer_order_details(order_id, current_user.bc_customer_id)
        except Exception as e:
            logger.error(f"Error verifying order ownership from BC: {e}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to fetch order tracking from Business Central"
            )
        if not order_data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found"
            )
        so_number = normalize_so(str(order_data.get("number") or "")) or so_number

    status_row = None
    if so_number:
        status_row = db.query(CustomerOrderStatus).filter(CustomerOrderStatus.so_number == so_number).one_or_none()
        customer_number = _customer_number_for_user(db, current_user)
        if status_row is not None and customer_number and status_row.customer_number and status_row.customer_number != customer_number:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        if status_row is not None and status_row.bc_customer_id and status_row.bc_customer_id != current_user.bc_customer_id:
            if not customer_number or status_row.customer_number != customer_number:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    events = []
    if so_number:
        events = (
            db.query(CustomerOrderEvent)
            .filter(CustomerOrderEvent.so_number == so_number)
            .order_by(CustomerOrderEvent.occurred_at.asc())
            .all()
        )

    if status_row is None:
        # Board has not computed a stage yet. Keep a pending customer timeline
        # instead of exposing Business Central Open/Released header status.
        fallback = {
            "flow": "supplier",
            "stage": "pending",
            "stage_at": board_row.order_date if board_row is not None else None,
            "detail": {"summary": "We have your order and are preparing it.", "groups": []},
        }
        timeline_rows = customer_timeline(fallback, events)
        extra = {
            "stage": "pending",
            "stage_label": stage_label("pending"),
            "stage_at": None,
            "eta": None,
            "flow": "supplier",
            "detail": fallback["detail"],
        }
        order_number = so_number or (order_data or {}).get("number")
    else:
        extra = public_status_fields(status_row)
        timeline_rows = customer_timeline(
            {
                "flow": status_row.flow,
                "stage": status_row.stage,
                "stage_at": status_row.stage_at,
                "detail": status_row.detail or {},
                "include_materials": bool((status_row.detail or {}).get("groups")) or status_row.stage == "materials_ordered",
            },
            events,
        )
        order_number = status_row.so_number

    shipments = []
    if so_number:
        for slip in db.query(PackingSlip).filter(PackingSlip.so_number == so_number).all():
            shipments.append(ShipmentResponse(
                id=str(slip.id),
                number=slip.shipment_number,
                shipment_date=slip.posting_date.isoformat() if slip.posting_date else None,
                ship_to_name=None,
            ))
    if not shipments and order_data:
        shipments = [
            ShipmentResponse(
                id=s.get("id", ""),
                number=s.get("number"),
                shipment_date=s.get("shipmentDate"),
                ship_to_name=s.get("ship_to_name") or s.get("shipToName"),
            )
            for s in order_data.get("shipments", [])
        ]

    detail = redact_detail(extra.get("detail") or {})
    return OrderTrackingResponse(
        order_number=order_number,
        current_status=extra.get("stage_label") or extra.get("stage") or "Pending",
        timeline=[TrackingEvent(**row) for row in timeline_rows],
        shipments=shipments,
        stage=extra.get("stage"),
        stage_label=extra.get("stage_label"),
        stage_at=extra.get("stage_at"),
        eta=extra.get("eta"),
        flow=extra.get("flow"),
        detail=detail,
        groups=(detail or {}).get("groups") or [],
    )


@router.get("/orders/{order_id}/acknowledgement")
def download_order_acknowledgement(
    order_id: str,
    current_user: User = Depends(get_current_customer),
):
    """Download order acknowledgement PDF from Business Central"""
    if not current_user.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account not linked to Business Central customer"
        )

    # Verify customer ownership by fetching the order from BC
    try:
        order_data = bc_client.get_customer_order_details(order_id, current_user.bc_customer_id)
    except Exception as e:
        logger.error(f"Error verifying order ownership: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to verify order in Business Central"
        )

    if not order_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found"
        )

    try:
        pdf_bytes = bc_client.get_order_confirmation_pdf(order_id)

        order_number = order_data.get("number", order_id)
        filename = f"Order_Acknowledgement_{order_number}.pdf"

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"'
            }
        )
    except Exception as e:
        logger.error(f"Error downloading order acknowledgement PDF: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to download order acknowledgement PDF"
        )


# ============================================================================
# HISTORY ENDPOINTS
# ============================================================================

@router.get("/history")
def get_customer_history(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Get customer history - past orders and invoices summary"""
    if not current_user.bc_customer_id:
        return {
            "total_orders": 0,
            "total_spent": 0,
            "recent_orders": [],
            "recent_invoices": []
        }

    # Get completed orders count and total
    completed_orders = db.query(SalesOrder).filter(
        SalesOrder.customer_id == current_user.bc_customer_id,
        SalesOrder.status.in_(["completed", "invoiced"])
    ).all()

    total_spent = sum(
        float(o.total_amount) for o in completed_orders
        if o.total_amount
    )

    # Get recent orders
    recent_orders = db.query(SalesOrder).filter(
        SalesOrder.customer_id == current_user.bc_customer_id
    ).order_by(SalesOrder.created_at.desc()).limit(5).all()

    # Get recent invoices
    order_ids = [o.id for o in recent_orders]
    recent_invoices = db.query(Invoice).filter(
        Invoice.sales_order_id.in_(order_ids)
    ).order_by(Invoice.created_at.desc()).limit(5).all()

    return {
        "total_orders": len(completed_orders),
        "total_spent": total_spent,
        "currency": "CAD",
        "recent_orders": [
            {
                "id": o.id,
                "bc_order_number": o.bc_order_number,
                "status": o.status.value,
                "total_amount": float(o.total_amount) if o.total_amount else None,
                "created_at": o.created_at.isoformat() if o.created_at else None
            }
            for o in recent_orders
        ],
        "recent_invoices": [
            {
                "id": i.id,
                "invoice_number": i.invoice_number,
                "status": i.status.value,
                "total_amount": float(i.total_amount) if i.total_amount else None,
                "due_date": i.due_date.isoformat() if i.due_date else None
            }
            for i in recent_invoices
        ]
    }

