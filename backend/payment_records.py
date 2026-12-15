"""Manual payment diary and invoice records (no transaction processing)."""

from __future__ import annotations

import base64
import json
import re
import textwrap
from datetime import date, datetime, timezone
from typing import Any, Literal
from urllib.parse import quote

import fitz
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from backend.payment_access import get_payment_profile, payment_record_query

MAX_AMOUNT_PAISE = 100_000_000_000


class RecordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_type: Literal["paid", "received"]
    person_name: str = Field(min_length=1, max_length=160)
    amount_paise: int = Field(gt=0, le=MAX_AMOUNT_PAISE)
    date: date
    payment_method: Literal["cash", "upi", "bank_transfer", "cheque", "other"]
    description: str = Field(default="", max_length=1000)

    @field_validator("person_name", "description")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("person_name")
    @classmethod
    def require_person(cls, value: str) -> str:
        if not value:
            raise ValueError("Enter a person's name")
        return value


class InvoiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lawyer_name: str = Field(min_length=1, max_length=180)
    client_name: str = Field(min_length=1, max_length=160)
    invoice_number: str = Field(default="", max_length=80)
    date: date
    description: str = Field(min_length=1, max_length=1000)
    amount_paise: int = Field(gt=0, le=MAX_AMOUNT_PAISE)
    notes: str = Field(default="", max_length=1000)

    @field_validator("lawyer_name", "client_name", "invoice_number", "description", "notes")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("lawyer_name", "client_name", "description")
    @classmethod
    def require_text(cls, value: str) -> str:
        if not value:
            raise ValueError("This field is required")
        return value


