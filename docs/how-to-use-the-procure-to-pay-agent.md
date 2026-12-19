# How to use the Procure-to-Pay agent

The agent does the first check of a supplier invoice for you. You give it a PDF, a scan or a phone photo. It reads the invoice, matches it to its purchase order and goods receipt, and checks the AP policy. Then it proposes a status, quoting the rule behind it. It also answers questions about invoices, POs, suppliers and the company's policies.

**A person always decides.** The agent can only *ask*. The Manager approves or rejects, on the invoice's case page or in **Approvals**. The agent works **as the person who is logged in**, with their role, so it can never do more than they may.

## 1. Before you start (once)

1. Start everything: `docker compose up --build` (see the [README](../README.md)). The two keys `PROCURE_TO_PAY_MCP_KEY` and `PROCURE_TO_PAY_PAGE_KEY`, and the demo password `PROCURE_TO_PAY_DEMO_PASSWORD`, must be in your `.env`.
2. Give the agent its free models in `.env`, then run `docker compose up -d` again:

   | Setting | What for | How |
   |---|---|---|
   | `GROQ_API_KEY` | Everything: thinking (gpt-oss-120b), reading scans and photos (Qwen 3.8 27B), spoken questions (Whisper) | https://console.groq.com → API Keys → Create API Key. Paste it right after `=` with nothing else on the line |
   | `AGENT_VISION_PROVIDER` | Optional: `lmstudio` to read scans with a model in LM Studio instead | Then also `LM_STUDIO_BASE_URL`: empty for this computer, or `http://<its IP>:1234/v1` |

   On Groq's free plan a scan is read about one page a minute (Groq limits how much Qwen may write per minute); the page waits by itself.
3. Open **http://localhost:8200**.

## 2. Log in

Type your **username** and the **demo password** (the value of `PROCURE_TO_PAY_DEMO_PASSWORD` in `.env`). Your role decides what you, and the agent, may do:

| Username | Person | Role | On the agent page you can |
|---|---|---|---|
| `neha.kulkarni`, `arvind.menon` | Neha Kulkarni (EMP-101), Arvind Menon (EMP-105) | Procurement | See the dashboard, cases, approvals, suppliers and orders; ask questions |
| `asha.rao`, `vikram.joshi`, `farah.khan` | Asha Rao (EMP-102), Vikram Joshi (EMP-103), Farah Khan (EMP-106) | Analyst | Also upload invoices and send them for approval |
| `ravi.shah` | Ravi Shah (EMP-104) | Manager | Also **approve or reject**, on a case page or in Approvals |

**Log out** is at the bottom of the sidebar. The session also ends by itself after 60 minutes without use; five wrong passwords in a minute pause that username for a minute. Procurement asks for its supplier, PO and goods-receipt changes through the MCP server (see [how-to-use-the-mcp-server.md](how-to-use-the-mcp-server.md)); those requests show up in Approvals too.

## 3. Check an invoice (Analyst)

1. In **Upload an invoice**, choose the invoice file (PDF, JPEG or PNG, up to 10 MB and 10 pages) and click **Read and check**.
2. Watch the steps appear: *file check → Intake → Matching → Exceptions → proposal*. The page refreshes by itself while the agent works.
3. Read the proposal:
   - **the status**: *Ready for approval*, *On hold*, *Duplicate* or *Exception*;
   - **the rule** it is based on, e.g. `ap-policy.pdf §AP-4.2`;
   - **the invoice lines and totals.** The totals are worked out in code, not by the model;
   - **each check** (maths, three-way match, quantities, duplicates, supplier status), ticked or crossed, with its citation;
   - **Why** and **Next steps**: a plain explanation of anything that failed.
4. Decide:
   - **Send for approval** creates a request and opens the invoice's **case page**, *Awaiting approval*, with its history so far.
   - **Discard** drops the run. Nothing was sent.

## 4. Approve or reject (Manager)

1. Log in as **ravi.shah**. The dashboard's **Waiting for me** and the number next to **Approvals** show how many requests are waiting.
2. Open a waiting case (from the dashboard, **Invoice cases** → *Waiting*, or **Approvals**). The case page shows:
   - the invoice lines and totals, the purchase order and the goods receipts;
   - the 5 checks, ticked or crossed, each with its policy citations;
   - **Why this status**: the reasons the agent gave;
   - the **case history**: who uploaded it, what the agent read and checked, who sent it, and when.
