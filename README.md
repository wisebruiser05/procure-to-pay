<img src="procure_to_pay_agent/agent_app/static/logo.svg" width="72" alt="Procure-to-Pay logo">

# Procure-to-Pay

Level 3 capstone: an **Accounts Payable invoice agent** and the mock company system it works in, for a fictional Indian manufacturer, *Acme Manufacturing Pvt Ltd* (Maharashtra). All data is synthetic. Amounts are in INR with Indian GST.

The project has three pieces:

| Piece | What it is | Address |
|---|---|---|
| **1. Procure-to-Pay system** | A mock company system with synthetic data: suppliers, purchase orders, goods receipts, invoices, change requests, the audit log and the company's documents. It has a REST API and no screens of its own. | http://localhost:8000/api/docs |
| **2. Procure-to-Pay MCP server** | The system's own MCP server: 19 tools to look things up and **ask** for changes. Used by our agents and by Claude Code, VS Code or Claude Desktop. | http://localhost:8100/mcp |
| **3. Procure-to-Pay agent** | The only page people use. You choose who you are **acting as**. Analysts upload invoices: the agent reads them, matches them to POs and goods receipts, applies the AP policy with citations and proposes a status. Anyone can ask questions. The **Manager approves** in the page's Approvals view, and everything shows in its Audit log. | http://localhost:8200 |

```
                                     ┌──────────── 3. Agent page :8200 ───────────┐
 Person ── browser ────────────────► │ Acting as · Ask & upload · Approvals ·     │──► free models
                                     │ Audit log                                  │    Groq: thinking
                                     └───────┬───────────────────────────┬────────┘    LM Studio: scans, photos
                                 agents use  │ MCP key                   │ page key (approve, audit log)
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
# also paste your free Groq key after GROQ_API_KEY= (see "Your .env, value by value")
docker compose up --build
```

Then open **http://localhost:8200** and choose a person in **Acting as** (top right).

The first start loads the demo company and indexes the PDFs, so it takes a minute. Without the two keys, `docker compose up` stops at once and tells you which one is missing.

| Command | What it does |
|---|---|
| `docker compose up --build` | Starts the database, the system, the MCP server and the agent page |
| `docker compose down` | Stops everything. Your data stays. |
| `docker compose down -v` | Stops everything and **deletes** the data. The next start loads a fresh demo company. |

---

## 1. The Procure-to-Pay system (mock company system)

It is the company's system of record, made with synthetic data:

- 7 suppliers, and an eighth waiting for approval;
- 54 items with HSN codes and GST rates;
- purchase orders, goods receipts and past invoices from April to December 2026;
- a few requests waiting for approval;
- one AP policy and seven supplier contracts.

It has **no screens**. People use the agent page, and programs use the REST API, documented and runnable at http://localhost:8000/api/docs.

### Who works here

There are no passwords. On the agent page you choose who you are **acting as**, and that person's role decides what is allowed (`ap-policy.pdf §AP-2.5`).

| Person | Code | Role | May |
|---|---|---|---|
| Neha Kulkarni | EMP-101 | Procurement | Look up; **ask** for new suppliers, a supplier's status (block/unblock), new POs, closing or cancelling a PO, goods receipts |
| Asha Rao, Vikram Joshi | EMP-102, EMP-103 | Analyst | Look up; upload invoices to the agent; **ask** to record an invoice or change its status |
| Ravi Shah | EMP-104 | Manager | Look up; **approve or reject** every request on the agent page; approving a *ready for approval* invoice makes it **APPROVED** for payment |

Ordering (Procurement) and booking invoices (Analyst) are kept apart. Asking and approving are kept apart too (segregation of duties, `ap-policy.pdf §AP-2.3`).

### Who may call it: two keys

Exactly two programs may call the REST API, each with its own key from `.env`:

| Key | Held by | May |
|---|---|---|
| `PROCURE_TO_PAY_MCP_KEY` | The MCP server's callers: our agents, Claude Code, VS Code, Claude Desktop | Look up and **ask** for changes. Never approve, never read the audit log. |
| `PROCURE_TO_PAY_PAGE_KEY` | The agent page only | Also approve and reject (as the Manager), read the audit log, record agent steps |

