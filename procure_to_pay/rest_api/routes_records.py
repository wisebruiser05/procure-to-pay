"""routes_records.py - looking up the company's records: suppliers, purchase orders, goods receipts, invoices.

Read-only. Lists come in pages of at most 50 ({"total", "limit", "offset", "results"}); ask for the
next page with offset. Every look-up needs the "view records" permission (not the Admin).
"""

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from procure_to_pay.rest_api.api_authentication import api_caller, database_work
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services import goods_receipts, invoices, purchase_orders, suppliers
from procure_to_pay.services.access_control import Actor

router = APIRouter()
LIMIT = Query(None, ge=1, description="Results per page (at most 50)")
OFFSET = Query(None, ge=0, description="How many results to skip, for the next page")
INVOICE_EXAMPLE = {"supplier_id": "SUP-001", "invoice_number": "BOS-INV-2041", "invoice_date": "2026-12-15",
                   "po_number": "PO-1001", "supplier_gstin": "27AAACB1234F1Z5", "subtotal": "12000.00",
                   "cgst_amount": "1080.00", "sgst_amount": "1080.00", "igst_amount": "0.00",
                   "total_amount": "14160.00",
                   "lines": [{"line_number": 1, "item_code": "PPR-A4-500", "quantity": "40", "unit_price": "300.00",
                              "line_total": "12000.00"}]}


# ------------------------------------------------------------------------------------- suppliers

@router.get("/suppliers", tags=["suppliers"], summary="Search suppliers")
def search_suppliers(text: str | None = Query(None, description="Part of the name, id or GSTIN"),
                     status: str | None = Query(None, description="active, blocked or pending"),
                     limit: int | None = LIMIT, offset: int | None = OFFSET,
                     caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(suppliers.search_suppliers(session, caller, text, status, limit, offset))


@router.get("/suppliers/{supplier_id}", tags=["suppliers"], summary="One supplier, with contract items and bank")
def get_supplier(supplier_id: str, caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(suppliers.get_supplier(session, caller, supplier_id))


# ------------------------------------------------------------------------------------- purchase orders and receipts

@router.get("/purchase-orders", tags=["purchase orders"], summary="Search purchase orders")
def search_purchase_orders(text: str | None = Query(None, description="Part of the PO number or supplier name"),
                           supplier_id: str | None = None,
                           status: str | None = Query(None, description="open, closed or cancelled"),
                           limit: int | None = LIMIT, offset: int | None = OFFSET,
                           caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(purchase_orders.search_purchase_orders(session, caller, text, supplier_id, status, limit, offset))


@router.get("/purchase-orders/{po_number}", tags=["purchase orders"],
            summary="One purchase order, with ordered, received and invoiced quantities per line")
def get_purchase_order(po_number: str, caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(purchase_orders.get_purchase_order(session, caller, po_number))


@router.get("/purchase-orders/{po_number}/goods-receipts", tags=["goods receipts"],
            summary="Everything received on one purchase order, added up per item")
def goods_receipts_for_purchase_order(po_number: str, caller: Actor = Depends(api_caller),
                                      session: Session = Depends(database_work)):
    return answer(goods_receipts.get_goods_receipts_for_purchase_order(session, caller, po_number))


@router.get("/goods-receipts", tags=["goods receipts"], summary="List goods receipts, newest first")
def list_goods_receipts(po_number: str | None = None, limit: int | None = LIMIT, offset: int | None = OFFSET,
                        caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(goods_receipts.list_goods_receipts(session, caller, po_number, limit, offset))


# ------------------------------------------------------------------------------------- invoices

@router.get("/invoices", tags=["invoices"], summary="Search recorded invoices")
def search_invoices(text: str | None = Query(None, description="Part of the invoice number, supplier or PO"),
                    supplier_id: str | None = None,
                    status: str | None = Query(None, description="One status, or several separated by commas"),
                    po_number: str | None = None,
                    due_within_days: int | None = Query(None, ge=0, le=365, description="Unpaid, due within N days"),
                    overdue: bool = Query(False, description="Unpaid and past the due date"),
                    limit: int | None = LIMIT, offset: int | None = OFFSET,
                    caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(invoices.search_invoices(session, caller, text, supplier_id, status, po_number, due_within_days,
                                           overdue, limit, offset))


@router.get("/invoices/{invoice_id}", tags=["invoices"],
            summary="One invoice, with its check cards, policy citations and approval progress")
def get_invoice(invoice_id: int, caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(invoices.get_invoice(session, caller, invoice_id))


@router.post("/invoices/find-duplicates", tags=["invoices"],
             summary="Recorded invoices and waiting requests that look like this invoice (records nothing)")
def find_duplicate_invoices(invoice: dict[str, Any] = Body(..., examples=[INVOICE_EXAMPLE]),
                            caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer({"possible_duplicates": invoices.find_duplicate_invoices(session, caller, invoice)})


@router.post("/invoices/check", tags=["invoices"],
             summary="Run every check on an invoice and get the status the policy demands (records nothing)")
def check_invoice(invoice: dict[str, Any] = Body(..., examples=[INVOICE_EXAMPLE]),
                  caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(invoices.check_invoice(session, caller, invoice))
