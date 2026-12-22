# How Ocean Air B2B works, step by step

This is the whole workflow in plain words, checked against the code on 2026-12-06. Each step names the button (app) and the file that does the work.

**Start every day on *Today*** (`app/today.py`): one list per person of what is waiting for them (approvals, drafts sent back, approved emails to place in Gmail, Gmail drafts to send and confirm, replies, discount requests, qualified companies nobody has written to yet), each with where to act. A warning shows there if the automatic follow-ups had a problem, such as an expired Gmail connection. Who-is-who for your laptop setup: docs/SETUP-LOCAL.md.

## The six steps

**1 · Find candidates** (*Lead discovery* · `app/discovery.py`)
You choose a source, a city, a language and a company type. The search returns **candidates**: a company, its own website, where it was found and why it may fit. Social pages, online travel agencies, directories, results without a website and do-not-contact domains are skipped. A company already in the app (same website domain) is not added twice; the new sighting is noted as *already known*. Billed Google sources are off until you switch them on, and every search passes a quota guard (`app/discovery_guard.py`). Details: docs/DISCOVERY.md.

**2 · Verify** (*Companies → Research* · `app/research.py`, `app/scoring.py`, `app/matching.py`)
A separate step you start. The app reads up to 5 pages of the company's own website (robots.txt respected) and collects, by code, the published emails (own domain, generic ones like info@ first, at most 4), phone, social links and the website's language. If those pages show no email address, it reads up to 4 more of the same site only for that: contact, legal notice, about and privacy pages. An address on the company's other domain counts when that domain is made of the company's name; data-protection mailboxes (dpo@, privacy@) never do. An address the website hides from programs is not decoded: the app names the page, and a person opens it and adds the address. For companies already researched, **Find missing emails** on the Companies list does this search without AI and scores them again. The language decides the seller (Settings → Language owners): today Amira has all five. A language without an owner goes to the seller with fewer open leads, never to the System Owner. The research step also checks, by DNS lookup only, that each email's domain accepts mail. If an AI key is set, the AI writes a short profile with quotes from the pages; quotes that are not really on the page are dropped. Then a **score** from the rules in `config/scoring.yaml` and the **approved products** that suit the company. The verdict is automatic: *qualified* if every gate passes (website, an email or phone, a travel business, and for Spain/LatAm and Italy it sells trips abroad or already sells one of our regions) and the score is at least 55; otherwise *not_fit*.

**3 · Draft and approve** (*Company → Draft outreach*, *Outreach → My drafts*, *Approval centre* · `app/drafting.py`, `app/messages.py`, `app/approvals.py`)
You create a draft (email, WhatsApp or LinkedIn) in the company's language. *Companies*: tick **one** company and it opens below the list, where you choose the language, draft the first email, change it and approve it without leaving the page; tick **several** to draft one first email each (companies that already have one are skipped, and those marked *not_fit* too unless you tick *Also write to the … marked not fit*) and approve them together under *Just drafted*. The email goes to a named person, else the general or sales address, and to accounts@ or support@ only when there is nothing else; you can change *To* in the draft. Drafts are written by AI or from a native template and mention only approved products. Every column header of the list has a filter (the funnel: city, country, status, score and so on) and sorts when you click its name; the box in the top left corner ticks every company shown, so *City: Dubai* and that box choose all Dubai companies. A company a filter hides is unticked. **Full screen** keeps the filters and the box. The Companies list hides companies whose first email is already drafted, in Gmail Drafts or sent (filter **First email** to see them). A company found by automatic search (OpenStreetMap, Gemini, Places) must be researched before its email can be submitted, so **Research and draft** does both in one click: on the company (*Research and draft the first email*, above its tabs) or for ticked companies (box *Research the … not researched yet first*). Research reads the company's own website: it checks it is a real travel business, usually finds its email address and language, and scores it; a company it finds not to fit is skipped with the reason (open it to draft anyway). For ticked companies you can also choose one **Email language** for the whole batch (Dubai companies usually work in English). Every first email is written for that company alone. The AI gets what the company says on its own website (the pages research stored) and the approved tours with their days, places and highlights; it opens with something concrete the company does, proposes one tour that suits its travellers, and says how OceanAir adapts it. Each statement about the company must quote its website: code checks the quote, asks once for a correction, and refuses the draft if it is still not there. Code also puts in the seller's introduction, the same approved sentence in each language (`INTRODUCES_AS` and `OFFERS_HELP` in `app/language.py`): the name, the Operations Director role when that is the seller's job title in Settings, and the offer to help get the best service at a reasonable price. That sentence is the only wording about price an email may carry without a quotation. A draft that shares 15% or more of its wording with another company's email is written again once, and gets a warning if it still does. Approving catalogue products is optional: approved products only add named examples. Code checks every draft; an **error** blocks it: wrong language, too long, no subject, claims about reviews, awards, availability or partnerships, prices in an AI draft, unapproved products, template leftovers ([NAME], {{first_name}}, TODO), links to other websites in an AI draft (a person's draft gets a warning), an email domain that does not exist or accepts no mail, suppressed address, no email or WhatsApp number, WhatsApp first message without the contact's opt-in, a second first contact to the same company (while another is already waiting for approval, approved, in Gmail Drafts or sent; the first one approved wins, cancel the other), or a discovered company not researched yet. You **submit**; the right person **approves, rejects or asks for changes**. Whoever may approve an email can also do it straight from the draft (*My drafts* or the company page): **Approve → Gmail Drafts**, or **Approve and send** (System Owner), one by one or all ready first emails together. Amira may approve first-contact emails without prices in her languages; everything else needs you (or a VP). Under every first email is its **follow-up**, written by the AI in the same request (or from a template) with a different point about that company. You can change it, or empty it to send none. Approving the email approves the follow-up too. Approval is tied to the exact texts: any edit of either withdraws it.

