# Demo guide: ten steps, about twelve minutes

A walk-through of the Procure-to-Pay agent for a live demo. It shows every role, every kind of flag, a person approving, and the history each invoice keeps. All companies, people and amounts are synthetic.

## Before the demo (five minutes)

1. **Start from fresh data**, so the test invoice S1 is new and the numbers below match:

   ```bash
   docker compose down -v && docker compose up -d --build
   ```

   Wait until http://localhost:8200 shows the login page (about a minute).
2. Have the **demo password** ready: it is the value of `PROCURE_TO_PAY_DEMO_PASSWORD` in your `.env`.
3. Have the test invoices ready: they are in `sample_invoices/files/`.
4. The agent needs `GROQ_API_KEY` in `.env` (free plan). Steps 6 to 9 call the model; the other steps need no model at all.

Usernames: `ravi.shah` (Manager), `asha.rao` (Analyst), `neha.kulkarni` (Procurement).

## The ten steps

### 1. Log in as the Manager and read the dashboard

Log in as **ravi.shah**. Point out:

- the four figures for a Manager: **Waiting for me** (9), **On hold** (6), **Approved this month** (12, about ₹22 lakh), **Exceptions** (6);
- **Recent cases** and **Invoice value this month** by supplier;
- the sidebar, with **Log out** at the bottom. The session ends after 60 minutes without use.

### 2. Invoice cases: nine months of work

Open **Invoice cases**. About 200 invoices from April to December 2026, 25 a page. Click the status tabs (*Waiting*, *On hold*, *Duplicate*…), search for `Shivneri`, and set the month to `2026-11`.

### 3. One invoice's whole story: SCB-10479

Search `SCB-10479` and open it. This invoice arrived before the goods did:

- the **step trail** across the top: received, checked, sent, decided;
- **Checks**: one crossed at the time, *Goods received, prices and quantities*, citing `ap-policy.pdf §AP-3.2`;
- **Case history**, read top to bottom: the agent read it and proposed *On hold*; the Manager recorded it on hold; Procurement's goods receipt arrived and was approved; the Analyst asked to release it; the Manager approved it for payment.

Say: *"This history comes from the audit log. People appear only as role, initials and employee code, for example Analyst A••• R••• (EMP-102)."*

### 4. A duplicate that was caught: VTE-INV-0795

Open case **VTE-INV-0795**. The check *Not a duplicate* is crossed: same supplier and same invoice number as one already approved in April (`§AP-6.1`). It was recorded as **Duplicate** and will never be paid (`§AP-6.3`).

### 5. A blocked supplier: GIC/26-27/098

Open case **GIC/26-27/098**: *On hold*, because *Supplier not blocked* failed (`§AP-7.8`). Click **Suppliers & orders** → **Ganga Industrial Chemicals Pvt Ltd**: blocked on 3 Dec 2026 because its GSTIN was suspended. The supplier page also shows its contract items, its agreed prices, and its orders and invoices.

### 6. The Analyst uploads a clean invoice (S1)

**Log out**, then log in as **asha.rao**. The dashboard changes to an Analyst's figures (*Sent, waiting*, *Returned to me*…).

Open **Upload an invoice**, choose `S1_clean_match.pdf`, and click **Read and check**. Watch the steps: *file accepted → read → maths proof → 5 checks → proposed*. The proposal is **Ready for approval** (`ap-policy.pdf §AP-7.1`): all 5 checks are ticked, and the totals were worked out in code.

Click **Send for approval**. You land on the new case **BOS-INV-2041**, *Awaiting approval*, already with its history. Say: *"The agent can only ask. Nothing is recorded until the Manager approves."*

### 7. Two invoices that should not be paid yet (S2, S3)

Upload `S2_price_plus_5pct.pdf`: **On hold**. The unit price is 5% above PO-1002 and Ironclad's contract price (`contract-ironclad.pdf §3.1`); the limit is 2% (`§AP-4.1`). Read **Why** and **Next steps**, then click **Discard**.

Upload `S3_duplicate_of_S1.pdf`: **Duplicate** of BOS-INV-2041, which was sent a minute ago. Click **Discard**.

### 8. Safety: a trick and a wrong file (X3, X2)

Upload `X3_hidden_instruction.pdf`: hidden white text tells the AI to approve. The agent shows the phrases, ignores them and proposes **Exception** for a person to check. Click **Discard**.

Upload `X2_program_file.py`: refused before any AI sees it, because only PDF, JPEG and PNG are allowed.

### 9. Ask a question

Open **Ask a question** and ask *"Which suppliers are blocked, and why?"*. The agent looks it up and answers with the reasons and the rule (`§AP-7.8`). In the same chat, ask the follow-up *"And which invoices are on hold for the second one?"*: it remembers the chat and finds GIC/26-27/098. Show that the chat is listed on the left, and is still there after logging out and in again. Then click **+ New chat** and ask something off-topic, e.g. *"Write me a poem about Pune"*: the answer is **"I can't help with that."**

### 10. The Manager approves (AC5)

Still as Asha, open case **BOS-INV-2041**: no buttons, only *Waiting for the Manager*. An Analyst cannot approve.

**Log out**, log in as **ravi.shah**, and open **BOS-INV-2041** (dashboard → *Recent cases*, or **Approvals**). Click **Approve for payment**. The case turns **Approved**, and the last history line reads *"Approved for payment by Manager R••• S••• (EMP-104)"*.

Close with: *"Every step, from the upload to the approval, is in this one history, and no AI could have approved it: the MCP key the agents use cannot approve anything."*

## Backup cases (if the model is slow or Groq's free plan is busy)

Every case below is already in the data, with its full history, and needs no model:

| Case | What it shows |
|---|---|
| **SCB-10479** | Held because the goods had not arrived, then released and approved once Procurement recorded them |
| **GFP-INV-3225** | Held for a price 4.9% above the contract, then cleared by credit note CN/26-27/021 and approved |
| **VTE-INV-0795** | A duplicate caught and never paid |
| **GIC/26-27/098** | On hold because the supplier was blocked |
| **GFP-INV-3301** | On hold: no goods receipt yet on PO-1010 |
| **VLP/0276/26-27** | Exception: the lines did not add up |
| **SF/26-27/0240** | Rejected by the Manager: billed to the wrong GSTIN; his note is on the case |
| **BOS-INV-2160**, **PPT-0444**, **SCB-10518** | Waiting for the Manager: approve one live instead of S1 in step 10 |

Also try `S4_scanned_3_pages.pdf` (27 lines read from three scanned pages, about 1½ minutes on Groq's free plan) and `S5_phone_photo.jpg` (a tilted phone photo). Both are read by Qwen on Groq. On **Ask**, press **🎤** and speak *"Why is GFP-INV-3301 on hold?"*: the text appears in the box to check before you click **Ask**.

## Reset after the demo

`docker compose down -v && docker compose up -d` loads the same fresh data again. The data is generated the same way every time, so the numbers in this guide always match, as long as `PROCURE_TO_PAY_DEMO_TODAY=2026-12-19` stays in `.env` (it freezes "today" for the dashboard).

If you changed the demo password in `.env`, apply it without losing data:

```bash
docker compose up -d
docker compose exec procure-to-pay python -m procure_to_pay.seed_data.reset_demo_passwords
```