Every call also says **who** it acts for (`X-Acting-As: EMP-102`). The system refuses a missing key, an unknown person or a role that may not do the thing.

### How it behaves

- **The rules live in one place**: `procure_to_pay/services/`. The REST API, and so the MCP server and the agent, all go through them.
- **Every change is a request.** It waits as *pending* until the Manager approves it on the agent page. On approval the system checks again: a duplicate invoice becomes *duplicate*, an invoice from a blocked supplier goes *on hold* (`§AP-7.8`). Nothing is deleted; suppliers are blocked and POs cancelled instead.
- **Everything is audited**: every look-up, request, decision, refusal and agent step, with:
  - who made it, and their role;
  - which channel it came through (`mcp`, `agent` or `page`);
  - the agent's name and the run id.

  Contact names, phone numbers, e-mail addresses, bank accounts, PAN and GSTIN are masked.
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

**VS Code**: create `.vscode/mcp.json`. VS Code asks for the key once and stores it securely.

```json
{
  "inputs": [
    { "id": "procure-to-pay-key", "type": "promptString", "description": "Procure-to-Pay MCP key", "password": true }
  ],
  "servers": {
    "procure-to-pay": {
      "type": "http",
      "url": "http://localhost:8100/mcp",
      "headers": { "Authorization": "Bearer ${input:procure-to-pay-key}", "X-Acting-As": "EMP-102",
                   "X-Agent-Name": "vscode" }
    }
  }
}
```

**Claude Desktop** (stdio, via Docker). Keep `docker compose up` running, then add this to `claude_desktop_config.json` and restart Claude Desktop:

```json
{
  "mcpServers": {
    "procure-to-pay": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "--network", "procure-to-pay_default",
               "-e", "PROCURE_TO_PAY_API_URL=http://procure-to-pay:8000",
               "-e", "PROCURE_TO_PAY_MCP_KEY", "-e", "PROCURE_TO_PAY_ACTING_AS",
               "procure-to-pay-mcp", "--stdio"],
      "env": { "PROCURE_TO_PAY_MCP_KEY": "<the value from your .env>", "PROCURE_TO_PAY_ACTING_AS": "EMP-102" }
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

One server-rendered page at http://localhost:8200, with a top bar:

| View | What it is |
|---|---|
| **Acting as** | Choose the person (and so the role) the page and the agent work for |
| **Ask & upload** | A question box, an invoice file picker (Analysts only) and one **Submit** button. The answer or the proposal appears below. |
| **Approvals** | Every waiting request, with its reasons and citations. The Manager sees **Approve** and **Reject** (a rejection needs a reason); everyone else only sees the list. Below it are the last 10 decisions. |
| **Audit log** | Every line of the audit log, newest first, 50 a page, masked. You can filter by a run id. |

### The models (free)

| What | Model | Setting |
|---|---|---|
| Thinking (reading text, explaining, answering) | `openai/gpt-oss-120b` on Groq's free plan | `GROQ_API_KEY` from https://console.groq.com |
| Reading scans and phone photos | Qwen2.5-VL 7B in LM Studio | `LM_STUDIO_BASE_URL`: empty for the same computer, or `http://<its IP>:1234/v1` |

Without LM Studio the agent still handles digital PDFs and questions; scans and photos then show a clear "could not reach the model" message.

### What it does

**Upload an invoice** (Analysts; PDF, JPEG or PNG, up to 10 MB and 10 pages):

1. **Supervisor** checks the file before any AI sees it.
2. **Intake** reads it: the PDF's text, or each page as a picture. It proves the line maths in code and re-reads once if the numbers do not add up.
3. **Matching** looks up the PO, the supplier, the goods receipts and earlier invoices through the MCP server. It then runs the three-way match, the maths, the duplicate check and the supplier-status check in code.
4. **Exceptions** explains any failed check in plain words, citing only rules the checks found.
5. **Supervisor** proposes a status: *Ready for approval*, *On hold*, *Duplicate* or *Exception*, with the policy rule (e.g. `ap-policy.pdf §AP-4.2`).

