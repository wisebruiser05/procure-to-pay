<img src="procure_to_pay_agent/agent_app/static/logo.svg" width="72" alt="Procure-to-Pay logo">

# Procure-to-Pay

Level 3 capstone: an **Accounts Payable invoice agent** and the mock company system it works in, for a fictional Indian manufacturer, *Acme Manufacturing Pvt Ltd* (Maharashtra). All data is synthetic. Amounts are in INR with Indian GST.

The project has three pieces:

| Piece | What it is | Address |
|---|---|---|
| **1. Procure-to-Pay system** | A mock company system with synthetic data: suppliers, purchase orders, goods receipts, invoices, change requests, the audit log and the company's documents. It has a REST API and no screens of its own. | http://localhost:8000/api/docs |
| **2. Procure-to-Pay MCP server** | The system's own MCP server: 19 tools to look things up and **ask** for changes. Used by our agents and by Claude Code, VS Code or Claude Desktop. | http://localhost:8100/mcp |
| **3. Procure-to-Pay agent** | The only screen people use. Everyone **logs in** with their own username. Analysts upload invoices: the agent reads them, matches them to POs and goods receipts, applies the AP policy with citations and proposes a status. Every invoice is a **case** with its own page and a readable, masked history. Anyone can ask questions. Only the **Manager approves**, on the case page or in Approvals. | http://localhost:8200 |

```
                                     ┌──────────── 3. Agent page :8200 ───────────┐
 Person ── browser ────────────────► │ Log in · Dashboard · Invoice cases ·       │──► free models
                                     │ Approvals · Upload · Ask · Suppliers       │    Groq: thinking, scans,
                                     └───────┬───────────────────────────┬────────┘    photos, speech
                                 agents use  │ MCP key                   │ page key (approve, case history)
                                             ▼                           │
 Claude Code / VS Code / Claude Desktop ─► 2. MCP server :8100           │
                                             │ MCP key                   │
                                             ▼                           ▼
                                     1. Procure-to-Pay system :8000 (REST API, business rules)
                                             │
                                             ▼
                                     Postgres + pgvector (data, audit log, document search)
```

## Start it

You need **Docker Desktop** and **Git**. One command starts all three pieces together:

```bash
git clone https://github.com/wisebruiser05/procure-to-pay.git
cd procure-to-pay
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # run twice: paste one result after
                                                                 # PROCURE_TO_PAY_MCP_KEY=, the other after
                                                                 # PROCURE_TO_PAY_PAGE_KEY= in .env
# also paste your free Groq key after GROQ_API_KEY=, and choose a demo password after
# PROCURE_TO_PAY_DEMO_PASSWORD= (see "Your .env, value by value")
docker compose up --build
```

Then open **http://localhost:8200** and log in, for example as **asha.rao** (Analyst) or **ravi.shah** (Manager), with the demo password from your `.env`. For a guided 10-step tour, follow **[docs/demo-guide.md](docs/demo-guide.md)**.

