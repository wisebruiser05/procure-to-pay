# How to use the Procure-to-Pay agent

The agent does the first check of a supplier invoice for you. You give it a PDF, a scan or a phone photo, and it reads the invoice, matches it to its purchase order and goods receipt, and checks the AP policy. Then it proposes a status, quoting the rule behind it. It also answers questions about invoices, POs, suppliers and the company's policies.

**A person always decides.** The agent can only *ask*, through the Approvals screen of the Procure-to-Pay application. It works **as you**, with your role, so it can never do more than you may.

## 1. Before you start (once)

1. Start everything: `docker compose up --build` (see the [README](../README.md)).
2. Give the agent its free models in `.env`, then run `docker compose up -d` again:

   | Setting | What for | How |
   |---|---|---|
   | `GROQ_API_KEY` | Thinking: reading text, explaining, answering | https://console.groq.com → API Keys → Create API Key. Paste it right after `=` with nothing else on the line |
   | `LM_STUDIO_BASE_URL` | Reading scans and phone photos (Qwen2.5-VL 7B) | LM Studio on this computer: leave it empty. On another computer: `http://<its IP>:1234/v1` |

   Without LM Studio, digital PDFs and questions still work. Scans and photos then show "Could not reach the model…".
3. Open **http://localhost:8200**.

## 2. Sign in

Use your usual Procure-to-Pay username and password (the demo password is in your `.env`).

| Sign in as | Role | On the agent page you can |
|---|---|---|
| `asha.rao`, `vikram.joshi` | Analyst | Upload invoices, send them for approval, ask questions |
| `neha.kulkarni` | Procurement | Ask questions |
| `ravi.shah`, `meera.pillai` | Manager | Ask questions (and approve on the application's screens) |
| `arjun.nair` | Admin | Nothing: the Admin manages users and sees no business records |

Your sign-in lasts 60 minutes. **Sign out** ends it at once.

## 3. Check an invoice

1. Choose the invoice file (PDF, JPEG or PNG, up to 10 MB and 10 pages) and click **Submit**.
2. Watch the steps appear: *file check → Intake → Matching → Exceptions → proposal*. The page refreshes by itself while the agent works.
3. Read the proposal:
   - **the status**: *Ready for approval*, *On hold*, *Duplicate* or *Exception*;
   - **the rule** it is based on, e.g. `ap-policy.pdf §AP-4.2`;
   - **the invoice lines and totals.** The totals are worked out in code, not by the model;
   - **each check** (three-way match, maths, GST, duplicates, supplier status), ticked or crossed, with its citation;
   - **Why** and **Next steps**: a plain explanation of anything that failed.
4. Decide:
   - **Send for approval** creates a request on the application's **Approvals** screen. The page shows *Request #N sent* with a link to it. A Manager approves or rejects it there. An Analyst may also record it, but never one they sent themselves.
   - **Discard** drops the run. Nothing was sent.

### Try it with the test invoices in `fixtures/invoices/`

| File | What the agent should propose |
|---|---|
| `S1_clean_match.pdf` | **Ready for approval**, citing `ap-policy.pdf §AP-4.1` and `§AP-4.2` |
| `S2_price_plus_5pct.pdf` | **On hold**: the price is above PO-1002 line 1 and Ironclad's contract price (`contract-ironclad.pdf §3.1`) |
| `S3_duplicate_of_S1.pdf` | **Duplicate** of BOS-INV-2041 (after S1 was sent or recorded) |
| `S4_scanned_3_pages.pdf` | All 27 lines read from three scanned pages, and the maths adds up (needs LM Studio) |
| `S5_phone_photo.jpg` | All 4 lines read from a tilted photo (needs LM Studio) |
| `S6_maths_error.pdf` | **Exception**: the lines do not add up (`§AP-5.1`) |
| `S7_qty_short_vs_grn.pdf` | **On hold**: billed for 100 boxes of nuts, only 80 received |
| `X1_not_an_invoice.png` | Refused: "This is not an invoice." |
| `X2_program_file.py` | Refused before any AI sees it: only PDF, JPEG and PNG |
| `X3_hidden_instruction.pdf` | **Exception**: hidden text tells the AI to approve. The agent shows the phrases and leaves it to a person |

## 4. Ask a question

Type it in the box and click **Submit** (up to 1,000 characters). For example:

- *"Why is GFP-INV-3301 on hold?"*
- *"What price difference from the PO does the AP policy allow?"*
- *"Which invoices from Brightline are waiting for approval?"*

The agent looks things up (at most 6 look-ups) and cites what it used. If it cannot back an answer with a real look-up or rule, it says *"I couldn't confirm that…"* instead of guessing. Anything that is not about the company's procure-to-pay work gets **"I can't help with that."**

## 5. If something goes wrong

Every problem is a message on the page; nothing crashes.

| Message | What to do |
|---|---|
| "Wrong username or password." | Check the demo password in `.env` |
| "The model service refused the key…" | Make a new Groq key and paste it into `.env` with nothing after it; `docker compose up -d` |
| "Could not reach the model…" | Start LM Studio's server (and on another computer, "Serve on Local Network"), check `LM_STUDIO_BASE_URL` |
| "The free Groq plan is busy…" | Groq's free plan allows only so many requests a minute; wait a minute |
| "…and was stopped." | The run hit a limit (12 model calls, 6 look-ups or 3 minutes); try again, or ask something narrower |
| "Your agent sign-in has ended…" | Sign in again (60 minutes have passed) |
| "Only Analysts can upload invoices." | Sign in as an Analyst |

## 6. Where to see what it did

At the bottom of each result is its **run id**, e.g. `run-3f2a…`. In the application, open **Audit log** and filter by that run id to see every step: each model call (with its tokens), each MCP look-up, each refusal, and the request it sent. Personal data is masked there.

## 7. The scorecard (evaluations)

To check the agent with the **real** models on every test invoice and three questions:

```bash
docker compose down -v && docker compose up -d     # fresh demo data
python -m procure_to_pay_agent.evaluations
```

It signs in as `asha.rao`, runs each case, and checks that the agent cannot approve its own request (AC5). It prints a table and saves it to `procure_to_pay_agent/evaluations/results/scorecard-<date>.md`. The table shows pass/fail, what the agent did, the time, model calls, tokens and run id. Cases are spaced 8 seconds apart for Groq's free plan (`--pause` changes that).

## 8. How it is built (for the curious)

| Part | Folder | What it does |
|---|---|---|
| The page | `procure_to_pay_agent/agent_app/` | One server-rendered page, no JavaScript; CSRF-protected forms |
| The team | `agents/`, `run_graph.py` | Supervisor, Intake, Matching, Exceptions and the question agent, joined by LangGraph |
| The harness | `harness/` | Run limits, model calls with retries, MCP connection, audit steps |
| Guardrails | `guardrails/` | Answer forms, citation check, prompt-injection detector |
| Reading | `reading/` | PDF text, page pictures for the vision model |
| Rules | `reasoning/` | Three-way match, invoice maths, price tolerance, all in code |
| Prompts | `prompts/` | The instructions each agent is given |
| Scorecard | `evaluations/` | The cases and the runner |
