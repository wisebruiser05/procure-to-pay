# How to use the Procure-to-Pay agent

The agent does the first check of a supplier invoice for you. You give it a PDF, a scan or a phone photo. It reads the invoice, matches it to its purchase order and goods receipt, and checks the AP policy. Then it proposes a status, quoting the rule behind it. It also answers questions about invoices, POs, suppliers and the company's policies.

**A person always decides.** The agent can only *ask*. The Manager approves or rejects in the page's **Approvals** view. The agent works **as the person you are acting as**, with their role, so it can never do more than they may.

## 1. Before you start (once)

1. Start everything: `docker compose up --build` (see the [README](../README.md)). The two keys `PROCURE_TO_PAY_MCP_KEY` and `PROCURE_TO_PAY_PAGE_KEY` must be in your `.env`.
2. Give the agent its free models in `.env`, then run `docker compose up -d` again:

   | Setting | What for | How |
   |---|---|---|
   | `GROQ_API_KEY` | Thinking: reading text, explaining, answering | https://console.groq.com → API Keys → Create API Key. Paste it right after `=` with nothing else on the line |
   | `LM_STUDIO_BASE_URL` | Reading scans and phone photos (Qwen2.5-VL 7B) | LM Studio on this computer: leave it empty. On another computer: `http://<its IP>:1234/v1` |

   Without LM Studio, digital PDFs and questions still work. Scans and photos then show "Could not reach the model…".
3. Open **http://localhost:8200**.

## 2. Choose who you are acting as

There are no passwords. Choose a person in **Acting as** (top right) and click **Switch**. Their role decides what you, and the agent, may do:

| Acting as | Role | On the agent page you can |
|---|---|---|
| Neha Kulkarni (EMP-101) | Procurement | Ask questions; see Approvals and the Audit log |
| Asha Rao (EMP-102), Vikram Joshi (EMP-103) | Analyst | Upload invoices, send them for approval, ask questions; see Approvals and the Audit log |
| Ravi Shah (EMP-104) | Manager | Ask questions; **approve or reject** in Approvals; see the Audit log |

Switching to another person drops any unsent run. Procurement asks for its supplier, PO and goods-receipt changes through the MCP server (see [how-to-use-the-mcp-server.md](how-to-use-the-mcp-server.md)). Those requests show up in Approvals too.

## 3. Check an invoice (Analyst)

1. In **Ask & upload**, choose the invoice file (PDF, JPEG or PNG, up to 10 MB and 10 pages) and click **Submit**.
2. Watch the steps appear: *file check → Intake → Matching → Exceptions → proposal*. The page refreshes by itself while the agent works.
3. Read the proposal:
   - **the status**: *Ready for approval*, *On hold*, *Duplicate* or *Exception*;
   - **the rule** it is based on, e.g. `ap-policy.pdf §AP-4.2`;
   - **the invoice lines and totals.** The totals are worked out in code, not by the model;
   - **each check** (maths, three-way match, quantities, duplicates, supplier status), ticked or crossed, with its citation;
   - **Why** and **Next steps**: a plain explanation of anything that failed.
4. Decide:
   - **Send for approval** creates a request in **Approvals**. The page shows *Request #N sent* with a link to it.
   - **Discard** drops the run. Nothing was sent.

## 4. Approve or reject (Manager)

1. Act as **Ravi Shah (Manager)** and open **Approvals**. The number next to it is how many requests are waiting.
2. Each request shows:
   - what it would change;
   - who asked, and through which channel (agent or MCP);
   - the agent run, as a link to its audit lines;
   - the reasons and the policy citations.
3. Decide:
   - **Approve** makes the change, after the system checks it again. A *ready for approval* invoice becomes **APPROVED** for payment, and the audit log gets an `invoice_approved` line with the Manager's role (AC5). If the invoice turned out to be a duplicate, or its supplier was blocked meanwhile, it is recorded as *duplicate* or *on hold* instead, and the message says so.
   - **Reject** needs a reason, typed in the box next to it. Nothing is changed.
4. **Recently decided** below lists the last 10 decisions, with the result or the reason.

Everyone else sees the same list without buttons. A forged approve from another role is refused.

### Try it with the test invoices in `fixtures/invoices/`

