---
document_type: policy
document_number: AP-POL-2026
version: 4.0
owner: Finance Controller
approved_by: Board Audit Committee
effective_date: 1 April 2026
last_revised: 19 December 2026
classification: Internal
revision: 1.0 | 1 April 2024 | First issue
revision: 2.0 | 1 April 2025 | Three-way match tolerance set at 2%; duplicate rules added
revision: 3.0 | 1 April 2026 | Maker-checker, roles and audit rules; GST checks moved to the GST guide
revision: 3.2 | 1 December 2026 | Status changes (AP-10)
revision: 4.0 | 19 December 2026 | Three roles, approvals on the agent page; two-Manager approval and GST routing withdrawn
---

# Accounts Payable Policy

## AP-1 Purpose and scope

This policy sets how supplier invoices are received, checked, routed and approved before payment. It applies to every invoice for goods bought on a purchase order (PO). Making payments and tax filing are handled by Treasury and Tax and are outside this policy. Agreed prices and payment terms are set in each supplier's contract.

## AP-2 Roles and approval authority

### AP-2.1 Procurement and Analyst

A Procurement Officer may request changes to suppliers and purchasing: adding a supplier or changing its status, raising a purchase order or changing its status, and recording a goods receipt. An AP Analyst receives invoices, runs the three-way match and routes each invoice to the correct status; an Analyst may request recording an invoice or changing its status. Neither may approve or reject any change.

### AP-2.2 Manager approval

Only an AP Manager may approve or reject a change, including the recording of an invoice. The Manager decides personally on the agent page. When the Manager approves an invoice proposed as READY FOR APPROVAL, the invoice is approved for payment. Every approval must appear in the audit log with the Manager's role and the time.

### AP-2.3 Segregation of duties

The person who orders goods never books the supplier's invoice: Procurement may not request invoice changes, and an Analyst may not request supplier, purchase order or goods receipt changes. No change to the Procure-to-Pay system may be made by an automated agent without a person reviewing and approving it. Agents and other programs may read records and prepare requests only. They can never approve a request or an invoice; approvals are made only by a person on the agent page.

### AP-2.4 Maker-checker

The person who requests a change can never approve the same change. A second person must decide. A request prepared by an AI agent counts as a request by the person who ran the agent.

### AP-2.5 Acting in a role

Each person works in the role chosen on the agent page (Procurement, Analyst or Manager). The Procure-to-Pay system refuses any action the chosen role may not take, whether it comes from a person or from an agent acting for them.

## AP-3 Required documents

### AP-3.1 Purchase order reference

Every invoice must quote a valid purchase order number issued to the same supplier. An invoice with no PO, with a PO issued to a different supplier, or with a cancelled PO, is routed as an EXCEPTION.

### AP-3.2 Goods receipt

Goods must be received and recorded on a goods receipt note (GRN) before an invoice for them can be approved. If no GRN exists for the PO, the invoice is placed on hold until the goods are received.

## AP-4 Three-way match

The invoice, the purchase order and the goods receipt are compared line by line by item code.

### AP-4.1 Price tolerance

The invoiced unit price may differ from the PO unit price by at most 2% (two percent) per line, above or below. A line whose unit price is more than 2% above or below the PO unit price fails the match. The agreed contract price in the supplier's contract is the reference when the PO and contract disagree.

### AP-4.2 Quantity

The invoiced quantity must equal the quantity received on the goods receipt(s) and not yet invoiced, exactly, with zero tolerance. Invoicing for more than was received, or more than was ordered, fails the match.

### AP-4.3 Lines not on the purchase order

An invoice line whose item code is not on the PO fails the match.

## AP-5 Invoice arithmetic

### AP-5.1 Line totals

Each line total must equal quantity multiplied by unit price, allowing a rounding difference of at most 0.01.

### AP-5.2 Subtotal

The subtotal must equal the sum of all line totals, allowing a rounding difference of at most 0.01.

### AP-5.3 Invoice total

The invoice total must equal the subtotal plus GST (CGST, SGST and IGST), allowing a rounding difference of at most 0.01.

## AP-6 Duplicate invoices

### AP-6.1 Same invoice number

An invoice with the same supplier and the same invoice number as an invoice already recorded, or already waiting for approval, is a duplicate. The same file received twice is also a duplicate.

### AP-6.2 Same amount and date

An invoice from the same supplier with the same total and the same invoice date as an existing invoice is treated as a suspected duplicate and handled as a duplicate until a person confirms otherwise.

### AP-6.3 Handling duplicates

A duplicate must never be approved or paid. It is recorded with status DUPLICATE and the original invoice is referenced in the reason.

## AP-7 Routing

### AP-7.1 Ready for approval

An invoice that passes the PO and GRN checks (AP-3), the three-way match within tolerance (AP-4), the arithmetic checks (AP-5), and the duplicate check (AP-6), from a supplier that is not blocked (AP-7.8), is routed as READY FOR APPROVAL.

### AP-7.2 On hold

An invoice that fails the price tolerance (AP-4.1) or the quantity check (AP-4.2), has a line that is not on the PO (AP-4.3), or has no goods receipt (AP-3.2), is placed ON HOLD. The reason must quote the PO line and, for price differences, the contract price. The buyer contacts the supplier for a credit note or a corrected invoice.

### AP-7.3 Arithmetic exceptions

An invoice that fails an arithmetic check (AP-5) is routed as an EXCEPTION and returned to the supplier for a corrected invoice. It must not be corrected by AP.

### AP-7.4 Unreadable invoices

If invoice data cannot be extracted with confidence, or the extracted line totals do not add up to the invoice total, the invoice is routed as an EXCEPTION for manual keying. Values must never be guessed.

### AP-7.5 Approval

Only invoices proposed or recorded as READY FOR APPROVAL may be approved for payment, and only by a Manager (AP-2.2). The Manager's approval records the invoice as APPROVED.

### AP-7.6 Withdrawn

Withdrawn in version 4.0. One Manager's approval is enough for every invoice.

### AP-7.7 Withdrawn

Withdrawn in version 4.0. GST registration checks are made by the Tax team outside this policy; GST amounts are still part of the invoice arithmetic (AP-5.3).

### AP-7.8 Blocked suppliers

An invoice from a blocked supplier may be recorded, but it may never be routed as READY FOR APPROVAL or approved while the supplier is blocked. It is placed ON HOLD until the supplier is active again.

## AP-8 Payment terms

The due date is the invoice date plus the payment terms in the supplier's contract. Where the contract is silent, terms are net 30 days.

## AP-9 Audit and data protection

Every step taken on an invoice, by a person or an agent, is recorded in the audit log. Personal data in the audit log, including names, phone numbers, email addresses and bank account numbers, must be masked. People are identified in the audit log by employee code and role.

## AP-10 Changing an invoice's status

An Analyst may request a change to a recorded invoice's routing status, for example from ON HOLD to READY FOR APPROVAL once the missing goods receipt has been recorded, or once a credit note has corrected the price. The request must give the reason and the policy rule, and a Manager must approve it (AP-2.2, AP-2.4). When the Manager approves a change to READY FOR APPROVAL, the invoice is approved for payment (AP-7.5).
