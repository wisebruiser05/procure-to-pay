<img src="procure_to_pay/web_screens/static/logo.svg" width="72" alt="Procure-to-Pay logo">

# Procure-to-Pay

Level 3 capstone: an **Accounts Payable invoice agent** and the company system it works in, for a fictional Indian manufacturer, *Acme Manufacturing Pvt Ltd* (Maharashtra). All data is synthetic. Amounts are in INR with Indian GST.

The project has three pieces:

| Piece | What it is | Status | Address |
|---|---|---|---|
| **1. Procure-to-Pay application** | The company's system of record: suppliers, purchase orders, goods receipts, invoices, approvals and an audit log. It has web screens and a REST API. | Ready | http://localhost:8000 |
| **2. Procure-to-Pay MCP server** | Lets Claude Code, VS Code, Claude Desktop and our agents use the application, with each person's own key. | Ready | http://localhost:8100/mcp |
| **3. Procure-to-Pay agent** | Reads supplier invoices (PDF, scan, photo), matches them to POs and goods receipts, applies the AP policy with citations, and asks a person to approve. Also answers questions about invoices, POs and the policies. | Ready | http://localhost:8200 |

```
 Browser ─────────────────────────► 1. Application :8000 ──► Postgres + pgvector
                                       screens + REST API      (data, audit log, document search)
                                       business rules
                                          ▲
                                          │ REST API, with the caller's own API key
                                          │
 Claude Code / VS Code / Claude Desktop ─► 2. MCP server :8100 ◄── 3. Agent :8200 ──► free models
                                                                     (its own page)   Groq: thinking
                                                                                      LM Studio: scans, photos
```

You need **Docker Desktop** and **Git**. One command starts all three pieces together:

```bash
git clone https://github.com/wisebruiser05/procure-to-pay.git
cd procure-to-pay
cp .env.example .env      # then set PROCURE_TO_PAY_DEMO_USER_PASSWORD (at least 10 characters); see "Your .env, value by value"
docker compose up --build
```

Then open http://localhost:8000 and sign in (part 1). The agent's page is http://localhost:8200 (part 3).

---

## 1. Procure-to-Pay application

Step-by-step guide for every role: **[docs/how-to-use-the-application.md](docs/how-to-use-the-application.md)**

### Run it

| Command | What it does |
|---|---|
| `docker compose up --build` | Starts the database, the application and the MCP server. The first start loads the demo company and indexes the PDFs. |
| `docker compose up procure-to-pay` | Only the application (and its database) |
| `docker compose down` | Stops everything. Your data stays. |
| `docker compose down -v` | Stops everything and **deletes** the data. The next start loads a fresh demo company. |

Open:

- http://localhost:8000 for the screens;
- http://localhost:8000/api/docs for the REST API, documented and runnable.

### Sign in

There are six demo people. They all use the password set in `PROCURE_TO_PAY_DEMO_USER_PASSWORD` in your `.env`.

| Username | Role | Can |
|---|---|---|
| `neha.kulkarni` | Procurement | Ask for new suppliers, supplier and bank changes, POs, goods receipts |
| `asha.rao`, `vikram.joshi` | Analyst | Ask to record invoices and change their status; decide on other Analysts' invoice requests |
| `ravi.shah`, `meera.pillai` | Manager | Decide on every request; approve invoices for payment (above ₹5,00,000: two different Managers) |
| `arjun.nair` | Admin | Users and API keys |

If `.env` has no password, a random one is printed once in the log (`docker compose logs procure-to-pay`). After you change the password in `.env`, set it for all six people with:

```bash
docker compose exec procure-to-pay python -m procure_to_pay.seed_data.reset_demo_passwords
```

### How it behaves

