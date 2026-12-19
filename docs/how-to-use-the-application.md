# How to use the Procure-to-Pay application

This guide walks through the everyday tasks, role by role. To start the application, see the [README](../README.md), part 1.

All data is synthetic: Acme Manufacturing Pvt Ltd, its suppliers and its people are fiction.

## Signing in

1. Open http://localhost:8000.
2. Type a username from the list on the sign-in page. The password is the one in `.env` (`PROCURE_TO_PAY_DEMO_USER_PASSWORD`).
3. To finish, use **Sign out** at the top right. You are also signed out automatically after a while without activity.

To change your own password, use **Change my password** at the top right.

| Username | Role | Use it to |
|---|---|---|
| `neha.kulkarni` | Procurement | Look after suppliers, purchase orders and goods receipts |
| `asha.rao`, `vikram.joshi` | Analyst | Record supplier invoices and route them |
| `ravi.shah`, `meera.pillai` | Manager | Decide on requests and approve invoices for payment |
| `arjun.nair` | Admin | Manage accounts and API keys |

## The one rule to remember

**Every change is a request that someone else must decide.** When you send a change, it waits on the **Approvals** page. Nothing in the records changes until a person approves it, and you can never approve your own request. That's why you see a 🔒 lock instead of an Approve button on your own requests.

## Finding things

Every list page works the same way:

- **Tiles** at the top (for example *On hold*, *Overdue*, *Waiting for me*) show a count. Click one to filter the list to it.
- **Search** and the drop-downs narrow the list further.
- **Export CSV** downloads exactly what you are looking at, as a spreadsheet file.
- Click a blue number (invoice, PO, supplier, request) to open its page.

**Documents** holds the company's four policies and seven supplier contracts. Type a question, for example *"How far may the price differ from the PO?"*. Each answer names its rule, such as `ap-policy.pdf §AP-4.1`, and opens the PDF.

---

## Procurement (Neha)

**Add a supplier**

1. **Suppliers** → **+ New supplier**.
2. Fill in the legal name, GSTIN, PAN, address, contact and bank details, plus a reason.
3. **Send for approval**. The supplier appears only after a Manager approves it.

**Change a supplier's details, or block it**

Open the supplier → **Change details or status** → change the fields and give a reason → **Send for approval**.

**Change a supplier's bank account**

1. First phone the supplier **on the number already in the system**, never on a number from the email or letter asking for the change.
2. Open the supplier → **Change bank account**.
3. Fill in the new account, who made the call-back, the number called and when, then **Send for approval**.

After approval, the supplier's invoices are flagged for 30 days as a warning.

**Place a purchase order**

1. **Purchase orders** → **+ New purchase order**, then choose the supplier.
2. Enter quantities. Prices come from the supplier's contract and cannot be typed in.
3. **Send for approval**. A Manager decides.

**Record goods received**

**Goods receipts** → **+ Record goods received** → choose the purchase order → enter what arrived → **Send for approval**.

You can never record more than was ordered.

**Cancel or close a purchase order**

Open the purchase order, then choose one:

- **Cancel PO**: only while nothing has been received.
- **Close PO**: when part arrived and the rest will not come.

Either way, give the reason.

---

## Analyst (Asha, Vikram)

**Record an invoice by hand**

1. **Invoices** → **+ Record an invoice**, then choose the purchase order it belongs to.
2. Copy the invoice exactly as printed: number, date, GSTIN, place of supply, each line, the GST amounts and the total.
3. Choose the **Proposed status**:
   - **Ready for approval**: everything matches.
   - **On hold**: for example, price or quantity differences, or goods not yet received.
   - **Exception**: something is wrong that needs a person to sort out.
   - **Duplicate**: the same invoice has already been recorded.
4. Give the reason, then **Send for approval**.

The system runs its own six checks before anything is recorded: three-way match, quantities, arithmetic, GST, duplicates and supplier status. It **refuses "Ready for approval"** for a duplicate, a GST failure or a blocked supplier.

**Release an invoice on hold, or move it**

Open the invoice → **Ask to change its status** → choose the new status and give a reason → **Send for approval**.

**Decide on a colleague's invoice request**

**Approvals** → open the request → read the check cards → **Approve**, or **Reject** with a note.

You can't decide on your own requests: Asha decides Vikram's and Vikram decides Asha's.

---

## Manager (Ravi, Meera)

**Decide on requests**

**Approvals** opens on *Waiting for me*. Open a request, read what is asked and the live checks, then **Approve**, or **Reject** with a note saying why.

**Approve an invoice for payment**

1. The top of **Approvals** lists *Invoices waiting for your payment approval*. Open one with **Review and decide**.
2. **Approve for payment**, or **Reject** with a note.
3. **Above ₹5,00,000 (including GST) two different Managers must approve.** After the first approval the invoice shows *Approval 1 of 2*, and that Manager can't give the second.

---

## Admin (Arjun)

**Users & API keys** in the sidebar:

- **Create account**: a new person, with their role. Their first password is shown once.
- **Reset password**: a new password, shown once.
- **Deactivate** / **Activate**: someone who leaves can no longer sign in, and their API keys stop working.
- **Make key**: a personal API key for a program working on someone's behalf (an MCP client or the agent). It is shown **once**: copy it straight away. **Revoke** stops a key immediately.

The Admin does no business work, so business records aren't visible to this role.

---

## The audit log (everyone)

**Audit log** shows everything that happened:

- every sign-in;
- every request and decision;
- every API and MCP call, with who did it and through which channel (screen, api, mcp, agent).

Phone numbers, bank accounts and similar personal details are masked. Entries can never be changed or deleted. Use the tiles (*Today*, *Decisions*, *Refusals*, *MCP calls*, *AI agent calls*, *Everything*), or search by person, record or run id.

## When something says no

| You see | It means |
|---|---|
| 🔒 *Waiting for …* | It's your own request, or not your role's decision |
| A red message after **Send for approval** | A rule failed. The message says which rule, e.g. *(PR-5.2)*. Fix the form and send again |
| *… may not …* | Your role can't do this. The message says which role can |
| You were sent back to the sign-in page | You were signed out after a period without activity. Sign in again to return to the same page |