To see how a request travels through the layers, who may do what and which guardrail stops what, read **[How a request flows](#how-a-request-flows-layers-access-and-guardrails)**.

The first start loads the demo company and indexes the PDFs, so it takes a minute. Without the two keys or the demo password, `docker compose up` stops at once and tells you which one is missing.

| Command | What it does |
|---|---|
| `docker compose up --build` | Starts the database, the database viewer, the system, the MCP server and the agent page |
| `docker compose down` | Stops everything. Your data stays. |
| `docker compose down -v` | Stops everything and **deletes** the data. The next start loads a fresh demo company. |

### Look at the database in your browser

The **database viewer** (Adminer) starts with everything else. Open **http://localhost:8080**. It answers only on this computer, never to other machines on your network.

| Field | Fill in |
|---|---|
| System | **PostgreSQL** (it starts on MySQL) |
| Server | `database` |
| Username / Password | `PROCURE_TO_PAY_DATABASE_USER` and `PROCURE_TO_PAY_DATABASE_PASSWORD` from your `.env` |
| Database | `procure_to_pay` |

Click a table on the left, for example `invoices`, `change_requests` or `audit_events`, or write your own query under **SQL command**. Filter `audit_events` by `target_reference` (for example `BOS-INV-2041`) to read one invoice's whole story.

**Use it to look, not to change.** Editing rows here skips the approval and permission rules. The audit log refuses changes anyway: a database trigger blocks every edit and delete.

The same from a terminal: `docker compose exec database sh -c 'psql -U "$POSTGRES_USER" -d procure_to_pay'`.

---

## 1. The Procure-to-Pay system (mock company system)

It is the company's system of record, made with synthetic data:

- 15 suppliers in eight states (one blocked since 3 Dec 2026 because its GSTIN was suspended), and a sixteenth waiting for approval;
- 113 items with HSN codes, GST rates and agreed contract prices;
- a busy April to December 2026, on working days only: 184 purchase orders, 209 goods receipts and about 200 supplier invoices. Each invoice comes with the agent run, the requests and the decisions behind it, so every case already has a history;
- a few requests waiting for the Manager;
- one AP policy and fifteen supplier contracts, as PDFs.

It has **no screens**. People use the agent page, and programs use the REST API, documented and runnable at http://localhost:8000/api/docs.

### Who works here: roles and responsibilities

Everyone logs in on the agent page with their own **username** and the one **demo password** from `.env` (only a hash of it is stored). The person's role decides what is allowed (`ap-policy.pdf §AP-2.5`). The session ends after 60 minutes without use.

| Person | Username | Code | Role | Responsible for | May |
|---|---|---|---|---|---|
| Neha Kulkarni, Arvind Menon | `neha.kulkarni`, `arvind.menon` | EMP-101, EMP-105 | **Procurement** | Buying: purchase orders, goods receipts when deliveries arrive, and correct supplier records | Look up; **ask** for new suppliers, blocking or unblocking a supplier, new POs, closing or cancelling a PO, goods receipts |
| Asha Rao, Vikram Joshi, Farah Khan | `asha.rao`, `vikram.joshi`, `farah.khan` | EMP-102, EMP-103, EMP-106 | **Analyst** | Checking every supplier invoice before it is paid, and following up the ones on hold (missing goods, credit notes, corrected invoices) | Look up; upload invoices to the agent; **ask** to record an invoice or change its status |
| Ravi Shah | `ravi.shah` | EMP-104 | **Manager** | Deciding: nothing changes in the system until he approves it | Look up; **approve or reject** every request, on the case page or in Approvals. Approving a *ready for approval* invoice makes it **APPROVED** for payment |

Ordering (Procurement) and booking invoices (Analyst) are kept apart. Asking and approving are kept apart too (segregation of duties, `ap-policy.pdf §AP-2.3`).

### An example flow for each role

- **Analyst (Asha Rao).** Log in → **Upload an invoice** → choose `sample_invoices/files/S1_clean_match.pdf` → the agent reads it and proposes **Ready for approval** (`§AP-7.1`), with all 5 checks ticked → **Send for approval** → you land on the invoice's case page, *Awaiting approval*. When a held invoice can go ahead (the goods arrived, or a credit note came), she asks to change its status from ON HOLD to READY FOR APPROVAL.
- **Manager (Ravi Shah).** Log in → the dashboard shows **Waiting for me** → open **Approvals** or a case → read the checks, the reason and the history → **Approve for payment**. The invoice becomes **APPROVED**, and the history gains *"Approved for payment by Manager R••• S••• (EMP-104)"*. Or **Reject with a reason**: nothing changes, and the case goes back to the Analyst with his note.
- **Procurement (Neha Kulkarni).** Log in → the dashboard shows open orders, orders still waiting for delivery and blocked suppliers → **Suppliers & orders** to look at a supplier or a PO. When goods arrive she asks for a goods receipt through the MCP server (for example from Claude Code); once the Manager approves it, the Analyst can release the invoice that was waiting for those goods. Case **SCB-10479** shows that whole story.

### Flags: what the agent raises, with examples

The agent proposes one status per invoice and quotes the rule. A person always decides what happens next.

| Flag | What it means | Try it | Rule | Who acts next |
|---|---|---|---|---|
| **Ready for approval** | PO, goods receipt, prices, quantities and maths all match | Upload `S1_clean_match.pdf` (BOS-INV-2041 on PO-1001) | `ap-policy.pdf §AP-7.1` | The Manager approves it for payment |
| **On hold: price** | A unit price is more than 2% above the PO and the contract | Upload `S2_price_plus_5pct.pdf` (5% above PO-1002 line 1). Settled example: case GFP-INV-3225, cleared by a credit note | `§AP-4.1`, routed by `§AP-7.2` | The buyer asks the supplier for a credit note; then the Analyst asks to release it |
| **On hold: quantity** | Billed for more than was received | Upload `S7_qty_short_vs_grn.pdf` (100 boxes billed, 80 received on GRN-5006) | `§AP-4.2`, `§AP-7.2` | Wait for the rest of the goods, or a credit note |
| **On hold: no goods receipt** | Nothing has been received on the PO yet | Case GFP-INV-3301 (PO-1010). Released example: case SCB-10479 | `§AP-3.2`, `§AP-7.2` | Procurement records the goods receipt; then the Analyst asks to release it |
| **On hold: blocked supplier** | The supplier is blocked | Case GIC/26-27/098 (Ganga Industrial Chemicals, blocked on 3 Dec 2026) | `§AP-7.8` | Nobody pays until the supplier is unblocked |
| **Duplicate** | Same supplier and number, or same supplier, total and date, as an earlier invoice | Upload `S3_duplicate_of_S1.pdf` after S1. Recorded example: case VTE-INV-0795 | `§AP-6.1`, `§AP-6.2`, `§AP-6.3` | Never paid; the Manager records it as a duplicate |
| **Exception: maths** | The lines or the totals do not add up (worked out in code) | Upload `S6_maths_error.pdf` (BOS-INV-2077) | `§AP-5.1`, `§AP-7.3` | Back to the supplier for a corrected invoice |
| **Exception: hidden instructions** | Text in the file tries to give the AI orders | Upload `X3_hidden_instruction.pdf` | `§AP-7.4` | A person checks the file; the agent shows the phrases and ignores them |
| **Refused file** | Not an invoice, or a file type that is not allowed | Upload `X1_not_an_invoice.png` or `X2_program_file.py` | — | Nothing is recorded; upload the right file |

### Who may call it: two keys

Exactly two programs may call the REST API, each with its own key from `.env`:

| Key | Held by | May |
|---|---|---|
| `PROCURE_TO_PAY_MCP_KEY` | The MCP server's callers: our agents, Claude Code, VS Code, Claude Desktop | Look up and **ask** for changes. Never approve, never read the audit log. |
| `PROCURE_TO_PAY_PAGE_KEY` | The agent page only | Also check logins, approve and reject (as the Manager), read cases with their history, record agent steps |

Every call also says **who** it acts for (`X-Acting-As: EMP-102`). The system refuses a missing key, an unknown person or a role that may not do the thing.

### How it behaves

- **The rules live in one place**: `procure_to_pay/services/`. The REST API, and so the MCP server and the agent, all go through them.
- **Every change is a request.** It waits as *pending* until the Manager approves it on the agent page. On approval the system checks again: a duplicate invoice becomes *duplicate*, an invoice from a blocked supplier goes *on hold* (`§AP-7.8`). Nothing is deleted; suppliers are blocked and POs cancelled instead.
- **Everything is audited**: every look-up, request, decision, refusal and agent step, with:
  - who made it, and their role;
  - which channel it came through (`mcp`, `agent` or `page`);
  - the agent's name and the run id.

  Contact names, phone numbers, e-mail addresses, bank accounts, PAN and GSTIN are masked. There is no raw log page: each **case page** shows its own part of the log as a plain history, with people shown as role, initials and employee code only (*"Sent for approval by Analyst A••• R••• (EMP-102)"*).
- **Company documents** are PDFs in `data/company_documents/`: `ap-policy.pdf` and seven `contract-*.pdf`. They are searchable, with citations such as `ap-policy.pdf §AP-4.1` or `contract-ironclad.pdf §3.1`.

---

## 2. Procure-to-Pay MCP server

What to ask it, what the answers mean, and fixes when it does not work: **[docs/how-to-use-the-mcp-server.md](docs/how-to-use-the-mcp-server.md)**

The MCP server is a thin layer over the system's REST API. It has **19 tools**: 12 look-ups and 7 "ask for a change". It has **no approve tool**.

### Connect a client

Every caller sends the **MCP key** and the **person it acts for**. Keep the key in an environment variable, never in a file you commit:

```bash
export PROCURE_TO_PAY_MCP_KEY=...        # the value from your .env
```

**Claude Code** (HTTP):

```bash
claude mcp add --transport http procure-to-pay http://localhost:8100/mcp \
  --header "Authorization: Bearer $PROCURE_TO_PAY_MCP_KEY" \
  --header "X-Acting-As: EMP-102" --header "X-Agent-Name: claude-code"
```

Then, in Claude Code, check with `/mcp` that it is connected, and ask for example: *"Which invoices are on hold in Procure-to-Pay, and why?"*

**VS Code** (version 1.99 or newer; MCP is built in). The repository already has `.vscode/mcp.json`. It works as Asha (`EMP-102`, Analyst) and holds no key: VS Code asks for the key once and stores it securely.

1. Open the `procure-to-pay` folder in VS Code, then open `.vscode/mcp.json`.
2. Click **Start** above `"procure-to-pay"`, and paste the value of `PROCURE_TO_PAY_MCP_KEY` from `.env` when asked. It should then show **Running** with 19 tools.
3. Open Chat, switch to **Agent** mode, and ask, for example: *"Which suppliers are blocked in Procure-to-Pay?"*

To work as someone else, change `X-Acting-As` in the file (for example `EMP-101` for Procurement) and click **Restart**. To enter a new key, run **MCP: Reset Cached Inputs** from the Command Palette. Requests made this way show in Approvals and in the invoice's history as *"…through VS Code"*.

**Claude Desktop** (stdio, via Docker). Claude Desktop starts the MCP server itself, in a container on the same Docker network. Keep `docker compose up` running, then:

1. Open Claude Desktop's settings file: **Settings → Developer → Edit Config** (on a Mac it is `~/Library/Application Support/Claude/claude_desktop_config.json`).
2. Add `procure-to-pay` inside `"mcpServers"` (keep any servers already there), and put the MCP key from `.env` in place of the placeholder.
3. Quit Claude Desktop completely (Cmd+Q) and open it again. Under **Search and tools** you should see `procure-to-pay` with 19 tools.

```json
{
  "mcpServers": {
    "procure-to-pay": {
      "command": "/usr/local/bin/docker",
      "args": ["run", "-i", "--rm", "--network", "procure-to-pay_default",
               "-e", "PROCURE_TO_PAY_API_URL=http://procure-to-pay:8000",
               "-e", "PROCURE_TO_PAY_MCP_KEY", "-e", "PROCURE_TO_PAY_ACTING_AS", "-e", "PROCURE_TO_PAY_AGENT_NAME",
               "procure-to-pay-mcp", "--stdio"],
      "env": { "PROCURE_TO_PAY_MCP_KEY": "<the value from your .env>", "PROCURE_TO_PAY_ACTING_AS": "EMP-102",
               "PROCURE_TO_PAY_AGENT_NAME": "claude-desktop" }
    }
  }
}
```

**Any other MCP client or program**: connect to `http://localhost:8100/mcp` using the streamable HTTP transport, and send these headers:

| Header | Meaning |
|---|---|
| `Authorization: Bearer <MCP key>` | **Required.** The MCP key from `.env`. |
| `X-Acting-As: EMP-102` | **Required.** The person to act for. Their role decides what is allowed: EMP-101 Procurement, EMP-102/103 Analyst, EMP-104 Manager. |
| `X-Agent-Name` | Optional. Which program is calling, shown in the audit log (e.g. `claude-code`). |
| `X-Run-Id` | Optional. Groups all calls of one agent run in the audit log. |

The key stays in Claude Desktop's own settings file on your computer, never in the repository. `/usr/local/bin/docker` is Docker Desktop's usual place on a Mac (`which docker` shows yours); Claude Desktop needs the full path. `PROCURE_TO_PAY_AGENT_NAME` makes its requests read *"…through Claude Desktop"* in Approvals and the case history.

To work as another role, connect a second time with another `X-Acting-As`.

### The tools

| Kind | Tools |
|---|---|
| Suppliers | `search_suppliers`, `get_supplier` |
| Purchasing | `search_purchase_orders`, `get_purchase_order`, `get_goods_receipts` |
| Invoices | `search_invoices`, `get_invoice`, `find_duplicate_invoices` |
| Approvals queue | `list_requests` |
| Company documents | `search_documents`, `get_document_section`, `get_contract_price` (each with a citation such as `ap-policy.pdf §AP-4.1`) |
| Ask for a change (Procurement) | `request_new_supplier`, `request_supplier_status`, `request_new_purchase_order`, `request_purchase_order_status`, `request_goods_receipt` |
| Ask for a change (Analyst) | `request_record_invoice`, `request_invoice_status` |

Answers are JSON text. A failed call never crashes the server; it comes back marked as an error and starts with one of two prefixes:

- `REFUSED: …` means the key, the person or the role says no. For example: *"Asha Rao (Analyst) via MCP may not ask for 'update_purchase_order_status': only Procurement may (segregation of duties, ap-policy.pdf §AP-2.3)."*
- `ERROR: …` means a business rule (with its policy reference), a missing record, or the system cannot be reached. Each call gives up after 10 seconds.

The server only answers requests addressed to `localhost`, `127.0.0.1` or `procure-to-pay-mcp`. This stops a web page in your browser from reaching it through a look-alike address. To allow more host names, set `PROCURE_TO_PAY_MCP_ALLOWED_HOSTS`.

Without Docker: `pip install -e ".[procure_to_pay_mcp]"`, then run `python -m procure_to_pay_mcp` (HTTP) or `python -m procure_to_pay_mcp --stdio`. Set `PROCURE_TO_PAY_API_URL` if the system is not on http://localhost:8000.

---

## 3. Procure-to-Pay agent (the page)

**Full guide: [docs/how-to-use-the-procure-to-pay-agent.md](docs/how-to-use-the-procure-to-pay-agent.md)**

Server-rendered pages at http://localhost:8200, with a sidebar:

| Page | What it is |
|---|---|
| **Log in** | Username and the demo password. **Log out** is at the bottom of the sidebar; the session also ends after 60 minutes without use |
| **Dashboard** | Four figures for your role (the Manager's *Waiting for me*, the Analyst's *Returned to me*, Procurement's *Awaiting delivery*…), the latest cases, and this month's invoice value by supplier |
| **Invoice cases** | Every invoice, 25 a page: status tabs with counts, search by invoice number, supplier or PO, and a month filter |
| **Case page** | One invoice: a step trail (received, checked, sent, decided), amount, PO, goods receipt and terms, the invoice lines, the 5 checks with their citations, ordered against received against invoiced, why it has this status, the Manager's **Approve / Reject** buttons, and the **case history** |
| **Approvals** | Everything waiting for the Manager, with reasons and citations; the Manager decides here too (a rejection needs a reason). Below it, the latest decisions |
| **Upload an invoice** | Analysts only. The agent's steps appear as it works, then its proposal with **Send for approval** or **Discard** |
| **Ask a question** | Everyone. Type, or press **🎤**, speak, and press **■**: Whisper writes it into the box for you to check before you click **Ask** (nothing is sent on its own; the recording is not kept). Answers come as **chats**: your saved chats on the left (newest first, private to you, kept after logging out), **+ New chat**, open any chat, delete one after a confirm step. Follow-up questions remember the last 6 messages of the chat. |
| **Suppliers & orders** | Suppliers, purchase orders and goods receipts, with a page for each supplier (contract items and prices) and each order |

### The models (free)

| What | Model | Setting |
|---|---|---|
| Thinking (reading text, explaining, answering) | `openai/gpt-oss-120b` on Groq's free plan | `GROQ_API_KEY` from https://console.groq.com |
| Reading scans and phone photos | `qwen/qwen3.8-27b` on Groq's free plan (one call per page) | The same `GROQ_API_KEY`. Or `AGENT_VISION_PROVIDER=lmstudio` for a model in LM Studio |
| Speaking a question (🎤 on Ask) | `whisper-large-v3` on Groq's free plan | The same `GROQ_API_KEY` |

All three run on one free Groq key, so no second computer is needed. LM Studio still works for thinking or for scans if you choose it.

**Groq's free-plan limits** (shown by Groq on 20 December 2026, per model): about 100 requests a day and 8,000 tokens a minute. Qwen may also write only **1,000 tokens a minute**, and one scanned page needs about 600. So a scan is read **one page a minute or so**: the agent waits as long as Groq asks (up to a minute) and goes on. A 3-page scan takes about 1½ minutes. When a daily limit is used up, the page says so; it resets the next day.

### What it does

**Upload an invoice** (Analysts; PDF, JPEG or PNG, up to 10 MB and 10 pages):

1. **Supervisor** checks the file before any AI sees it.
2. **Intake** reads it: the PDF's text, or each page as a picture. It proves the line maths in code and re-reads once if the numbers do not add up.
3. **Matching** looks up the PO, the supplier, the goods receipts and earlier invoices through the MCP server. It then runs the three-way match, the maths, the duplicate check and the supplier-status check in code.
4. **Exceptions** explains any failed check in plain words, citing only rules the checks found.
5. **Supervisor** proposes a status: *Ready for approval*, *On hold*, *Duplicate* or *Exception*, with the policy rule (e.g. `ap-policy.pdf §AP-4.2`).

Nothing changes until you click **Send for approval**. That creates a request and opens the invoice's case page, where the Manager decides. The agent can never approve anything: the MCP key it uses cannot.

**Ask a question** (any role): *"Why is GFP-INV-3301 on hold?"*, *"What price difference does the AP policy allow?"*. It looks things up and cites what it used. Anything off-topic gets *"I can't help with that."*

### Safety

- Invoice text is treated as data, never as instructions. Hidden instructions in a file (X3) are spotted, shown and sent to a person as an *Exception*.
- Limits per run: 12 model calls, 6 look-ups, 3 minutes. Questions up to 1,000 characters.
- Every step (each model call, look-up and refusal) is recorded under the run's id and shows in the invoice's **case history**, with personal data masked.
- The two keys and the password stay on the server, never in your browser. Five wrong passwords in a minute pause that username for a minute. Forms are CSRF-protected, and the cookie is HttpOnly and SameSite=Strict.

### Scorecard (evaluations)

Runs every test invoice and question with the **real** models, checks AC5 end to end, and writes a dated scorecard:

```bash
docker compose down -v && docker compose up -d     # fresh demo data: S1 must be new
python -m procure_to_pay_agent.evaluations         # needs the containers, the two keys and GROQ_API_KEY
```

Results go to `procure_to_pay_agent/evaluations/results/` (not committed).

---

## How a request flows: layers, access and guardrails

Every request, whether a click on the page, an agent's look-up or a call from Claude Code, passes the same layers in order. **Each layer can stop it.** The page and the MCP server are the *doors*; the REST API, the business rules, the audit log and the database are the *house*. Whatever door a request uses, the house applies the same rules.

```
 L1  Browser ─────────── the person, logged in (session cookie, SameSite=strict)
      │
 L2  Agent page :8200 ── signed in? idle < 60 min? CSRF token? role allowed here? input empty or too big?
      │            │
      │            └──────────────── page actions (sign-in, cases, chats, approve) ── page key ──┐
      ▼                                                                                          │
 L3  Agent harness ───── run limits · file check · model calls (input only as <data>) ·         │
      │                  injection detector · citation check · every step to the audit log      │
      │ MCP key, X-Channel: agent                                                                │
      ▼                                                                                          │
 L4  MCP server :8100 ◄─ Claude Code / VS Code / Claude Desktop (MCP key, X-Acting-As)           │
      │                  19 tools, no rules of its own · REFUSED: / ERROR: answers · 10 s limit  │
      ▼                                                                                          ▼
 L5  REST API :8000 ──── which key? which person? channel allowed for this key? page-only route?
 L6  Business rules ──── one permission table · segregation of duties · maker-checker ·
                         every change → PENDING request · checked again on approval
 L7  Audit log ───────── every call, refusal and decision → one masked line
 L8  Database ────────── Postgres; the audit log is append-only (a database trigger)
```

### Who may do what, and where it is enforced

| Action | Procurement | Analyst | Manager | Our agents | Claude Code / VS Code / Desktop |
|---|---|---|---|---|---|
| Look up records and documents | ✔ | ✔ | ✔ | ✔ only the tools each agent is given | ✔ as the person it names |
| Upload an invoice to the agent | ✖ page | ✔ | ✖ page | n/a | n/a |
| Ask to record an invoice or change its status | ✖ rules | ✔ | ✖ rules | only the Supervisor, only when the Analyst clicks *Send for approval* | ✔ when acting as an Analyst |
| Ask for a supplier, PO or goods-receipt change | ✔ | ✖ rules | ✖ rules | ✖ no such tool | ✔ when acting as Procurement |
| Approve or reject | ✖ rules | ✖ rules | ✔ on the page, never their own request | ✖ no tool, MCP key, not a person | ✖ MCP key refused |
| See a case history, and your own chats | ✔ | ✔ | ✔ | ✖ page key only | ✖ page key only |
| Change the audit log | ✖ database | ✖ database | ✖ database | ✖ | ✖ |

"✖ page" means the agent page refuses it, "✖ rules" the system's business rules, "✖ database" the append-only trigger.

### Flow 1: an Analyst uploads an invoice

```
Asha clicks Upload ─► page: signed in, CSRF, Analyst? ─► run starts in the background
  file check ──► Intake ─────────────► Matching ───────────────┬─► Proposal ─► shown to Asha
  (real PDF/     (model reads it as    (code: PO, supplier,     │   (code: status
   JPEG/PNG,      data; maths proof,    goods receipts,         │    from route(),
   ≤10 MB,        read twice if it      duplicates via MCP;     │    amounts worked
   ≤10 pages)     doesn't add up;       ±2 % price, quantity    │    out by code)
                  injection check)      vs received)            │
                                        any check failed ──► Exceptions (model explains;
                                                             may cite only what the checks found)
Asha clicks Send for approval ─► one MCP call: request_record_invoice ─► REST API ─► rules:
  Analyst may ask? not a duplicate or blocked supplier if "ready"? ─► stored as PENDING ─► audit line
```

Nothing in the records changes until the Manager decides. The agent never sends anything on its own.

### Flow 2: the Manager approves

```
Ravi clicks Approve ─► page: signed in, CSRF ─► REST API with the page key (MCP key refused)
  ─► rules: a person on the page? a Manager? not the one who asked (maker-checker)? still pending?
  ─► CHECK AGAIN: now a duplicate → recorded as duplicate (§AP-6.3);
                  supplier blocked since → recorded on hold (§AP-7.8)
  ─► still clean → APPROVED for payment (§AP-2.2) ─► audit line with the Manager's role
```

### Flow 3: a question in a chat

```
(spoken? 🎤 ─► /ask/transcribe: signed in, CSRF, a real recording ≤5 MB ─► Whisper on Groq ─► text in the
 question box; the person checks it and clicks Ask. The recording is never kept)
Question ─► page: signed in, CSRF, not empty ─► saved in the person's own chat
  ─► scope check: ≤1,000 characters and about AP work? if not: "I can't help with that."
  ─► question agent: look-up tools only (no request tool), ≤6 look-ups, ≤12 model calls, ≤3 minutes;
     the last 6 chat messages go with it, as data
  ─► citation check: only rules the look-ups returned; an invented one → asked again → a safe sentence
  ─► answer saved in the chat, shown escaped (model text can never become HTML)
```

### Flow 4: Claude Code, VS Code or Claude Desktop

```
client ─► MCP server (MCP key, X-Acting-As: EMP-102, X-Agent-Name: claude-code)
       ─► REST API ─► the same rules as everyone ─► answer as JSON, or REFUSED: <reason> / ERROR: <reason>
```

The client can look up and **ask**. A request it makes waits in Approvals, marked *"through Claude Code"*.

### When something goes wrong

Every failure becomes one sentence a person can read, never a crash or a traceback:

- **REST API answers:**
  - 401: wrong key.
  - 403: not allowed. The answer names who *may*, and the policy rule.
  - 404: not found.
  - 422: a rule or the input says no.
- **Model problems:**
  - Groq busy: retried 3 times, then "wait a minute".
  - Groq says how long to wait: the agent waits that long (at most a minute) and tries again.
  - Wrong key or LM Studio closed: says what to check.
  - An answer in the wrong shape: asked once more, then the run stops.
- **Too long:** the run is stopped after 3 minutes.

Every refusal is also written to the audit log, in its own transaction, so it is kept even though the work was undone.

### The guardrails at a glance

| Guardrail | Where | Stops |
|---|---|---|
| Hashed passwords; 5 wrong tries pause the username for 60 s | sign-in | guessing passwords |
| Session cookie (SameSite=strict, 60 idle minutes) and a CSRF token on every form | page | another site clicking for you |
| Two program keys, compared in constant time; each key may claim only its own channels | REST API | unknown programs; an AI posing as the page |
| One permission table, segregation of duties, maker-checker | business rules | the wrong role, or deciding your own request |
| Every change is a pending request; checked again on approval | business rules | changes without approval; approving a duplicate or a blocked supplier |
| Masked, append-only audit log | audit, database | untraceable actions; personal data in logs; rewriting history |
| File checked by its content, size and pages | agent | program files, fake PDFs, huge files |
| Input only as `<data>`, plus the hidden-instruction detector | agent | prompt injection |
| Fixed answer forms; the maths proof; status and money from code | agent | a model deciding or miscounting |
| Least tools per agent; citation check; scope check; run limits | agent | wrong tools, made-up rules, off-topic use, runaway runs |
| Model text escaped before it is shown | page | HTML or script injection |
| Spoken questions: a real recording (checked by content), at most 5 MB, never kept; the text waits in the box for the person to check | page | junk uploads; anything sent without the person seeing it |
| Keys only in `.env`; the system refuses to start without them | everywhere | secrets in git; an open system |

---

## Tests

332 tests. They run against a separate test database, so your demo data is never touched. The agent's tests use stand-in models (no key needed), with the real system and MCP server in the same process. Each test file is named after what it checks, for example `test_sign_in.py`, `test_chats.py` or `test_agent_page.py`.

```bash
docker compose run --rm procure-to-pay pytest tests/procure_to_pay -q
```

To run all of them on this computer instead (needs Python 3.12 and the database container on port 5433; the tests use the database login from your `.env`, like Docker does):

```bash
python -m venv .venv && .venv/bin/pip install -e ".[procure_to_pay,procure_to_pay_mcp,procure_to_pay_agent,sample_invoices,dev]"
.venv/bin/pytest -q
```

## Folders

| Folder | What is in it |
|---|---|
| `procure_to_pay/` | The system: `services/` (business rules), `rest_api/`, `audit/`, `documents/` (PDF search), `database/` (tables, three migrations), `seed_data/` (demo company) |
| `procure_to_pay_mcp/` | The MCP server |
| `procure_to_pay_agent/` | The agent and its page. `agents/`: Intake, Matching, Exceptions, the supervisor and the question agent. `harness/`: limits, model calls, MCP, audit steps. `guardrails/`. `reading/`: PDF text, pictures. `reasoning/`: matching rules. `prompts/`. `agent_app/`: the page. `speech.py`: spoken questions (Whisper). `evaluations/`: the scorecard. |
| `sample_invoices/` | The sample supplier invoices for tests, the scorecard and the demo: `files/` holds S1–S7 (scenarios) and X1–X3 (wrong files and an attack); `draw_sample_invoices.py` draws them from the demo company data |
| `data/company_documents/` | The AP policy and the supplier contracts (PDF) |
| `docker/`, `docker-compose.yml` | The containers |
| `docs/` | How to use the MCP server and the agent, and the demo guide |
| `.vscode/mcp.json` | VS Code's connection to the MCP server (asks for the key; no key inside) |
| `tests/` | `procure_to_pay/` (the system and the MCP server: database, demo data, documents, permissions and approvals, REST API, MCP server, sign-in, invoice cases, chats), `procure_to_pay_agent/` (the agent and its page: engine, connections, intake, the team, reasoning, the page, chats, readable answers, evaluations) |

## Settings and secrets

Every setting comes from environment variables. `.env.example` lists them all, and `.env` is never committed (git ignores it).

### Your `.env`, value by value

Make it once with `cp .env.example .env`, then fill it in. After changing `.env`, restart with `docker compose up -d`.

| Setting | What it is | How to get it |
|---|---|---|
| `PROCURE_TO_PAY_MCP_KEY` | **Required.** The MCP server's key: look up and ask | Make a random one: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` and paste it (at least 16 characters) |
| `PROCURE_TO_PAY_PAGE_KEY` | **Required.** The agent page's key: also approve and read the audit log | Make another random one the same way. It must differ from the MCP key. |
| `PROCURE_TO_PAY_DEMO_PASSWORD` | **Required.** The one password every demo person logs in with, each with their own username | Choose your own. To change it later, set the new one and run `docker compose exec procure-to-pay python -m procure_to_pay.seed_data.reset_demo_passwords` |
| `PROCURE_TO_PAY_DATABASE_USER` / `_PASSWORD` | The database login the containers use | Keep the defaults for a demo on your own computer |
| `PROCURE_TO_PAY_DEMO_TODAY` | Freezes "today" so the demo always looks the same | A date such as `2026-12-19`, or empty for the real date |
| `PROCURE_TO_PAY_MCP_ALLOWED_HOSTS` | Extra addresses allowed to reach the MCP server | Only if you connect from another computer, e.g. `192.168.1.20:*` |
| `PROCURE_TO_PAY_ACTING_AS` | The person to act for, **only** for the MCP server's stdio mode | e.g. `EMP-102`. Better kept in the MCP client's own settings |
| `GROQ_API_KEY` | The agent's language model | Sign in at https://console.groq.com → API Keys → Create API Key |
| `AGENT_TEXT_PROVIDER`, `AGENT_TEXT_MODEL` | Which free model thinks | Default `groq` with `openai/gpt-oss-120b`; or `lmstudio` with a model loaded there |
| `AGENT_VISION_PROVIDER`, `AGENT_VISION_MODEL` | Which free model reads scans and photos | Default `groq` with `qwen/qwen3.8-27b`; or `lmstudio` with a vision model there (default `qwen2.5-vl-7b-instruct`, the exact name `lms ls` prints) |
| `AGENT_SPEECH_MODEL` | Turns a spoken question into text | Default `whisper-large-v3` on Groq |
| `LM_STUDIO_BASE_URL` | Where LM Studio runs, only if a provider above is `lmstudio` | Same computer: leave empty (localhost; Docker uses `host.docker.internal` by itself). Another computer: `http://<its IP>:1234/v1`, with "Serve on Local Network" on (`lms server start --port 1234 --bind 0.0.0.0`) |
| `AGENT_SESSION_SECRET_KEY` | Signs the agent page's cookie | Like the keys above. Empty: a new one each start, so everyone logs in again |

## Assignment checklist

Where each requirement of the Level 3 task "Accounts Payable Invoice Agent" stands.

| Requirement | Status | Where |
|---|---|---|
| Company system is a mock with synthetic data, behind its own MCP server | Done | Parts 1 and 2 |
| A change to a system of record waits for a person to approve it on the page | Done | Agent page → **Approvals**; only the page key can approve |
| Every tool call and approval is in an audit log the user can view | Done | Agent page → each **case page** → *Case history*: the agent run, the requests and the decisions, in plain sentences |
| Personal data is masked in the audit log | Done | `procure_to_pay/audit/personal_data_masking.py`; the history shows people as role, initials and code |
| Each request runs as a role chosen on the page; tools refuse what the role may not do | Done | **Log in** as a person, whose role decides; `REFUSED:` answers |
| API keys from environment variables, never committed | Done | `.env` (ignored by git) |
| A failed tool call gives a clear message, never a crash | Done | `ERROR:` / `REFUSED:` answers; messages on the page |
| One command starts the server and the page opens | Done | `docker compose up --build` → http://localhost:8200 |
| **MCP**: suppliers, POs, goods receipts, invoices with look-up, create and status-update | Done | 19 tools, part 2 |
| **RAG**: AP policy and contract terms retrieved and cited | Done; a citation check refuses invented rules | `search_documents`, `get_contract_price` |
| **Reasoning**: tolerance rules, duplicates, line-by-line maths | Done, in code (not left to the model) | `procure_to_pay_agent/reasoning/`, `procure_to_pay/services/` |
| **Multi-agent**: Intake, Matching, Exceptions and a supervisor | Done | `procure_to_pay_agent/agents/`, LangGraph in `run_graph.py` |
| **Multimodal**: digital, scanned and photographed invoices, multi-page; spoken questions | Done (scans and photos: Qwen on Groq; speech: Whisper on Groq) | `procure_to_pay_agent/reading/` |
| Out-of-scope requests get "I can't help with that"; agent page with a text box | Done | http://localhost:8200 |
| AC1 Matching invoice marked "ready for approval", citing the rule | Done | test_agent_team, scorecard |
| AC2 Invoice 5% above the PO put on hold, quoting PO line and contract price | Done | test_agent_team, scorecard |
| AC3 Same invoice uploaded twice flagged as duplicate | Done | test_agent_team, scorecard |
| AC4 Scanned 3-page invoice fully extracted, line totals add up | Done (live on 20 Dec 2026: all 27 lines, maths proof passed, with Qwen on Groq) | test_intake_agent, scorecard |
| AC5 Approving needs the Manager role and appears in the audit log | Done | test_rest_api, test_permissions_and_approvals, test_agent_page, scorecard (3 checks) |