- **The rules live in one place**: `procure_to_pay/services/`. The screens, the REST API and the MCP server all go through them, so no rule can be skipped by using a different door.
- **Every change is a request.** It waits until a person approves it on the **Approvals** screen. The person who asked can never approve it themselves. API keys and agents can ask, never approve.
- **Everything is audited**: every screen action, API call and MCP call, who made it and through which channel (screen, api, mcp or agent). Phone numbers, bank accounts and similar personal data are masked.
- **Company documents**: four policies and seven supplier contracts, as PDFs in `data/company_documents/`. They are searchable with citations such as `ap-policy.pdf §AP-4.1`.

---

## 2. Procure-to-Pay MCP server

What to ask it, what the answers mean, and fixes when it does not work: **[docs/how-to-use-the-mcp-server.md](docs/how-to-use-the-mcp-server.md)**

The MCP server is a thin layer over the application's REST API. It has **24 tools**: look-ups, policy and contract search, and "ask for a change". There are **no approve tools**.

It holds no key of its own. Every caller sends **their own person's API key**, and the application decides what that person's role allows.

### Run it

| How | Command | Address |
|---|---|---|
| With Docker (normal) | `docker compose up` (starts with the application) | http://localhost:8100/mcp (health: http://localhost:8100/health) |
| stdio, via Docker (Claude Desktop) | The client starts it itself; see "Claude Desktop" below | — |
| Without Docker | `pip install -e ".[procure_to_pay_mcp]"`, then `python -m procure_to_pay_mcp` (HTTP) or `python -m procure_to_pay_mcp --stdio` | http://localhost:8100/mcp |

Without Docker, set `PROCURE_TO_PAY_API_URL` if the application is not on http://localhost:8000.

### Step 1: get an API key

1. Sign in at http://localhost:8000 as the Admin, `arjun.nair`.
2. Go to **Users & API keys** → **Make key**, for the person whose role you will use:
   - `asha.rao` (Analyst) for invoice work;
   - `neha.kulkarni` (Procurement) for suppliers, POs and goods receipts;
   - `ravi.shah` (Manager) to look at everything. Even a Manager's key cannot approve.
3. The key (`p2p_…`) is shown **once**. Keep it in an environment variable, never in a file you commit:

```bash
export PROCURE_TO_PAY_API_KEY=p2p_...
```

### Step 2: connect your MCP client

**Claude Code** (HTTP):

```bash
claude mcp add --transport http procure-to-pay http://localhost:8100/mcp \
  --header "Authorization: Bearer $PROCURE_TO_PAY_API_KEY" --header "X-Agent-Name: claude-code"
```

Then, in Claude Code, check that it shows as connected with `/mcp`, and ask for example: *"Who am I in Procure-to-Pay? Which invoices are on hold, and why?"*

**VS Code**: create `.vscode/mcp.json`. VS Code asks for the key once and stores it securely.

```json
{
  "inputs": [
    { "id": "procure-to-pay-key", "type": "promptString", "description": "Procure-to-Pay API key (p2p_...)", "password": true }
  ],
  "servers": {
    "procure-to-pay": {
      "type": "http",
      "url": "http://localhost:8100/mcp",
      "headers": { "Authorization": "Bearer ${input:procure-to-pay-key}", "X-Agent-Name": "vscode" }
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
               "-e", "PROCURE_TO_PAY_API_URL=http://procure-to-pay:8000", "-e", "PROCURE_TO_PAY_API_KEY",
               "procure-to-pay-mcp", "--stdio"],
      "env": { "PROCURE_TO_PAY_API_KEY": "p2p_..." }
    }
  }
}
```

**Any other MCP client or program**: connect to `http://localhost:8100/mcp` using the streamable HTTP transport, and send these headers:

| Header | Meaning |
|---|---|
| `Authorization: Bearer p2p_…` | **Required.** Whose key: the application acts with that person's role. |
| `X-Agent-Name` | Optional. Which program is calling, shown in the audit log (e.g. `intake-agent`). |
| `X-Run-Id` | Optional. Groups all calls of one agent run in the audit log. |