Nothing changes until you click **Send for approval**. That creates a request in **Approvals**, where the Manager decides. The agent can never approve anything: the MCP key it uses cannot.

**Ask a question** (any role): *"Why is GFP-INV-3301 on hold?"*, *"What price difference does the AP policy allow?"*. It looks things up and cites what it used. Anything off-topic gets *"I can't help with that."*

### Safety

- Invoice text is treated as data, never as instructions. Hidden instructions in a file (X3) are spotted, shown and sent to a person as an *Exception*.
- Limits per run: 12 model calls, 6 look-ups, 3 minutes. Questions up to 1,000 characters.
- Every step (each model call, look-up and refusal) is in the **Audit log** under the run's id, with personal data masked.
- The two keys stay on the page's server, never in your browser. Forms are CSRF-protected, and the cookie is HttpOnly and SameSite=Strict.

### Scorecard (evaluations)

Runs every test invoice and question with the **real** models, checks AC5 end to end, and writes a dated scorecard:

```bash
docker compose down -v && docker compose up -d     # fresh demo data: S1 must be new
python -m procure_to_pay_agent.evaluations         # needs the containers, the two keys, GROQ_API_KEY and LM Studio
```

Results go to `procure_to_pay_agent/evaluations/results/` (not committed).

---

## Tests

They run against a separate test database, so your demo data is never touched. The agent's tests use stand-in models (no key needed), with the real system and MCP server in the same process.

```bash
docker compose run --rm procure-to-pay pytest tests/procure_to_pay -q
```

To run all of them on this computer instead (needs Python 3.12 and the database container on port 5433; the tests use the database login from your `.env`, like Docker does):

```bash
python -m venv .venv && .venv/bin/pip install -e ".[procure_to_pay,procure_to_pay_mcp,procure_to_pay_agent,fixtures,dev]"
.venv/bin/pytest -q
```

## Folders

| Folder | What is in it |
|---|---|
| `procure_to_pay/` | The system: `services/` (business rules), `rest_api/`, `audit/`, `documents/` (PDF search), `database/` (tables, migration), `seed_data/` (demo company) |
| `procure_to_pay_mcp/` | The MCP server |
| `procure_to_pay_agent/` | The agent and its page. `agents/`: Intake, Matching, Exceptions, the supervisor and the question agent. `harness/`: limits, model calls, MCP, audit steps. `guardrails/`. `reading/`: PDF text, pictures. `reasoning/`: matching rules. `prompts/`. `agent_app/`: the page. `evaluations/`: the scorecard. |
| `fixtures/` | Test invoices for the agent (S1–S7, X1–X3) and `generate.py`, which draws them from the demo company data |
| `data/company_documents/` | The AP policy and the supplier contracts (PDF) |
| `docker/`, `docker-compose.yml` | The containers |
| `docs/` | How to use the MCP server and the agent |
| `tests/` | `procure_to_pay/` (the system and the MCP server), `procure_to_pay_agent/` (the agent and its page) |

## Settings and secrets

Every setting comes from environment variables. `.env.example` lists them all, and `.env` is never committed (git ignores it).

### Your `.env`, value by value

Make it once with `cp .env.example .env`, then fill it in. After changing `.env`, restart with `docker compose up -d`.

