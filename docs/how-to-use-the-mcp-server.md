# How to use the Procure-to-Pay MCP server

The MCP server lets an AI assistant work in the Procure-to-Pay application for you: Claude Code, VS Code, Claude Desktop, or our own agent. You ask in plain words; the assistant picks the right tools.

It always works **as one person**: the person whose API key it uses. It can look things up and **ask** for changes in that person's name. It can never approve anything; approvals happen on the screens, by a person.

## 1. Get connected (once)

1. Start everything: `docker compose up` (see the [README](../README.md)).
2. Sign in at http://localhost:8000 as `arjun.nair` (Admin) → **Users & API keys** → **Make key**, for the person the assistant should act as. Copy the key (`p2p_…`): it is shown once.
3. Connect your assistant with that key. The README, part 2, has copy-and-paste setup for **Claude Code**, **VS Code** and **Claude Desktop**.
4. Check it: ask *"Who am I in Procure-to-Pay?"*. The answer gives the person's name and role, and which changes this key may ask for.

Which key to make:

| Work | Make the key for | Role |
|---|---|---|
| Invoices: look up, check, record, put on hold | `asha.rao` | Analyst |
| Suppliers, purchase orders, goods receipts | `neha.kulkarni` | Procurement |
| Looking at everything, no changes needed | `ravi.shah` | Manager (a key still cannot approve) |

## 2. Things to ask

**Looking things up** (any of the three keys):

- *"Which invoices are on hold, and why?"*
- *"Show purchase order PO-1006: what was ordered, received and invoiced so far?"*
- *"Which invoices are overdue or due this week?"*
- *"What is Ironclad's contract price for BLT-M8-100?"* The answer quotes `contract-ironclad.pdf §3.1`.
- *"What does the AP policy say about price differences?"* The answer quotes `ap-policy.pdf §AP-4.1`.
- *"What is waiting in the approvals queue?"*

**Checking an invoice before recording it** (nothing is saved):

- *"Check this invoice against its PO and goods receipt"*, then give the invoice details. The answer lists the six checks (three-way match, quantities, arithmetic, GST, duplicates, supplier status), each with its policy reference, plus the status the policy demands.
- *"Has this invoice been recorded before?"*

**Asking for changes** (each one becomes a **pending request**):

- Analyst key: *"Record this invoice as on hold, because the goods have not arrived yet."* / *"Release invoice 33 from hold: the goods arrived today."*
- Procurement key: *"Ask for a purchase order to Ironclad for 10 boxes of BLT-M8-100."* / *"Record that PO-1006's remaining nuts arrived."*

After asking for a change, open **Approvals** on the screens. The request is there, marked as coming through MCP, and a different person must approve it.

## 3. What the answers mean

| The answer starts with | Meaning | What to do |
|---|---|---|
| (normal data) | It worked | — |
| `REFUSED:` | This person's role may not do that, or approvals are not possible here | Use a key for the right role, or do it on the screens |
| `ERROR:` | A business rule failed (the message names the rule, e.g. `§PR-5.2`), a record does not exist, or the application is not running | Correct the request, or start the application |

Every call, including refused ones, is written to the **Audit log** with channel `mcp` and the assistant's name. To see them, sign in and open **Audit log** → **MCP calls**.

## 4. When it doesn't work

| Problem | Fix |
|---|---|
| Every answer is `REFUSED: A valid API key is needed` | The key is missing, mistyped or revoked. Make a new one and connect again |
| The assistant cannot reach the server at all | Is `docker compose up` running? Check that http://localhost:8100/health shows `"status": "ok"` |
| `ERROR: The Procure-to-Pay system could not be reached` | The MCP server is running but the application is not. Start everything with `docker compose up` |
| HTTP 421 *Invalid Host header* | You used an address other than `localhost`. Add it to `PROCURE_TO_PAY_MCP_ALLOWED_HOSTS` in `.env` and restart |
| Claude Desktop shows no tools | `docker compose up` must already be running (Claude Desktop joins its `procure-to-pay_default` network). Restart Claude Desktop after editing its settings |
| The assistant says it approved something | It cannot. Check **Approvals**: the item is still pending until a person decides |

## 5. Good habits

- **One key per person, per purpose.** Revoke a key (**Users & API keys** → **Revoke**) as soon as it is no longer needed.
- **Keep keys out of files that go into git.** Keep them in your assistant's settings or an environment variable.
- **Read the request before you approve it.** The assistant shows its reasons and rule references, but the decision is yours.