**4 · Send, decided by a person** (*Outbox* · `app/messages.py`, `app/mail.py`)
Email: as soon as the email is approved, the app puts it in the Gmail Drafts of the seller the company is assigned to (today always Amira), with that seller's name, signature and banners (the partner's name stands beside the Ocean Air logo on each banner), whoever approved it (`AUTO_GMAIL_DRAFT_ON_APPROVE`, on by default). If it cannot (that seller has not connected Gmail, has a role that cannot hold drafts such as VP, or all outreach is stopped), the approval stands and a warning says why; the seller can press **Create Gmail draft** in the Outbox, or the System Owner can press **Put it in ...'s Gmail drafts** there. Only that seller's mailbox is ever used: a draft written while a company belonged to someone else, or to the System Owner, is refused until it is saved again with the right sender. Just before an email is placed or sent in live mode, the app also searches that mailbox's Sent folder: a company already written to from Gmail is recorded and not written to again. A new first-contact email gets its language's approved master header banner (for example *ES · Master header for agencies*) and, when one fits, a second banner for this partner: a destination it already sells, or Dubai for hotels, concierges and other UAE partners. Without a header, the approved banner that best fits the partner leads. Every banner shows the partner's name in the top-right corner (*Para ...*, *Per ...*, *For ...*), added as the email is built (`BANNER_COMPANY_NAME`, on by default); the approved banner file itself never changes. The banner is chosen when the email is written: emails written before a banner was approved get it from the go-live clean-up (*Settings → Live sending*). No website line under the signature unless `COMPANY_WEBSITE` is set. You can change or remove it in *My drafts* before submitting. The app sends nothing itself unless the System Owner has switched on **live sending** (*Settings → Live sending*). Then the Approval centre also shows **Approve and send** (System Owner only): after a confirm box naming the recipient and the mailbox, it sends the email at once from the seller's mailbox, built exactly like the draft (banner, signature, opt-out line), and records it like any sent email. At most `DAILY_EMAIL_LIMIT` (100) a day per mailbox; the stop switch still wins; if Gmail refuses, the approval stands and the Outbox offers **Send now** again. In test mode drafts and sends are addressed to `TEST_EMAIL_ADDRESS` and the subject shows the real recipient; real addresses (`OUTBOUND_MODE=live`) exist only with `APP_ENV=prod`. With a draft, Amira opens Gmail and presses Send, then either of you presses **Check Gmail** in the Outbox (or runs `python -m app.cli check-gmail`): for every email waiting there, the app finds the sent copy, records it on the company's timeline, marks the company *contacted* and plans its follow-up; an email whose draft was deleted in Gmail without being sent is cancelled, so the company is free for a new one. **Take it back** removes one draft from Gmail and returns it to *My drafts*. WhatsApp and LinkedIn: you send from your own app, then press **I sent it**.

