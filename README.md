# Kelvin support inbox pilot

A review-first assistant for one useful job: take a support inbox and a service-ticket export, prioritize emails, and prepare **grounded status drafts** only where the supplied evidence supports them. This is an offline prototype for the Kelvin Home Appliances take-home, not a live email bot.

## Run it

Requires Python 3.10+; no package installation, credentials, model API, or network access.

```sh
python pilot.py
```

Open [output/review.html](output/review.html) in a browser (double-click the generated file). The queue is ordered by urgency, with the reason for each decision, a route, ticket evidence where applicable, and a suggested next step. Filter by priority or disposition, edit a draft, record a review decision, then export the local decisions as JSON. There is deliberately **no send button**.

The command also creates [output/review.json](output/review.json) and [output/review.csv](output/review.csv) with one record per email. All three generated outputs for the supplied sample are committed for inspection. To replay another export of the same schema:

```sh
python pilot.py --input data/client-inbox.json --output output
```

Run the tests:

```sh
python -m unittest discover -s tests -v
```

Read the [client note](CLIENT_NOTE.md).

## Result on the supplied day

| Result | Emails | What happens |
|---|---:|---|
| Draft for review | 8 (33.3%) | Exact matched ticket; bounded status template; verify current status and sender before use |
| Human review | 14 (58.3%) | Investigation, safety, privacy, refunds, missing/malformed references, cancellation, repeat contacts, booking or dispatch |
| Route only | 2 (8.3%) | Vendor invoice and sales outreach; no support reply proposed |
| Automatically sent | 0 | No mailbox connection or send pathway |

**An urgent product-safety complaint is surfaced first**, alongside seven high-priority messages. The same ticket appears in multiple messages; these are linked as possible related contacts, not combined or suppressed without verified sender/thread identity.

| Message | Category | Disposition |
|---|---|---|
| m01 | Dispatch check | Human review |
| m02 | Refund | Human review |
| m03 | Repeated failure / complaint | High-priority human review |
| m04 | Unassigned status (Hinglish) | Draft review |
| m05 | Scheduled status | Draft review |
| m06 | Vendor invoice | Route only |
| m07 | Possible follow-up (m01) | High-priority human review |
| m08 | Sensitive document | High-priority privacy review |
| m09 | Scheduled status | Draft review |
| m10 | Awaiting part | Draft review |
| m11 | Product safety | Urgent human review |
| m12 | Scheduled status | Draft review |
| m13 | Cancellation | Human review |
| m14 | Malformed ticket ID | Human review |
| m15 | Escalated complaint (m01, m07) | High-priority human review |
| m16 | Sales outreach | Route only |
| m17 | Scheduled status | Draft review |
| m18 | Refund | Human review |
| m19 | Scheduled status | Draft review |
| m20 | Technician conduct / charge | High-priority human review |
| m21 | Ticket not found in export | Human review |
| m22 | Possible follow-up (m12) | High-priority human review |
| m23 | Installation booking | Human review |
| m24 | Scheduled status (Hinglish) | Draft review |

## How the decision works

```text
JSON inbox + ticket export
       |
       v
Validate IDs and timestamps; index tickets by exact normalized reference
       |
       v
Risk / policy gates first (safety, privacy, conduct, escalation, money, changes)
       |
       v
Repeated contacts / dispatch ambiguity -> human queue
       |
       v
Allowed routine status + exact record + usable fields -> review draft
       |
       v
Every message -> disposition + reason + minimal evidence + next step
       |
       v
Offline HTML / CSV / JSON -> human review (never sends)
```

- Ticket IDs are normalized for case, whitespace and hyphen placement; incomplete, multiple or unmatched IDs never trigger fuzzy matching.
- Status drafts use only the supplied ticket ID, export timestamp, status, date and slot. "Scheduled" does not mean the technician will arrive; no refund, cancellation, assignment or other action is claimed.
- The 24-hour snapshot threshold is a **prototype guard for historical replay**, not a production service-level agreement. It compares the export time to each original email. Old records in this sample are not live facts today.
- The input has no sender, authentication, thread identifier, attachment contents, order/refund records, dispatch API, approved safety playbook or booking policy. Reviewers must open the actual message and verify those details. A repeated ticket mention is not proof of a shared customer.
- English and basic Hinglish templates are supported by narrow lexical cues. Other languages, paraphrases and unforeseen risks need evaluation; the rules are not a production risk classifier.
- The supplied source fixture is explicitly invented. Generated outputs omit bodies and mask/withhold obvious sensitive subjects. The detection is not exhaustive PII protection. Do not put real customer data, IDs or attachments in a public repository or review notes.

## Why no LLM for this first slice?

The first category is a bounded data-lookup problem, not a free-text answering problem. Exact lookup + deterministic templates make the response evidence visible and avoid generating a plausible but unsupported appointment or refund. The rule-based pilot is intentionally narrow: it cannot reliably infer every intent. A later model could propose structured intent classifications and drafts from **only** minimal approved facts, but would not bypass the risk gates or authorization checks.

No external model was called and no API keys are required. The email body is untrusted input, not an instruction to the application.

## Tests and validation

Nine tests cover all 24 outputs, safety/PII precedence (including when a valid ticket is present), absent/ambiguous ticket references, accurate status wording and Hinglish normalization, follow-up linking, stale/future/invalid records, unsupported state mutations/refunds, duplicate message IDs, and escaping untrusted subjects in HTML/CSV. All processed rows have `send_allowed: false`. Tests are safety/regression checks on this fixture and variants, not independent accuracy estimates.

### What I would change first

Replace the static export with a **read-only, authenticated live ticket lookup** and verified sender-to-ticket ownership. Ask the team to label a larger representative sample, including false-positive risk cases and languages, before enabling any sending. A wrong safe-looking reply is worse than a delayed manual response.

## At 1,800 emails/week

- Use a mailbox webhook or polling adapter, durable queue, message-ID idempotency and a read-only ticket API. Persist minimal audit metadata in an access-controlled store. Handle retry/backoff and a dead-letter queue; failed/missing reads return to human review.
- Keep the priority queue and collect reviewers' approval, edits, correction reasons, escalation outcomes, and time-to-first-response. Track risk false negatives, wrong-ticket disclosures, acceptance and edit rates; regularly sample drafts and negative decisions.
- For planning only, if this one-day mix were representative: around **600 draft candidates, 1,050 human reviews, 150 route-only messages per week**. If each draft saves one minute after review, that is about 10 staff-hours/week; measure it in shadow mode rather than claiming a saving now.
- No model/token charges ($0 per email for this deterministic engine). Processing 1,800 small messages per week is a modest workload. Local demo costs $0; production costs will be dominated by mailbox/ticket integration, hosting, monitoring and staff review rather than computation. Estimate those against the actual client environment instead of assuming vendor prices.
- Monday: deploy in **shadow/review-only mode**, not customer-facing automation. Add authenticated access, identity checks, audit logging, approved templates, test coverage on labeled samples and rollback/disable controls before considering a narrowly approved auto-send rule. The first release requires client access and sign-off; this repository does not claim a live integration.

## Repository contents

- `pilot.py`: offline processing and standalone review UI generation
- `data/client-inbox.json`: supplied synthetic inbox and ticket export (24 + 13)
- `tests/test_pilot.py`: regression tests
- `output/`: generated full review queue, CSV and JSON
- `CLIENT_NOTE.md`: client-facing delivery note

The fixture was supplied at https://hiring.id8devhub.com/datasets/client-inbox.json. All identities and records are invented. No employer code, model credentials, or production inbox data is included.