| Setting | What it is | How to get it |
|---|---|---|
| `PROCURE_TO_PAY_MCP_KEY` | **Required.** The MCP server's key: look up and ask | Make a random one: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` and paste it (at least 16 characters) |
| `PROCURE_TO_PAY_PAGE_KEY` | **Required.** The agent page's key: also approve and read the audit log | Make another random one the same way. It must differ from the MCP key. |
| `PROCURE_TO_PAY_DATABASE_USER` / `_PASSWORD` | The database login the containers use | Keep the defaults for a demo on your own computer |
| `PROCURE_TO_PAY_DEMO_TODAY` | Freezes "today" so the demo always looks the same | A date such as `2026-12-19`, or empty for the real date |
| `PROCURE_TO_PAY_MCP_ALLOWED_HOSTS` | Extra addresses allowed to reach the MCP server | Only if you connect from another computer, e.g. `192.168.1.20:*` |
| `PROCURE_TO_PAY_ACTING_AS` | The person to act for, **only** for the MCP server's stdio mode | e.g. `EMP-102`. Better kept in the MCP client's own settings |
| `GROQ_API_KEY` | The agent's language model | Sign in at https://console.groq.com → API Keys → Create API Key |
| `AGENT_TEXT_PROVIDER`, `AGENT_TEXT_MODEL` | Which free model thinks | Default `groq` with `openai/gpt-oss-120b`; or `lmstudio` with a model loaded there |
| `AGENT_VISION_MODEL` | The LM Studio model that reads scans and photos | Qwen2.5-VL 7B Instruct: the exact name `lms ls` prints, e.g. `qwen2.5-vl-7b-instruct` |
| `LM_STUDIO_BASE_URL` | Where LM Studio runs | Same computer: leave empty (localhost; Docker uses `host.docker.internal` by itself). Another computer: `http://<its IP>:1234/v1`, with "Serve on Local Network" on (`lms server start --port 1234 --bind 0.0.0.0`) |
| `AGENT_SESSION_SECRET_KEY` | Signs the agent page's cookie | Like the keys above. Empty: a new one each start, so everyone chooses *Acting as* again |

## Assignment checklist

Where each requirement of the Level 3 task "Accounts Payable Invoice Agent" stands.

| Requirement | Status | Where |
|---|---|---|
| Company system is a mock with synthetic data, behind its own MCP server | Done | Parts 1 and 2 |
| A change to a system of record waits for a person to approve it on the page | Done | Agent page → **Approvals**; only the page key can approve |
| Every tool call and approval is in an audit log the user can view | Done | Agent page → **Audit log** |
| Personal data is masked in the audit log | Done | `procure_to_pay/audit/personal_data_masking.py` |
| Each request runs as a role chosen on the page; tools refuse what the role may not do | Done | **Acting as**; `REFUSED:` answers |
| API keys from environment variables, never committed | Done | `.env` (ignored by git) |
| A failed tool call gives a clear message, never a crash | Done | `ERROR:` / `REFUSED:` answers; messages on the page |
| One command starts the server and the page opens | Done | `docker compose up --build` → http://localhost:8200 |
| **MCP**: suppliers, POs, goods receipts, invoices with look-up, create and status-update | Done | 19 tools, part 2 |
| **RAG**: AP policy and contract terms retrieved and cited | Done; a citation check refuses invented rules | `search_documents`, `get_contract_price` |
| **Reasoning**: tolerance rules, duplicates, line-by-line maths | Done, in code (not left to the model) | `procure_to_pay_agent/reasoning/`, `procure_to_pay/services/` |
| **Multi-agent**: Intake, Matching, Exceptions and a supervisor | Done | `procure_to_pay_agent/agents/`, LangGraph in `run_graph.py` |
| **Multimodal**: digital, scanned and photographed invoices, multi-page | Done (scans and photos need LM Studio) | `procure_to_pay_agent/reading/` |
| Out-of-scope requests get "I can't help with that"; agent page with a text box | Done | http://localhost:8200 |
| AC1 Matching invoice marked "ready for approval", citing the rule | Done | test_b4_team, scorecard |
| AC2 Invoice 5% above the PO put on hold, quoting PO line and contract price | Done | test_b4_team, scorecard |
| AC3 Same invoice uploaded twice flagged as duplicate | Done | test_b4_team, scorecard |
| AC4 Scanned 3-page invoice fully extracted, line totals add up | Done (real run needs LM Studio) | test_b3_intake, scorecard |
| AC5 Approving needs the Manager role and appears in the audit log | Done | test_phase4_rest_api, test_b5_agent_app, scorecard (3 checks) |