**5 · Replies and the follow-up** (*Outreach → Follow-ups and inbox* · `app/inbox.py`, `app/followups.py`)
**Check inbox for replies** is a button (or a CLI command). A reply thread lives only in the mailbox the email was sent from; the System Owner's button checks every seller's mailbox, a seller's button their own. Each reply is recorded and labelled, rules first, then AI: an opt-out or a bounce suppresses the address for ever and cancels the follow-up; an out-of-office is ignored (the follow-up still goes); a real reply marks the company *replied* and cancels it.

The follow-up is automatic. 3 business days after the first email went out (`FOLLOWUP_BUSINESS_DAYS`; no weekends, no 1 and 6 January, 1 May, 25 and 26 December), the app sends it from the same seller's Gmail, in the same conversation. It looks every 30 minutes while it is open, from the first time someone opens it after a start; if it was closed, the follow-up goes on the next business day it is open. `python -m app.cli followups` does one check without the app, for Windows Task Scheduler. Right before sending it reads that Gmail: if the company answered (in the conversation or in a new email), opted out or bounced, or Amira already wrote again by hand, the follow-up is cancelled; if Gmail cannot be read, it waits and *Today* says so. The stop switch and the daily limit apply. **Do not send it** cancels one by hand. A send that Gmail refuses stays in the Outbox for a person and is never repeated by itself.

**Two emails at most.** Until a company replies, the app refuses any third email to it, whatever its kind, counting emails written by hand that it knows of. If they answered by phone, record the call on the company's timeline first.

**6 · Quote and close** (*Deals and quotations* · `app/pricing.py`, `app/deals.py`)
A quotation uses Ocean Air's internal **reference price**, never the public website price. If you enter a lower price, the app calculates the discount and raises a discount request (a reason is required): up to and including 15 % → Amira as Operational Manager (never for her own request); above 15 % → a VP. You have no discount authority. The quote can be submitted only when its discounts are approved; then you (or a VP) approve the quote. The quotation email is a separate commercial message that also needs your approval, then goes through a Gmail draft that you send. Opportunities track bulk deals (a lost one needs a reason); bookings record revenue for the reports.

## Diagram

```mermaid
flowchart TD
    subgraph S1["1 · Find candidates (Lead discovery)"]
        A1["Choose market, city, language, company type"] --> A2{"Source"}
        A2 --> V["Overture Maps<br/>free · no key · start here"]
        A2 --> O["OpenStreetMap<br/>free · no key"]
        A2 --> G["Google Search via Gemini<br/>billed · key + billing + enable flag"]
        A2 --> P["Google Places API<br/>billed · key + billing + enable flag"]
        A2 --> C["CSV import / add manually<br/>free"]
        V & O & G & P --> Q["Quota guard: switched on? under limits? not paused?<br/>one search at a time · pacing · cache or repeat check"]
        Q --> F["Candidates: own website + source URLs + reason"]
        C --> F
        F --> D{"Kept?"}
        D -- "social page, OTA, directory,<br/>no website, do-not-contact" --> X1["Skipped (counted)"]
        D -- "domain already in the app" --> X2["Already known: sighting noted"]
        D -- "new" --> N["New company · research pending"]
    end
    subgraph S2["2 · Verify (Research: a separate step you start)"]
        N --> R1["Read up to 5 pages of its own site<br/>robots.txt respected"]
        R1 --> R2["Code: emails, phone, social links, language<br/>language decides the owner"]
        R2 --> R3["AI (optional): profile with quotes<br/>quotes not on the page are dropped"]
        R3 --> R4["Score (config/scoring.yaml)<br/>+ match approved products"]
        R4 --> R5{"All gates pass<br/>and score ≥ 55?"}
        R5 -- "no" --> NF["not_fit<br/>(add a contact, then Research again)"]
        R5 -- "yes" --> QF["qualified"]
    end
    subgraph S3["3 · Draft and approve"]
        QF --> M1["Draft: email / WhatsApp / LinkedIn<br/>AI or native template · approved products only"]
        M1 --> M2["Code checks"]
        M2 -- "error" --> M3["Edit (new version)"] --> M2
        M2 -- "ok" --> M4["Submit for approval"]
        M4 --> M5{"Right approver decides<br/>Amira: first-contact email, no prices<br/>everything else: Owner or VP"}
        M5 -- "reject / ask for changes" --> M3
        M5 -- "approve" --> M6["Approved<br/>(any later edit withdraws it)"]
    end
    subgraph S4["4 · Send (always by a person)"]
        M6 --> E1{"Channel"}
        E1 -- "email" --> E2["App creates a Gmail DRAFT<br/>test mode: to TEST_EMAIL_ADDRESS"]
        E2 --> E3["Amira presses Send in Gmail"]
        E3 --> E4["Check Gmail<br/>→ timeline, status contacted"]
        E1 -- "WhatsApp / LinkedIn" --> W1["You send it yourself<br/>→ I sent it"]
    end
    subgraph S5["5 · Replies (button) and the follow-up (automatic)"]
        E4 & W1 --> I1["Check inbox for replies"]
        I1 --> I2{"Reply type"}
        I2 -- "opt-out / bounce" --> I3["Suppressed for ever<br/>follow-up cancelled"]
        I2 -- "out of office" --> I4["Ignored; the follow-up still goes"]
        I2 -- "real reply" --> I5["Status replied<br/>follow-up cancelled"]
        E4 -- "no reply after 3 business days" --> FU["One follow-up, sent by the app<br/>(approved with the first email)"]
        FU --> I1
    end
    subgraph S6["6 · Quote and close"]
        I5 --> K1["Quotation at the internal reference price"]
        K1 --> K2{"Price below reference?"}
        K2 -- "yes" --> K3["Discount request with reason<br/>≤ 15 %: Amira · > 15 %: VP"]
        K3 --> K4["Submit quote → Owner or VP approves"]
        K2 -- "no" --> K4
        K4 --> K5["Quotation email: Owner approves<br/>→ Gmail draft → you send"]
        K5 --> K6{"Booked?"}
        K6 -- "yes" --> K7["Record booking and revenue"]
        K6 -- "no" --> K8["Opportunity lost (reason required)"]
    end
```