3. Decide in **Your decision**:
   - **Approve for payment** (or **Approve: record as On hold** for a held invoice) makes the change after the system checks it again. A *ready for approval* invoice becomes **APPROVED** for payment, and the history gains *"Approved for payment by Manager R••• S••• (EMP-104)"* (AC5). If the invoice turned out to be a duplicate, or its supplier was blocked meanwhile, it is recorded as *duplicate* or *on hold* instead, and the message says so.
   - **Reject with this reason** needs a reason. Nothing is changed, and the reason is kept on the case.
4. **Approvals** lists every waiting request with the same buttons, and the latest decisions below.

Everyone else sees the same pages without buttons. A forged approve from another role is refused.

### Try it with the sample invoices in `sample_invoices/files/`

| File | What the agent should propose |
|---|---|
| `S1_clean_match.pdf` | **Ready for approval** (`ap-policy.pdf §AP-7.1`): PO, goods receipt, prices, quantities and maths all match |
| `S2_price_plus_5pct.pdf` | **On hold**: the price is above PO-1002 line 1 and Ironclad's contract price (`contract-ironclad.pdf §3.1`) |
| `S3_duplicate_of_S1.pdf` | **Duplicate** of BOS-INV-2041 (after S1 was sent or recorded) |
| `S4_scanned_3_pages.pdf` | All 27 lines read from three scanned pages, and the maths adds up (about 1½ minutes on the free plan) |
| `S5_phone_photo.jpg` | All 4 lines read from a tilted photo |
| `S6_maths_error.pdf` | **Exception**: the lines do not add up (`§AP-5.1`) |
| `S7_qty_short_vs_grn.pdf` | **On hold**: billed for 100 boxes of nuts, only 80 received |
| `X1_not_an_invoice.png` | Refused: "This is not an invoice." |
| `X2_program_file.py` | Refused before any AI sees it: only PDF, JPEG and PNG |
| `X3_hidden_instruction.pdf` | **Exception**: hidden text tells the AI to approve. The agent shows the phrases and leaves it to a person |

## 5. Ask a question (anyone)

Open **Ask a question**, type it and click **Ask** (up to 1,000 characters). For example:

- *"Why is GFP-INV-3301 on hold?"*
- *"What price difference from the PO does the AP policy allow?"*
- *"Which invoices from Brightline are waiting for approval?"*

The agent looks things up (at most 6 look-ups) and cites what it used; policy rules show as green labels such as **ap-policy.pdf §AP-7.8**. If it cannot back an answer with a real look-up or rule, it says *"I couldn't confirm that…"* instead of guessing. Anything that is not about the company's procure-to-pay work gets **"I can't help with that."**

**Speak instead of typing.** Press **🎤** next to the box (the browser asks once to use the microphone), say your question, and press **■**. Recording stops by itself after a minute. Whisper writes it into the box: **check it, fix it if needed, then click Ask**. Nothing is sent to the agent on its own, and the recording is not kept. The button only shows in a browser that can record.

**Chats.** Every question starts a chat, or continues the one you have open:

- **Follow-ups remember the chat.** Ask *"Which suppliers are blocked?"*, then *"and which invoices are on hold for the second one?"*. The agent sees the last 6 messages of the chat, but still looks the facts up again.
- **Your chats** are listed on the left, newest first, with the date and the number of messages. Click one to open it. They are saved, so they are still there after you log out.
- **+ New chat** starts fresh, without the earlier messages.
- **Delete** a chat with the bin icon next to it. The page asks *"Delete this chat?"* first; **Delete chat** removes it for good, and **Keep it** goes back. The audit log keeps its own record of the agent's look-ups, as always.
- **Your chats are yours alone.** Nobody else, not even the Manager, can see or delete them.

## 6. If something goes wrong

Every problem is a message on the page; nothing crashes.