### The tools

| Kind | Tools |
|---|---|
| Who am I | `who_am_i`: name, role, which changes this key may ask for |
| Suppliers | `search_suppliers`, `get_supplier` |
| Purchasing | `search_purchase_orders`, `get_purchase_order`, `get_goods_receipts` |
| Invoices | `search_invoices`, `get_invoice`, `find_duplicate_invoices`, `check_invoice` (three-way match, GST, duplicates, supplier status; records nothing) |
| Approvals queue | `list_requests`, `get_request` |
| Company documents | `search_documents`, `get_document_section`, `get_contract_price` (each with a citation such as `ap-policy.pdf §AP-4.1`) |
| Ask for a change (Analyst) | `request_record_invoice`, `request_invoice_status_update` |
| Ask for a change (Procurement) | `request_new_supplier`, `request_supplier_update`, `request_bank_change`, `request_new_purchase_order`, `request_cancel_purchase_order`, `request_close_purchase_order`, `request_goods_receipt` |

Answers are JSON text. A failed call never crashes the server; it comes back marked as an error and starts with one of two prefixes:

- `REFUSED: …` means the role or an approval rule says no. For example: *"Asha Rao (Analyst) via MCP … may not request purchase orders and goods receipts. Allowed for: Procurement."*
- `ERROR: …` means a business rule (with its policy reference), a missing record, or the application cannot be reached. Each call gives up after 10 seconds.

The server only answers requests addressed to `localhost`, `127.0.0.1` or `procure-to-pay-mcp`. This stops a web page in your browser from reaching it through a look-alike address. To allow more host names, set `PROCURE_TO_PAY_MCP_ALLOWED_HOSTS`.

---

## 3. Procure-to-Pay agent

One page at http://localhost:8200 with a question box, an invoice file picker and one **Submit** button. Sign in with your usual Procure-to-Pay username and password: the agent then works **as you**, with your role, through the MCP server.

**Full guide: [docs/how-to-use-the-procure-to-pay-agent.md](docs/how-to-use-the-procure-to-pay-agent.md)**

### Run it

It starts with everything else (`docker compose up --build`). It needs one free model key, or LM Studio:

| What | Model | Setting |
|---|---|---|
| Thinking (reading text, explaining, answering) | `openai/gpt-oss-120b` on Groq's free plan | `GROQ_API_KEY` from https://console.groq.com |
| Reading scans and phone photos | Qwen2.5-VL 7B in LM Studio | `LM_STUDIO_BASE_URL`: empty for the same computer, or `http://<its IP>:1234/v1` |

Without LM Studio the agent still handles digital PDFs and questions; scans and photos then show a clear "could not reach the model" message.

### What it does

**Upload an invoice** (Analysts only; PDF, JPEG or PNG, up to 10 MB and 10 pages):

1. **Supervisor** checks the file before any AI sees it.
2. **Intake** reads it: the PDF's text, or each page as a picture. It proves the line maths in code and re-reads once if the numbers do not add up.
3. **Matching** looks up the PO, supplier, goods receipts and earlier invoices through the MCP server, then runs the three-way match, GST and duplicate checks in code.
4. **Exceptions** explains any failed check in plain words, citing only rules the checks found.
5. **Supervisor** proposes a status: *Ready for approval*, *On hold*, *Duplicate* or *Exception*, with the policy rule (e.g. `ap-policy.pdf §AP-4.2`).

Nothing changes until you click **Send for approval**. That sends a request to the application's **Approvals** screen, where a Manager decides. The agent can never approve anything.

**Ask a question** (any role except Admin): "Why is GFP-INV-3301 on hold?", "What price difference does the AP policy allow?". It looks things up and cites what it used. Anything off-topic gets *"I can't help with that."*

### Safety