## Things that are easy to get wrong

* **One switch stops everything** (*Settings → Stop all outreach*, or `python -m app.cli stop-outreach --reason "..."`): while it is on, nothing can be placed in Gmail and no WhatsApp link opens; drafting and approving go on. Anyone who can send may pull it; only the System Owner resumes. Emails already in Gmail Drafts stay there: don't send them.
* **Only the follow-up sends by itself.** Every first email is sent by a person (from Gmail, or with *Approve and send*). Its follow-up goes out alone 3 business days later, and only as the text approved with it.
* **not_fit is a label, not a lock.** Scoring marks the company, but a person can still open it. Most often a lead is *not_fit* only because it had no email or phone: add the contact and press *Research / refresh* to score it again (adding a contact does not re-score by itself).
* **A discovered company must be researched before a first contact.** A company found by Overture Maps, OpenStreetMap, Gemini or Places cannot have a first-contact message submitted until research has read its website (a person-added or CSV company is not blocked).
* **Two approvals for a quotation**: the quote, then the email that carries it.
* **Language decides the owner, not the country**: an Italian-speaking DMC in Dubai is UAE market, Italian language, owned by whoever has Italian (today Amira).
* **New or changed banners need approval** (*Creative assets*: *Load new and changed banners*, then *Approve*). Until then an email that uses one cannot be placed in Gmail or sent. Emails already in Gmail Drafts keep the banners of the day they were placed there: *Settings → Sending → Replace Gmail drafts with the new banners* swaps them (text and approval unchanged; a draft already sent from Gmail is left alone). Editable banner sources: `assets/design/*.pcraft` (PhotoCraft).
* **Brazil writes in two languages.** A Portuguese email is the Portuguese text, then a line *— English version —*, then the same text in English; the opt-out line comes in both. The AI writes both; if you edit the Portuguese, edit the English to match. An email without the English part cannot be submitted. The language and length checks read the Portuguese part only.
* **Changing a language's owner** (Settings → Language owners, box ticked) also moves that language's companies nobody has written to yet and their unsubmitted drafts. Contacted companies stay with their seller, because their email thread lives in that seller's mailbox.
* **Export for review:** *Companies → Download … (CSV)* or `python -m app.cli export-leads leads.csv` gives every company with the reason it fits (score breakdown), what it sells, evidence links and the email-domain check. Internal use only.