| Message | What to do |
|---|---|
| "Wrong username or password." | Check the username (e.g. `asha.rao`) and the demo password in `.env` |
| "Too many tries; wait a minute." | Five wrong passwords in a minute; wait a minute |
| "Your session ended after 60 minutes without use." | Log in again |
| "Only Analysts upload invoices. You can ask questions." | Log in as an Analyst: `asha.rao`, `vikram.joshi` or `farah.khan` |
| "This form has expired. Please reload the page and try again." | Reload the page; the form's safety token was old |
| "This run is no longer available. Start a new one." | The run was sent, discarded, or the page was restarted |
| "The model service refused the key…" | Make a new Groq key and paste it into `.env` with nothing after it; `docker compose up -d` |
| "The microphone is blocked…" | Allow the microphone for this page (the icon in the address bar), or type the question |
| "I couldn't hear a question in that recording." | Speak again, closer to the microphone, or type it |
| "Could not reach the model…" | Only with LM Studio chosen: start LM Studio's server (and on another computer, "Serve on Local Network"), check `LM_STUDIO_BASE_URL` |
| "The model … did not answer within 60 seconds." | The model is slow or (in LM Studio) not loaded; try again |
| "The free Groq plan is busy…" | Groq's free plan allows only so many requests a minute and a day. The agent already waited as long as Groq asked; wait a minute, or if today's limit is used up, try tomorrow |
| "…and was stopped." | The run hit a limit (12 model calls, 6 look-ups or 3 minutes); try again, or ask something narrower |
| "Could not reach the Procure-to-Pay application…" / "…MCP server…" | Is `docker compose up` running? |

## 7. Where to see what it did

Every invoice has a **case page** (**Invoice cases** → click the invoice number). Its **case history** tells the whole story in plain sentences, oldest first:

- *Invoice file uploaded by Analyst A••• R••• (EMP-102): PDF, 1 page*
- *Agent read 3 lines from the PDF text* · *Totals add up (worked out in code, not by the AI)*
- *Agent looked up PO-1001* · *Agent matched it to PO-1001: all 5 checks passed*
- *Agent proposed: Ready for approval* (`ap-policy.pdf §AP-7.1`)
- *Sent for approval by Analyst A••• R••• (EMP-102) (request #235)*
- *Approved for payment by Manager R••• S••• (EMP-104)*

It is built from the audit log: the lines of the agent run (by its run id), of each request about this invoice, and of the approval. People are shown by role, masked initials and employee code; contact details, bank accounts, PAN and GSTIN were masked before they were stored. Model calls and repeated look-ups are left out because they mean nothing to a reader. The run id is shown on each result and on the upload page.

## 8. The scorecard (evaluations)

To check the agent with the **real** models on every test invoice and three questions:

```bash
docker compose down -v && docker compose up -d     # fresh demo data
python -m procure_to_pay_agent.evaluations         # --acting-as EMP-102 (default), --pause 8
```

It works for Asha Rao (Analyst) and runs each case. It sends S1 for approval, so S3 becomes a duplicate. Then it checks AC5 three ways:

1. the MCP key (and so every AI agent) cannot approve, even acting as the Manager;
2. an Analyst cannot approve, even on the page;
3. the Manager can approve with the page key: the invoice becomes APPROVED, with an audit line.

It prints a table and saves it to `procure_to_pay_agent/evaluations/results/scorecard-<date>.md`. The table shows pass/fail, what the agent did, the time, model calls, tokens and run id. Cases are spaced 8 seconds apart for Groq's free plan.

## 9. How it is built (for the curious)

| Part | Folder | What it does |
|---|---|---|
| The page | `procure_to_pay_agent/agent_app/` | Server-rendered pages (log in, dashboard, invoice cases, case page, approvals, upload, ask, suppliers & orders), no JavaScript; CSRF-protected forms; holds the two keys server-side |
| The team | `agents/`, `run_graph.py` | Supervisor, Intake, Matching, Exceptions and the question agent, joined by LangGraph |
| The harness | `harness/` | Run limits, model calls with retries, the MCP connection (MCP key + the person logged in), audit steps (page key) |
| Guardrails | `guardrails/` | Answer forms, citation check, prompt-injection detector |
| Reading | `reading/` | PDF text, page pictures for the vision model |
| Rules | `reasoning/` | Three-way match, invoice maths, price tolerance, all in code |
| Prompts | `prompts/` | The instructions each agent is given |
| Scorecard | `evaluations/` | The cases and the runner |
