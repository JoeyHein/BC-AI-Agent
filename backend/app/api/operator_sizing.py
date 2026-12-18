"""Admin edits for the commercial operator sizing charts."""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.staff_principal import require_staff
from app.db.database import get_db
from app.services.operator_sizing_service import load_document, reset_document, save_document

router = APIRouter(
    prefix="/api/admin/operator-sizing",
    tags=["operator-sizing"],
    dependencies=[Depends(require_staff)],
)


class OperatorSizingDocument(BaseModel):
    settings: Dict[str, Any]
    operators: List[Dict[str, Any]]
    area_columns: Optional[List[str]] = None
    area_aliases: Optional[Dict[str, str]] = None
    sources: Optional[Dict[str, str]] = None
    version: Optional[int] = 1


class OperatorSizingSettings(BaseModel):
    default_cycles_per_day: float = Field(ge=0)
    weight_margin_pct: float = Field(ge=0)
    enforcement: str


@router.get("")
def get_operator_sizing(db: Session = Depends(get_db)):
    document = load_document(db)
    return {"success": True, "data": document}


@router.put("")
def put_operator_sizing(body: OperatorSizingDocument, db: Session = Depends(get_db)):
    current = load_document(db)
    document = body.model_dump()
    document["area_columns"] = document.get("area_columns") or current.get("area_columns")
    document["area_aliases"] = document.get("area_aliases") or current.get("area_aliases")
    document["sources"] = document.get("sources") or current.get("sources")
    saved = save_document(db, document)
    return {"success": True, "data": saved}


@router.put("/settings")
def put_operator_sizing_settings(body: OperatorSizingSettings, db: Session = Depends(get_db)):
    document = load_document(db)
    document["settings"] = body.model_dump()
    saved = save_document(db, document)
    return {"success": True, "data": saved["settings"]}


@router.post("/reset")
def reset_operator_sizing(db: Session = Depends(get_db)):
    reset_document(db)
    return {"success": True, "data": load_document(None)}
