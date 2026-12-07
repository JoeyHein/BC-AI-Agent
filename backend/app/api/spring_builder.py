"""Staff Spring Builder.

One POST maps replacement springs to wire, cones, and PVC, prices them on
the customer's BC price group, and can create a sales quote or append lines
to one that already exists.

Spring spec body (the default)::

    {
      "customer": "<BC customer id>",
      "shaft": "1-1/4",
      "springs": [
        {"wire": 0.362, "id": 6, "length": 44, "hand": "RH", "qty": 1}
      ],
      "commit": false
    }

``commit: true`` writes the quote. ``quote_number`` adds lines to that
quote instead of creating one. Door sizing uses ``mode: "door"`` and a
``door`` object; cycle life defaults to 10,000. See docs/SPRING_BUILDER.md.
"""

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.staff_principal import require_staff
from app.db.database import get_db
from app.db.models import User
from app.integrations.bc.client import bc_client
from app.services.spring_quote_service import SpringQuoteError, run_spring_quote

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/spring-builder", tags=["spring-builder"])


@router.post("/quote")
def post_spring_quote(
    body: Dict[str, Any],
    _user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    """Preview or commit a spring quote. Staff JWT, or a service key with quotes:spring_builder."""
    try:
        return run_spring_quote(body, db=db, bc=bc_client)
    except SpringQuoteError as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Spring quote failed before a complete BC write")
        raise HTTPException(
            status_code=502,
            detail="Business Central did not accept the spring quote.",
        ) from exc