- Invoice text is treated as data, never as instructions. Hidden instructions in a file (X3) are spotted, shown and sent to a person as an *Exception*.
- Limits per run: 12 model calls, 6 look-ups, 3 minutes. Questions up to 1,000 characters.
- Every step (each model call, look-up and refusal) is in the **Audit log** under the run's id, with personal data masked.
- Your agent key stays on the agent's server, never in your browser, and ends when you sign out (or after 60 minutes).

### Scorecard (evaluations)

Runs every test invoice and question with the **real** models and writes a dated scorecard:

```bash
python -m procure_to_pay_agent.evaluations     # needs the containers, GROQ_API_KEY and LM Studio
```

Results go to `procure_to_pay_agent/evaluations/results/`. Run it on fresh demo data (`docker compose down -v && docker compose up -d`), because it sends S1 for approval so that S3 is a duplicate.

---

## Tests

They run against a separate test database, so your demo data is never touched.

```bash
docker compose run --rm procure-to-pay pytest tests/procure_to_pay -q
```

The agent's tests use stand-in models (no key needed) and the real application and MCP server in the same process.

To run them on this computer instead (needs Python 3.12 and the database container on port 5433; the tests use the database login from your `.env`, like Docker does):

```bash
python -m venv .venv && .venv/bin/pip install -e ".[procure_to_pay,procure_to_pay_mcp,procure_to_pay_agent,fixtures,dev]"
.venv/bin/pytest -q
```

## Folders

| Folder | What is in it |
|---|---|
| `procure_to_pay/` | The application: `services/` (business rules), `rest_api/`, `web_screens/`, `audit/`, `documents/` (PDF search), `database/` (tables, migrations), `seed_data/` (demo company) |
| `procure_to_pay_mcp/` | The MCP server |
| `procure_to_pay_agent/` | The agent: `agents/` (Intake, Matching, Exceptions, supervisor, question agent), `harness/` (limits, model calls, MCP, audit steps), `guardrails/`, `reading/` (PDF text, pictures), `reasoning/` (matching rules), `prompts/`, `agent_app/` (the page), `evaluations/` (scorecard) |
| `fixtures/` | Test invoices for the agent (S1–S7, X1–X3) and `generate.py`, which draws them from the demo company data |
| `data/company_documents/` | The company's policies and supplier contracts (PDF) |
| `docker/`, `docker-compose.yml` | The containers |
| `docs/` | The three how-to-use guides: application, MCP server, agent |
| `tests/` | `procure_to_pay/` (the application and MCP server, phase by phase), `procure_to_pay_agent/` (the agent, phase by phase) |

## Settings and secrets

Every setting comes from environment variables. `.env.example` lists them all, and `.env` is never committed (git ignores it). The Admin creates API keys on the screens; each is shown once and stored only as a fingerprint (a one-way hash).

### Your `.env`, value by value

Make it once with `cp .env.example .env`, then fill in what you need. Every value may stay empty: the system then uses a safe default. After changing `.env`, restart with `docker compose up -d`.