def _public(document: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    result = jsonable_encoder(
        {key: value for key, value in document.items() if key in fields},
        custom_encoder={ObjectId: str},
    )
    result["id"] = str(document["_id"]) if "_id" in document else document.get("id")
    return result


RECORD_FIELDS = (
    "payment_type", "person_name", "amount_paise", "date", "payment_method", "description",
    "created_at", "updated_at", "source",
)
INVOICE_FIELDS = (
    "lawyer_name", "client_name", "invoice_number", "date", "description", "amount_paise",
    "subtotal_paise", "total_amount_paise", "notes", "created_at", "record_source", "invoice_source",
)


def _iso_day(value: date) -> str:
    return value.isoformat()


def _invoice_pdf(invoice: dict[str, Any]) -> bytes:
    document = fitz.open()
    page = document.new_page(width=595, height=842)
    title = "INVOICE" if invoice.get("invoice_source") == "manual_record" else "HISTORICAL INVOICE COPY"
    page.insert_text((48, 64), title, fontsize=20, fontname="helv", color=(0.12, 0.16, 0.18))
    page.draw_line((48, 82), (545, 82), color=(0.72, 0.58, 0.32), width=1)
    rows = [
        f"Invoice number: {invoice.get('invoice_number', '')}",
        f"Date: {invoice.get('date', '')}",
        f"From: {invoice.get('lawyer_name', '')}",
        f"Bill to: {invoice.get('client_name', '')}",
        "",
        "Service description:",
        invoice.get("description", ""),
        "",
        f"Amount: INR {int(invoice.get('amount_paise', 0)) / 100:.2f}",
    ]
    if invoice.get("notes"):
        rows.extend(["", f"Notes: {invoice['notes']}"])
    if invoice.get("invoice_source") != "manual_record":
        rows.extend(["", "Historical copy generated from the stored record; original source data was not changed."])
    y = 112
    for row in rows:
        for line in textwrap.wrap(str(row), width=84, break_long_words=True) or [""]:
            if y > 800:
                page = document.new_page(width=595, height=842)
                y = 56
            page.insert_text((48, y), line, fontsize=11, fontname="helv", color=(0.12, 0.16, 0.18))
            y += 17
        y += 4
    result = document.tobytes(garbage=4, deflate=True)
    document.close()
    return result


async def ensure_payment_record_indexes(database: Any) -> None:
    await database.payment_records.create_index(
        [("profile_id", ASCENDING), ("date", DESCENDING), ("created_at", DESCENDING), ("_id", DESCENDING)],
        name="profile_payment_records_date",
    )
    await database.payment_records.create_index(
        [("profile_id", ASCENDING), ("created_at", DESCENDING)],
        name="profile_payment_records_created",
    )


def create_payment_records_router(get_database: Any, current_user: Any, csrf_check: Any) -> APIRouter:
    router = APIRouter(tags=["Payment records"])

    async def owned_record(database: Any, profile: dict[str, Any], record_id: str) -> dict[str, Any]:
        try:
            object_id = ObjectId(record_id)
        except Exception:
            raise HTTPException(404, "Payment record not found") from None
        record = await database.payment_records.find_one({"_id": object_id, "profile_id": profile["_id"]})
        if not record:
            raise HTTPException(404, "Payment record not found")
        return record

    @router.get("/api/payment-records")
    async def list_records(
        q: str = "",
        limit: int = 50,
        cursor: str | None = None,
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> dict[str, Any]:
        profile = await get_payment_profile(database, user)
        limit = min(max(limit, 1), 100)
        clauses: list[dict[str, Any]] = [{"profile_id": profile["_id"]}]
        if q.strip():
            pattern = re.escape(q.strip()[:100])
            clauses.append({"$or": [
                {"person_name": {"$regex": pattern, "$options": "i"}},
                {"description": {"$regex": pattern, "$options": "i"}},
                {"payment_type": {"$regex": pattern, "$options": "i"}},
                {"payment_method": {"$regex": pattern, "$options": "i"}},
            ]})
        if cursor:
            try:
                encoded = cursor + "=" * (-len(cursor) % 4)
                point = json.loads(base64.urlsafe_b64decode(encoded).decode("utf-8"))
                cursor_id = ObjectId(point["id"])
                cursor_date = point["date"]
                cursor_created = datetime.fromisoformat(point["created_at"])
            except Exception:
                raise HTTPException(400, "Invalid record cursor") from None
            clauses.append({"$or": [
                {"date": {"$lt": cursor_date}},
                {"date": cursor_date, "created_at": {"$lt": cursor_created}},
                {"date": cursor_date, "created_at": cursor_created, "_id": {"$lt": cursor_id}},
            ]})
        rows = await database.payment_records.find({"$and": clauses}).sort(
            [("date", DESCENDING), ("created_at", DESCENDING), ("_id", DESCENDING)]
        ).to_list(length=limit + 1)
        has_more = len(rows) > limit
        items = rows[:limit]
        next_cursor = None
        if has_more and items:
            last = items[-1]
            point = json.dumps({
                "id": str(last["_id"]),
                "date": last["date"],
                "created_at": last["created_at"].isoformat(),
            }).encode("utf-8")
            next_cursor = base64.urlsafe_b64encode(point).decode("ascii").rstrip("=")
        return {
            "items": [_public(item, RECORD_FIELDS) for item in items],
            "has_more": has_more,
            "next_cursor": next_cursor,
        }

    @router.post("/api/payment-records", status_code=status.HTTP_201_CREATED)
    async def create_record(
        body: RecordInput,
        request: Request,
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> dict[str, Any]:
        csrf_check(request)
        profile = await get_payment_profile(database, user, write=True)
        record = {
            **body.model_dump(exclude={"date"}),
            "date": _iso_day(body.date),
            "owner_id": profile["owner_id"],
            "profile_id": profile["_id"],
            "created_by": user["_id"],
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
            "source": "manual",
        }
        result = await database.payment_records.insert_one(record)
        record["_id"] = result.inserted_id
        return _public(record, RECORD_FIELDS)

    @router.put("/api/payment-records/{record_id}")
    async def update_record(
        record_id: str,
        body: RecordInput,
        request: Request,
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> dict[str, Any]:
        csrf_check(request)
        profile = await get_payment_profile(database, user, write=True)
        record = await owned_record(database, profile, record_id)
        fields = {**body.model_dump(exclude={"date"}), "date": _iso_day(body.date), "updated_at": datetime.now(timezone.utc)}
        await database.payment_records.update_one({"_id": record["_id"]}, {"$set": fields})
        record.update(fields)
        return _public(record, RECORD_FIELDS)

    @router.delete("/api/payment-records/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_record(
        record_id: str,
        request: Request,
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> Response:
        csrf_check(request)
        profile = await get_payment_profile(database, user, write=True)
        record = await owned_record(database, profile, record_id)
        await database.payment_records.delete_one({"_id": record["_id"]})
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get("/api/payment-records/invoices")
    async def list_invoices(
        q: str = "",
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> dict[str, Any]:
        profile = await get_payment_profile(database, user)
        scope = await payment_record_query(database, profile, "lawyer_id")
        query: dict[str, Any] = {"$and": [scope]}
        if q.strip():
            pattern = re.escape(q.strip()[:100])
            query["$and"].append({"$or": [
                {"invoice_number": {"$regex": pattern, "$options": "i"}},
                {"client_name": {"$regex": pattern, "$options": "i"}},
                {"description": {"$regex": pattern, "$options": "i"}},
            ]})
        rows = await database.invoices.find(query).sort(
            [("created_at", DESCENDING), ("_id", DESCENDING)]
        ).to_list(length=200)
        items = []
        for row in rows:
            source = row.get("record_source") or ("manual" if row.get("invoice_source") == "manual_record" else "legacy")
            row["record_source"] = source
            items.append(_public(row, INVOICE_FIELDS))
        return {"items": items}

    @router.post("/api/payment-records/invoices", status_code=status.HTTP_201_CREATED)
    async def create_invoice(
        body: InvoiceInput,
        request: Request,
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> dict[str, Any]:
        csrf_check(request)
        profile = await get_payment_profile(database, user, write=True)
        invoice_number = body.invoice_number or await _next_invoice_number(database, profile["owner_id"], body.date.year)
        if await database.invoices.find_one({"lawyer_id": profile["owner_id"], "invoice_number": invoice_number}):
            raise HTTPException(409, "That invoice number is already in use")
        invoice = {
            "lawyer_id": profile["owner_id"],
            "profile_id": profile["_id"],
            "actor_id": user["_id"],
            "lawyer_name": body.lawyer_name,
            "client_name": body.client_name,
            "invoice_number": invoice_number,
            "date": _iso_day(body.date),
            "description": body.description,
            "amount_paise": body.amount_paise,
            "notes": body.notes,
            "invoice_source": "manual_record",
            "record_source": "manual",
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
        }
        try:
            result = await database.invoices.insert_one(invoice)
        except DuplicateKeyError:
            raise HTTPException(409, "That invoice number is already in use") from None
        invoice["_id"] = result.inserted_id
        return _public(invoice, INVOICE_FIELDS)

    @router.get("/api/payment-records/invoices/{invoice_id}/pdf")
    async def invoice_pdf(
        invoice_id: str,
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> StreamingResponse:
        profile = await get_payment_profile(database, user)
        try:
            object_id = ObjectId(invoice_id)
        except Exception:
            raise HTTPException(404, "Invoice not found") from None
        scope = await payment_record_query(database, profile, "lawyer_id")
        invoice = await database.invoices.find_one({"$and": [{"_id": object_id}, scope]})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        if invoice.get("invoice_source") != "manual_record":
            invoice = {
                **invoice,
                "date": invoice.get("date") or invoice.get("created_at", ""),
                "amount_paise": invoice.get("total_amount_paise") or invoice.get("subtotal_paise") or 0,
            }
        content = _invoice_pdf(invoice)
        filename = quote(f"LegalSmart-{invoice.get('invoice_number', 'invoice')}.pdf")
        return StreamingResponse(
            iter([content]),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router


async def _next_invoice_number(database: Any, owner_id: ObjectId, year: int) -> str:
    counter = await database.invoice_counters.find_one_and_update(
        {"lawyer_id": owner_id, "year": year},
        {"$inc": {"sequence": 1}, "$setOnInsert": {"lawyer_id": owner_id, "year": year}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return f"LR-{year}-{counter['sequence']:05d}"
