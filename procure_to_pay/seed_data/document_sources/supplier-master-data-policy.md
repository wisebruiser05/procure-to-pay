---
document_type: policy
document_number: SM-POL-2026
version: 1.4
owner: Finance Controller
approved_by: Chief Financial Officer
effective_date: 1 April 2026
classification: Internal
revision: 1.0 | 1 April 2024 | First issue
revision: 1.3 | 1 October 2025 | Call-back verification for bank changes (SM-4)
revision: 1.4 | 1 April 2026 | Blocking on cancelled GST registration (SM-6.2)
---

# Supplier Master Data Policy

## SM-1 Purpose and scope

The supplier master is the Procure-to-Pay system's record of every supplier: legal name, GST registration, address, contact person, bank account and payment terms. Wrong or fraudulent supplier data leads to wrong payments, so every change is controlled by this policy.

## SM-2 Adding a new supplier

### SM-2.1 Required documents

A new supplier is added only with: the GST registration certificate, the PAN card, a cancelled cheque or bank letter for the bank account, and a signed supply agreement or quotation.

### SM-2.2 GSTIN validation

The supplier's GSTIN must have the correct format and check character, its state code must match the supplier's registered address, and the PAN inside the GSTIN must be the supplier's PAN (GST Invoice Compliance Guide, rule GST-2).

### SM-2.3 Approval

Procurement requests the new supplier in the Procure-to-Pay system and a Manager approves it. The person who requested it may not approve it (Accounts Payable Policy, rule AP-2.4).

## SM-3 Changing supplier details

### SM-3.1 Every change is a request

Any change to a supplier record (name, address, contact, payment terms, status) is made by a change request that shows the old and the new values, approved by a Manager.

### SM-3.2 Contact details

Contact names, phone numbers and email addresses are personal data. They are used only to deal with the supplier and are masked in the audit log (Accounts Payable Policy, rule AP-9).

## SM-4 Bank account changes

### SM-4.1 Call-back verification

A request to change a supplier's bank account is the most common route for invoice fraud. Before the change is requested, Procurement must phone the supplier on the phone number already held in the supplier master, never on a number given in the change letter or email, and confirm the change with the supplier's known contact.

### SM-4.2 What must be recorded

The change request must record who made the call-back, the number called, the date and time of the call and what the supplier confirmed. A request without these details is refused.

### SM-4.3 Approval

A Manager approves the bank account change. The person who requested it may not approve it.

### SM-4.4 First payment after a change

For 30 days after a bank account change, the supplier's invoices are flagged on screen so the approving Manager takes extra care.

## SM-5 Payment terms

Payment terms in the supplier master must equal those in the supplier's contract (Accounts Payable Policy, rule AP-8).

## SM-6 Blocking a supplier

### SM-6.1 Reasons to block

A supplier is blocked when its GST registration is cancelled or suspended, when it is suspected of fraud, or when its contract has ended without renewal.

### SM-6.2 Cancelled GST registration

If the GST portal shows a supplier's registration as cancelled, the supplier is blocked the same day. GST charged by a supplier with a cancelled registration cannot be claimed as input tax credit.

### SM-6.3 Effect of blocking

While a supplier is blocked, no new purchase orders may be raised, open purchase orders are reviewed for cancellation, and none of its invoices may be routed as ready for approval or approved (Accounts Payable Policy, rule AP-7.8).