| Setting | What it is | How to get it |
|---|---|---|
| `PROCURE_TO_PAY_SESSION_SECRET_KEY` | Signs the sign-in cookie | Make a random one: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` and paste it. Empty: a new one each start, which signs everyone out |
| `PROCURE_TO_PAY_DEMO_USER_PASSWORD` | The password of the six demo people | Choose one, at least 10 characters. After changing it, run the reset command in part 1 |
| `PROCURE_TO_PAY_DATABASE_USER` / `_PASSWORD` | The database login the containers use | Keep the defaults for a demo on your own computer |
| `PROCURE_TO_PAY_DEMO_TODAY` | Freezes "today" so due dates and overdue figures always look the same | A date such as `2026-12-19`, or empty for the real date |
| `PROCURE_TO_PAY_MCP_ALLOWED_HOSTS` | Extra addresses allowed to reach the MCP server | Only if you connect from another computer, e.g. `192.168.1.20:*` |
| `PROCURE_TO_PAY_API_KEY` | A person's API key, **only** for the MCP server's stdio mode | Users & API keys → Make key. Better kept in the MCP client's own settings |
| `GROQ_API_KEY` | The agent's language model (part 3) | Sign in at https://console.groq.com → API Keys → Create API Key |
| `AGENT_TEXT_PROVIDER`, `AGENT_TEXT_MODEL` | Which free model thinks (part 3) | Default `groq` with `openai/gpt-oss-120b`; or `lmstudio` with a model loaded there |
| `AGENT_VISION_MODEL` | The LM Studio model that reads scans and photos (part 3) | Qwen2.5-VL 7B Instruct: the exact name `lms ls` prints, e.g. `qwen2.5-vl-7b-instruct` |
| `LM_STUDIO_BASE_URL` | Where LM Studio runs (part 3) | Same computer: leave empty (localhost; Docker uses `host.docker.internal` by itself). Another computer: `http://<its IP>:1234/v1`, with "Serve on Local Network" on (`lms server start --port 1234 --bind 0.0.0.0`) |
| `AGENT_SESSION_SECRET_KEY` | Signs the agent page's cookie (part 3) | Like the session key above. Empty: a new one each start |
| `PROCURE_TO_PAY_PUBLIC_URL` | The application's address in your browser, for the agent's links | Default `http://localhost:8000` |

## Assignment checklist

Where each requirement of the Level 3 task "Accounts Payable Invoice Agent" stands.

| Requirement | Status | Where |
|---|---|---|
| Company system is a mock with synthetic data, behind its own MCP server | Done | Parts 1 and 2 |
| A change to a system of record waits for a person to approve it on the page | Done | **Approvals** screen; keys, MCP and agents can only ask |
| Every tool call and approval is in an audit log the user can view | Done | **Audit log** screen |
| Personal data is masked in the audit log | Done | `procure_to_pay/audit/personal_data_masking.py` |
| Each request runs as a role; tools refuse what the role may not do | Done | Sign-in roles; `REFUSED:` answers |
| API keys from environment variables, never committed | Done | `.env` (ignored by git) |
| A failed tool call gives a clear message, never a crash | Done (MCP server and agent page) | `ERROR:` / `REFUSED:` answers |
| One command starts the server and the page opens | Done (:8000 and the agent's :8200) | `docker compose up --build` |
| **MCP**: suppliers, POs, goods receipts, invoices with look-up, create and status-update | Done | 24 tools, part 2 |
| **RAG**: AP policy and contract terms retrieved and cited | Done; a citation check refuses invented rules | `search_documents`, `get_contract_price` |
| **Reasoning**: tolerance rules, duplicates, line-by-line maths | Done, in code (not left to the model) | `procure_to_pay_agent/reasoning/`, `procure_to_pay/services/invoice_checks.py` |
| **Multi-agent**: Intake, Matching, Exceptions and a supervisor | Done | `procure_to_pay_agent/agents/`, LangGraph in `run_graph.py` |
| **Multimodal**: digital, scanned and photographed invoices, multi-page | Done (scans and photos need LM Studio) | `procure_to_pay_agent/reading/` |
| Out-of-scope requests get "I can't help with that"; agent page with a text box | Done | http://localhost:8200 |
| AC1 Matching invoice marked "ready for approval", citing the rule | Done | test_b4_team, scorecard |
| AC2 Invoice 5% above the PO put on hold, quoting PO line and contract price | Done | test_b4_team, scorecard |
| AC3 Same invoice uploaded twice flagged as duplicate | Done | test_b4_team, scorecard |
| AC4 Scanned 3-page invoice fully extracted, line totals add up | Done (real run needs LM Studio) | test_b3_intake, scorecard |
| AC5 Approving needs the Manager role and appears in the audit log | Done | `tests/procure_to_pay/`, test_b5_agent_app, scorecard |
