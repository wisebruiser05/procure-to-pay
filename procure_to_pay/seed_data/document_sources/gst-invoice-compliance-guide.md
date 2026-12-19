---
document_type: guide
document_number: GST-GUIDE-2026
version: 1.1
owner: Tax Manager
approved_by: Finance Controller
effective_date: 1 April 2026
classification: Internal
revision: 1.0 | 1 April 2025 | First issue
revision: 1.1 | 1 April 2026 | GSTIN check character and rounding allowance
---

# GST Invoice Compliance Guide

## GST-1 Purpose

The company can claim input tax credit on GST it pays only if the supplier's tax invoice is correct. AP therefore checks every invoice's GST details before it is approved.

## GST-2 The supplier's GSTIN

### GST-2.1 Format and check character

A GSTIN has 15 characters: a 2-digit state code, the 10-character PAN, a registration number, the letter Z and a check character. The check character is computed from the first 14 characters; a GSTIN whose check character does not match contains a typing mistake and is invalid.

### GST-2.2 Same as the supplier master

The GSTIN printed on the invoice must be exactly the GSTIN held in the supplier master for that supplier.

### GST-2.3 State code

The first two digits of the GSTIN are the supplier's state code and must match the state of the supplier's registered address.

## GST-3 Which GST applies

### GST-3.1 Same state: CGST and SGST

When the supplier is registered in the same state as the place of supply, the invoice charges Central GST (CGST) and State GST (SGST) in two equal halves, for example 9% CGST and 9% SGST for an 18% item. No IGST may be charged.

### GST-3.2 Other state: IGST

When the supplier is registered in another state, the invoice charges Integrated GST (IGST) at the full rate, for example 18%. No CGST or SGST may be charged.

### GST-3.3 Place of supply

Goods are delivered to the company's Pune plant or Bhiwandi warehouse, both in Maharashtra (state code 27). The place of supply is therefore Maharashtra for every invoice.

## GST-4 The amount of GST

### GST-4.1 Rate by HSN code

Each item has an HSN code (the GST classification of goods) and a GST rate, held in the item master. GST on an invoice is the taxable value of each line multiplied by its item's GST rate, added up per rate.

### GST-4.2 Rounding

The GST charged may differ from the calculated amount by at most INR 1.00 per invoice, for rounding.

## GST-5 What a tax invoice must show

A valid tax invoice shows: the supplier's name, address and GSTIN; a unique invoice number; the invoice date; the buyer's name, address and GSTIN; the place of supply; for each line the description, quantity, unit and taxable value; the GST rate and the amount of CGST and SGST, or of IGST, shown separately; and the total.

## GST-6 When a GST check fails

An invoice that fails a GST check is not approved. It is routed as an EXCEPTION and returned to the supplier for a corrected tax invoice (Accounts Payable Policy, rule AP-7.7). AP never corrects GST on a supplier's invoice.