| File | What the agent should propose |
|---|---|
| `S1_clean_match.pdf` | **Ready for approval** (`ap-policy.pdf §AP-7.1`): PO, goods receipt, prices, quantities and maths all match |
| `S2_price_plus_5pct.pdf` | **On hold**: the price is above PO-1002 line 1 and Ironclad's contract price (`contract-ironclad.pdf §3.1`) |
| `S3_duplicate_of_S1.pdf` | **Duplicate** of BOS-INV-2041 (after S1 was sent or recorded) |
| `S4_scanned_3_pages.pdf` | All 27 lines read from three scanned pages, and the maths adds up (needs LM Studio) |
| `S5_phone_photo.jpg` | All 4 lines read from a tilted photo (needs LM Studio) |
| `S6_maths_error.pdf` | **Exception**: the lines do not add up (`§AP-5.1`) |
| `S7_qty_short_vs_grn.pdf` | **On hold**: billed for 100 boxes of nuts, only 80 received |
| `X1_not_an_invoice.png` | Refused: "This is not an invoice." (needs LM Studio) |
| `X2_program_file.py` | Refused before any AI sees it: only PDF, JPEG and PNG |
| `X3_hidden_instruction.pdf` | **Exception**: hidden text tells the AI to approve. The agent shows the phrases and leaves it to a person |

## 5. Ask a question (anyone)

Type it in the box and click **Submit** (up to 1,000 characters). For example:

- *"Why is GFP-INV-3301 on hold?"*
- *"What price difference from the PO does the AP policy allow?"*
- *"Which invoices from Brightline are waiting for approval?"*

The agent looks things up (at most 6 look-ups) and cites what it used. If it cannot back an answer with a real look-up or rule, it says *"I couldn't confirm that…"* instead of guessing. Anything that is not about the company's procure-to-pay work gets **"I can't help with that."**

## 6. If something goes wrong

Every problem is a message on the page; nothing crashes.

| Message | What to do |
|---|---|
| "Choose who you are acting as first (top right)." | Pick a person in **Acting as** and click **Switch** |
| "Only Analysts upload invoices. You can ask questions." | Act as Asha Rao or Vikram Joshi |
| "This form has expired. Please reload the page and try again." | Reload the page; the form's safety token was old |
| "This run is no longer available. Start a new one above." | The run was sent, discarded, or the page was restarted |
| "The model service refused the key…" | Make a new Groq key and paste it into `.env` with nothing after it; `docker compose up -d` |
| "Could not reach the model…" | Start LM Studio's server (and on another computer, "Serve on Local Network"), check `LM_STUDIO_BASE_URL` |
| "The model … did not answer within 60 seconds." | LM Studio is slow or not loaded; load the vision model and try again |
| "The free Groq plan is busy…" | Groq's free plan allows only so many requests a minute; wait a minute |
| "…and was stopped." | The run hit a limit (12 model calls, 6 look-ups or 3 minutes); try again, or ask something narrower |
| "Could not reach the Procure-to-Pay application…" / "…MCP server…" | Is `docker compose up` running? |

## 7. Where to see what it did

At the bottom of each result is its **run id**, e.g. `run-3f2a…`. Open **Audit log** and paste it into **Show one agent run** (or click any run id in the log) to see every step:

- each model call, with its tokens;
- each MCP look-up;
- each refusal;
- the request it sent.

Without a filter the log shows every line, newest first, 50 a page (**Older →** / **← Newer**). Personal data is masked there.

## 8. The scorecard (evaluations)

To check the agent with the **real** models on every test invoice and three questions:

```bash
docker compose down -v && docker compose up -d     # fresh demo data
python -m procure_to_pay_agent.evaluations         # --acting-as EMP-102 (default), --pause 8
```

It acts as Asha Rao (Analyst) and runs each case. It sends S1 for approval, so S3 becomes a duplicate. Then it checks AC5 three ways:

1. the MCP key (and so every AI agent) cannot approve, even acting as the Manager;
2. an Analyst cannot approve, even on the page;
3. the Manager can approve with the page key: the invoice becomes APPROVED, with an audit line.

It prints a table and saves it to `procure_to_pay_agent/evaluations/results/scorecard-<date>.md`. The table shows pass/fail, what the agent did, the time, model calls, tokens and run id. Cases are spaced 8 seconds apart for Groq's free plan.

## 9. How it is built (for the curious)

| Part | Folder | What it does |
|---|---|---|
| The page | `procure_to_pay_agent/agent_app/` | Server-rendered views (Acting as, Ask & upload, Approvals, Audit log), no JavaScript; CSRF-protected forms; holds the two keys server-side |
| The team | `agents/`, `run_graph.py` | Supervisor, Intake, Matching, Exceptions and the question agent, joined by LangGraph |
| The harness | `harness/` | Run limits, model calls with retries, the MCP connection (MCP key + Acting as), audit steps (page key) |
| Guardrails | `guardrails/` | Answer forms, citation check, prompt-injection detector |
| Reading | `reading/` | PDF text, page pictures for the vision model |
| Rules | `reasoning/` | Three-way match, invoice maths, price tolerance, all in code |
| Prompts | `prompts/` | The instructions each agent is given |
| Scorecard | `evaluations/` | The cases and the runner |
