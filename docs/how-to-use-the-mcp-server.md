# How to use the Procure-to-Pay MCP server

The MCP server lets an AI assistant work in the Procure-to-Pay system: Claude Code, VS Code, Claude Desktop, or our own agent. You ask in plain words, and the assistant picks the right tools.

It always works **as one person**: the one named in `X-Acting-As`. It can look things up and **ask** for changes in that person's name. It can never approve anything. Approvals happen on the agent page (http://localhost:8200 → **Approvals**), by the Manager.

## 1. Get connected (once)

1. Start everything: `docker compose up` (see the [README](../README.md)). Your `.env` must have `PROCURE_TO_PAY_MCP_KEY` set.
2. Put that key in an environment variable for your assistant, never in a file you commit:
   `export PROCURE_TO_PAY_MCP_KEY=...`
3. Connect your assistant with the key and the person it should act for (`X-Acting-As`). The README, part 2, has copy-and-paste setup for **Claude Code**, **VS Code** and **Claude Desktop**.
4. Check it: ask *"Which suppliers are blocked in Procure-to-Pay?"*. You should get Narmada Lubricants (SUP-007) and Ganga Industrial Chemicals (SUP-014).

Who to act as:

| Work | `X-Acting-As` | Person, role |
|---|---|---|
| Suppliers, purchase orders, goods receipts | `EMP-101` (or `EMP-105`) | Neha Kulkarni (or Arvind Menon), Procurement |
| Invoices: look up, record, put on hold, release | `EMP-102` (or `EMP-103`, `EMP-106`) | Asha Rao (or Vikram Joshi, Farah Khan), Analyst |
| Looking at everything, no changes | `EMP-104` | Ravi Shah, Manager. Through MCP even the Manager cannot approve, and the Manager does not ask for changes. |

## 2. Things to ask

**Looking things up** (any person):

- *"Which invoices are on hold, and why?"*
- *"Show purchase order PO-1006: what was ordered, received and invoiced so far?"*
- *"What is Ironclad's contract price for BLT-M8-100?"* The answer quotes `contract-ironclad.pdf §3.1`.
- *"What does the AP policy say about price differences?"* The answer quotes `ap-policy.pdf §AP-4.1`.
- *"Has invoice BOS-INV-2041 from Brightline been recorded before?"* (`find_duplicate_invoices`)
- *"What is waiting in the approvals queue?"*

**Asking for changes** (each one becomes a **pending request**):

- As an Analyst: *"Record this invoice as on hold, because the goods have not arrived yet."* / *"Release invoice GFP-INV-3301 from hold: the goods arrived today."*
- As Procurement: *"Ask for a purchase order to Ironclad for 10 boxes of BLT-M8-100."* / *"Record that PO-1006's remaining nuts arrived."* / *"Block supplier SUP-005: their GST registration was cancelled."*

After asking for a change, open **Approvals** on the agent page. The request is there, marked as coming through MCP with your assistant's name, and the Manager decides it.

## 3. What the answers mean

| The answer starts with | Meaning | What to do |
|---|---|---|
| (normal data) | It worked | — |
| `REFUSED:` | The key is wrong, the person is unknown, or this person's role may not do that | Check the key, or act as the right person (see the table in step 1) |
| `ERROR:` | A business rule failed (the message names the rule, e.g. `ap-policy.pdf §AP-7.8`), a record does not exist, or the system is not running | Correct the request, or start the system |

Every call, including refused ones, is written to the audit log with channel `mcp` and the assistant's name. A request you make shows on the agent page: log in as `ravi.shah` and open **Approvals**; a request about an invoice also appears in that invoice's **case history** (*"Sent for approval by Analyst A••• R••• (EMP-102) through Claude Code"*).

## 4. When it doesn't work

| Problem | Fix |
|---|---|
| Every answer is `REFUSED: Send the MCP server's or the agent page's key…` | The key is missing or mistyped. Copy it again from `.env` and reconnect. |
| `REFUSED: Say who you are acting as…` or `…no person with the employee code…` | Add the header `X-Acting-As: EMP-102` (or another code from step 1) |
| `REFUSED: … only Procurement may …` (or `only Analyst`) | This person's role may not ask for that. Connect again as the right person. |
| `REFUSED: Only the agent page may do this…` | Approving, rejecting and reading the audit log are for the agent page only |
| The assistant cannot reach the server at all | Is `docker compose up` running? Check that http://localhost:8100/health shows `"status": "ok"` |
| `ERROR: The Procure-to-Pay system could not be reached` | The MCP server is running but the system is not. Start everything with `docker compose up` |
| HTTP 421 *Invalid Host header* | You used an address other than `localhost`. Add it to `PROCURE_TO_PAY_MCP_ALLOWED_HOSTS` in `.env` and restart |
| Claude Desktop shows no tools | `docker compose up` must already be running (Claude Desktop joins its `procure-to-pay_default` network). Restart Claude Desktop after editing its settings |
| The assistant says it approved something | It cannot. Check **Approvals** on the agent page: the item is still pending until the Manager decides |

## 5. Good habits

- **Treat the MCP key like a password.** Keep it in your assistant's settings or an environment variable. To retire it, put a new random value in `.env` and run `docker compose up -d`; every client then needs the new one.
- **Act as the person whose work it is.** The audit log shows who asked, through which assistant.
- **Read the request before you approve it.** The assistant shows its reasons and rule references, but the decision is the Manager's.
