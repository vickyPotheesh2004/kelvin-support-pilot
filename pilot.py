"""Kelvin support inbox pilot: deterministic, offline and review-only.

Run: python pilot.py
No network calls, customer identity assumptions, or write-back to tickets.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
REFERENCE = re.compile(r"\bSR(?:\s*-\s*|\s+)(\d+)\b", re.I)
VALID_TICKET = re.compile(r"SR-\d{5}\Z")
# A case-insensitive match is deliberately narrow; no typo correction or guessing.
SAFETY = re.compile(r"\b(?:burning|smoke|sparks?|fire|electric(?:al)? shock|electrocut\w*|gas leak|overheat\w*)\b", re.I)
SENSITIVE = re.compile(r"\b(?:aadhaar|aadhar|passport|pan card|otp|credit card|debit card|bank account|identity document)\b|(?<!\d)\d{4}[ -]\d{4}[ -]\d{4}(?!\d)", re.I)
CONDUCT = re.compile(r"\b(?:rude|harass\w*|bribe|misconduct|threaten\w*|extra in cash|fraud)\b", re.I)
COMPLAINT = re.compile(r"\b(?:consumer forum|legal action|third visit|leaking again|very disappointed|third mail)\b", re.I)
REFUND = re.compile(r"\b(?:refund|money back|returned)\b", re.I)
CANCEL = re.compile(r"\b(?:cancel|cancellation)\b", re.I)
VENDOR = re.compile(r"\b(?:payment reminder|invoice\s+\d+.*overdue|compressor spares)\b", re.I | re.S)
SALES = re.compile(r"\b(?:partnership|customer support platform|show you how we can)\b", re.I)
REPEAT = re.compile(r"\b(?:following up|follow.up|earlier mail|third mail|again)\b|^re:", re.I)
DISPATCH = re.compile(r"\b(?:nobody has called|still nobody|no one has called|not arrived|technician.*late)\b", re.I)
STATUS_QUERY = re.compile(r"\b(?:status|scheduled|schedule|date|when|tomorrow|technician|visit|kab|update)\b", re.I)
INSTALL = re.compile(r"\b(?:installation|install)\b", re.I)

def redact_subject(subject: str) -> str:
    """Output only a subject, with obvious identifiers masked; no raw body."""
    text = re.sub(r"(?<!\d)\d{4}[ -]\d{4}[ -]\d{4}(?!\d)", "[REDACTED ID]", subject)
    text = re.sub(r"(?:\+?91[ -]?)?\b\d{5}[ -]?\d{5}\b", "[REDACTED PHONE]", text)
    text = re.sub(r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", "[REDACTED EMAIL]", text, flags=re.I)
    return text


def normalize_refs(text: str) -> tuple[list[str], bool]:
    tokens = list(dict.fromkeys(REFERENCE.findall(text)))
    malformed = any(len(digits) != 5 for digits in tokens)
    return [f"SR-{digits}" for digits in tokens if len(digits) == 5], malformed


def parse_time(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timestamps must include a time-zone offset")
    return timestamp


def index_tickets(tickets: list[dict]) -> dict[str, dict]:
    index = {}
    for ticket in tickets:
        key = ticket["ticket"].upper()
        if not VALID_TICKET.fullmatch(key) or key in index:
            raise ValueError(f"Invalid or duplicate service ticket identifier: {key}")
        index[key] = ticket
    return index


def status_evidence(ticket: dict | None, as_of: str) -> dict | None:
    if not ticket:
        return None
    # Only fields actually needed for this task; do not copy the whole record.
    return {
        "source": "open_tickets_export",
        "exported_at": as_of,
        "ticket": ticket["ticket"],
        "status": ticket["status"],
        "visit_date": ticket.get("visit_date"),
        "slot": ticket.get("slot"),
    }


def draft_status(ticket: dict, snapshot: datetime, received: datetime, hindi: bool) -> str | None:
    """Allowlisted status templates. Date/slot must be well formed and not elapsed
    at historical message time. Even supported drafts require human verification.
    """
    key, state = ticket["ticket"], ticket["status"]
    stamp = snapshot.strftime("%d %b %Y, %H:%M %z")
    slot_zone = "IST" if snapshot.utcoffset() == timedelta(hours=5, minutes=30) else snapshot.strftime("UTC%z")
    prefix = f"Hello, thank you for contacting Kelvin. Our service record as of {stamp} shows that {key} "
    hp = f"Namaste, Kelvin se sampark karne ke liye dhanyavaad. {stamp} ke service record ke mutabik {key} "
    if state == "scheduled":
        raw_day, slot = ticket.get("visit_date"), ticket.get("slot")
        if not isinstance(raw_day, str) or not isinstance(slot, str):
            return None
        try:
            visit = date.fromisoformat(raw_day)
            if visit.isoformat() != raw_day or not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", slot):
                return None
            start, end = [datetime.strptime(part, "%H:%M").time() for part in slot.split("-")]
            if start >= end:
                return None
            end_time = datetime.combine(visit, end, tzinfo=snapshot.tzinfo)
        except ValueError:
            return None
        if received >= end_time:
            return None
        day = visit.strftime("%d %b %Y")
        if hindi:
            return hp + f"ki visit {day} ko {slot} {slot_zone} ke liye scheduled hai. Yeh record ki jaankari hai, live confirmation ya arrival guarantee nahi. Kelvin Support."
        return prefix + f"is scheduled for {day}, {slot} {slot_zone}. This is the recorded appointment window, not a live arrival confirmation. Kelvin Support."
    if state in {"awaiting_part", "unassigned"} and (ticket.get("visit_date") is not None or ticket.get("slot") is not None):
        return None  # contradictory snapshot; require manual reconciliation
    if state == "awaiting_part":
        if hindi:
            return hp + "mein part ka intezar hai. Record mein visit ki date ya slot confirm nahi hai. Kelvin Support."
        return prefix + "is awaiting a part. There is no confirmed visit date or time in this record. Kelvin Support."
    if state == "unassigned":
        if hindi:
            return hp + "par abhi technician assign nahi hua hai. Record mein visit ki date ya slot confirm nahi hai. Deri ke liye khed hai. Kelvin Support."
        return prefix + "has not been assigned to a technician. There is no confirmed visit date or time in this record. We're sorry for the wait. Kelvin Support."
    return None


def run_pilot(dataset: dict) -> list[dict[str, Any]]:
    inbox = dataset["inbox"]
    export = dataset["open_tickets_export"]
    snapshot = parse_time(export["exported_at"])
    index = index_tickets(export["tickets"])
    seen_messages: set[str] = set()
    prior_by_ticket: dict[str, list[str]] = defaultdict(list)
    rows = []

    # A repeat means an earlier mention of the same exact ticket, not a confirmed
    # conversation or verified customer. Process chronologically, including ties.
    for message in sorted(inbox, key=lambda m: (parse_time(m["received"]), m["id"])):
        mid = message["id"]
        if mid in seen_messages:
            raise ValueError(f"Duplicate message ID: {mid}")
        seen_messages.add(mid)
        received = parse_time(message["received"])
        source_text = message["subject"] + "\n" + message["body"]
        refs, malformed = normalize_refs(source_text)
        key = refs[0] if len(refs) == 1 and not malformed else None
        ticket = index.get(key) if key else None
        related = list(prior_by_ticket[key]) if key else []
        if key:
            prior_by_ticket[key].append(mid)

        age_hours = round((received - snapshot).total_seconds() / 3600, 2)
        sensitive = bool(SENSITIVE.search(source_text))
        # Safety and policy gates run BEFORE status lookup is used for drafting.
        draft = None
        action = "human_review"
        priority = "normal"
        route = "Customer support"
        category = "other"
        reason = "No supported routine intent matched."
        next_step = "Read the original email and resolve manually."
        if SAFETY.search(source_text):
            category, priority, route = "product_safety", "urgent", "Product safety / support lead"
            reason = "Possible appliance electrical/fire hazard; a routine status reply would be unsafe."
            next_step = "Prioritize immediately; use the approved product-safety process. Verify the customer's condition and appliance details before offering advice."
        elif sensitive:
            category, priority, route = "sensitive_document", "high", "Privacy / warranty team"
            reason = "Possible government ID or sensitive document; raw content is not reproduced in this output."
            next_step = "Restrict access; confirm whether the document is necessary and use an approved secure collection channel."
        elif CONDUCT.search(source_text):
            category, priority, route = "technician_conduct", "high", "Support lead / field-service investigations"
            reason = "Possible misconduct or unauthorized charge; ticket status does not resolve this complaint."
            next_step = "Investigate the reported conduct and charges; do not claim a policy or refund without verification."
        elif COMPLAINT.search(source_text):
            category, priority, route = "escalated_complaint", "high", "Support lead"
            reason = "Repeated failure, strong dissatisfaction or explicit complaint escalation."
            next_step = "Review service history and prior contacts, assign an owner and agree the next update; do not promise a resolution date."
        elif VENDOR.search(source_text):
            category, action, priority, route = "vendor_invoice", "route_only", "non_support", "Accounts payable"
            reason = "Supplier payment reminder, not consumer support."
            next_step = "Forward internally to the appropriate accounts owner after verifying provenance. No customer reply suggested."
        elif SALES.search(source_text):
            category, action, priority, route = "sales_outreach", "route_only", "non_support", "Business development / inbox owner"
            reason = "Unsolicited sales or partnership inquiry."
            next_step = "Route or archive according to policy; no support reply suggested."
        elif REFUND.search(source_text):
            category, route = "refund_request", "Orders / refunds"
            reason = "Service-ticket export does not contain order, returns or payment state."
            next_step = "Verify the customer and order in the commerce/payment system; do not invent refund status or timing."
        elif CANCEL.search(source_text):
            category, route = "cancellation", "Field service"
            reason = "Request to change ticket state; the pilot cannot perform or confirm cancellations."
            next_step = "Verify identity and cancellation eligibility, update the live ticket in the authorized workflow, then respond."
        elif malformed or len(refs) > 1:
            category = "ambiguous_reference"
            reason = "Malformed or multiple ticket references; no fuzzy matching or ticket details dispatched."
            next_step = "Ask for the complete service ticket reference and verify the requester."
        elif len(refs) == 1 and not ticket:
            category = "ticket_not_in_export"
            reason = "Exact service ticket reference not found in the supplied export."
            next_step = "Check the live service system and verify the requester; do not say the ticket does not exist."
        elif related or (key and REPEAT.search(source_text)):
            category, priority, route = "possible_follow_up", "high", "Field service / support"
            reason = "An earlier message mentions the same ticket or the email signals a follow-up. Customer/thread identity is not established."
            next_step = "Review related messages and live dispatch status together; check sender/thread before merging or sending one coordinated response."
        elif DISPATCH.search(source_text):
            category, priority, route = "dispatch_check", "high", "Field service"
            reason = "Customer is waiting for technician contact; recorded appointment is not a live arrival estimate."
            next_step = "Check the live dispatch system or contact the assigned technician; respond with verified information."
        elif ticket and STATUS_QUERY.search(source_text):
            category = "routine_status"
            reason = "Exact ticket match and allowlisted routine status intent."
            # This is an offline historical replay, not a live freshness check.
            if timedelta(0) <= received - snapshot <= timedelta(hours=24):
                hindi = bool(re.search(r"\b(?:kab|bhaiya|batao|mera)\b", source_text, re.I))
                draft = draft_status(ticket, snapshot, received, hindi)
            if draft:
                action = "draft_review"
                next_step = "Verify sender-to-ticket ownership and current live status; edit or approve the draft in the actual support workflow."
                if ticket["status"] == "unassigned":
                    route = "Field service"
                    next_step = "Check current assignment and verify requester before reviewing the draft; route to dispatch if still unassigned."
            else:
                action, category = "human_review", "status_needs_verification"
                reason = "The record is stale relative to the message, unsupported, incomplete, or the recorded window has elapsed."
                next_step = "Verify current status and complete appointment fields from the live system."
        elif INSTALL.search(source_text):
            category, route = "installation_booking", "Booking / customer support"
            reason = "New installation request; the dataset has no booking rules or availability."
            next_step = "Use approved installation process, confirm eligibility and collect only necessary information."
        elif STATUS_QUERY.search(source_text):
            category = "missing_reference"
            reason = "Status intent without a usable exact service ticket reference."
            next_step = "Request the complete ticket ID through the support channel; verify identity before disclosing details."

        # A privacy flag applies even when the safety gate takes priority.
        if sensitive and category != "sensitive_document":
            next_step += " Restrict sensitive data and involve the privacy owner as appropriate."
        if priority != "urgent" and key and related and action == "human_review":
            next_step += " Check the related message IDs before responding."
        # Do not include matched ticket detail for sensitive, safety, ambiguous or
        # non-support categories. No raw body or contact details are exported.
        expose_evidence = category in {
            "routine_status", "status_needs_verification", "possible_follow_up",
            "dispatch_check", "cancellation", "technician_conduct", "escalated_complaint",
        } and not sensitive and snapshot <= received
        evidence = status_evidence(ticket, export["exported_at"]) if expose_evidence else None
        rows.append({
            "message_id": mid,
            "received": message["received"],
            "subject": "[SENSITIVE SUBJECT WITHHELD]" if sensitive else redact_subject(message["subject"]),
            "category": category,
            "priority": priority,
            "disposition": action,
            "route": route,
            "ticket_reference": key,
            "related_prior_message_ids": related,
            "sensitive_content_flag": sensitive,
            "reason": reason,
            "evidence": evidence,
            "snapshot_age_hours_at_receipt": age_hours,
            "draft": draft,
            "next_step": next_step,
            "send_allowed": False,
        })
    return rows


def write_outputs(rows: list[dict], output: Path, dataset: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    summary = {
        "messages": len(rows),
        "dispositions": dict(Counter(row["disposition"] for row in rows)),
        "priorities": dict(Counter(row["priority"] for row in rows)),
        "auto_sent": 0,
        "snapshot_exported_at": dataset["open_tickets_export"]["exported_at"],
        "mode": "historical_replay_review_only",
    }
    (output / "review.json").write_text(json.dumps({"summary": summary, "messages": rows}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    fields = list(rows[0]) if rows else []
    with (output / "review.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            # Prevent a user-supplied subject from becoming a spreadsheet formula.
            def safe_cell(value):
                if isinstance(value, (list, dict)):
                    return json.dumps(value, ensure_ascii=False)
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    return "'" + value
                return value
            writer.writerow({k: safe_cell(v) for k, v in row.items()})
    (output / "review.html").write_text(render_review(rows, summary), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Review queue: {output / 'review.html'}")
    print(f"Full machine-readable output: {output / 'review.json'}")
    print(f"Spreadsheet: {output / 'review.csv'}")


def render_review(rows: list[dict], summary: dict) -> str:
    """A self-contained, offline human review queue, no scripts sourced remotely."""
    e = lambda value: html.escape(str(value if value is not None else "—"), quote=True)
    rank = {"urgent": 0, "high": 1, "normal": 2, "non_support": 3}
    items = []
    for row in sorted(rows, key=lambda x: (rank[x["priority"]], x["received"], x["message_id"])):
        evidence = row["evidence"]
        evidence_text = (
            f'{e(evidence["ticket"])} · {e(evidence["status"])} · date: {e(evidence["visit_date"])} · slot: {e(evidence["slot"])}<br>Source: ticket export, {e(evidence["exported_at"])}'
            if evidence else "No ticket details used or disclosed."
        )
        related = ", ".join(row["related_prior_message_ids"]) or "None"
        draft_block = (
            f'<label>Suggested draft (edit locally)<textarea class="draft" rows="4">{e(row["draft"])}</textarea></label>'
            if row["draft"] else '<p class="muted">No draft suggested. A team member must decide the response.</p>'
        )
        items.append(f"""
<article class="message" data-id="{e(row['message_id'])}" data-disposition="{e(row['disposition'])}" data-priority="{e(row['priority'])}">
  <div class="row-head"><div><p class="meta">{e(row['message_id'])} · {e(row['received'][11:])} · {e(row['route'])}</p><h2>{e(row['subject'])}</h2></div><span class="pill {e(row['priority'])}">{e(row['priority'].replace('_', ' '))}</span></div>
  <div class="tags"><span>{e(row['category'].replace('_', ' '))}</span><span>{e(row['disposition'].replace('_', ' '))}</span></div>
  <p><strong>Why:</strong> {e(row['reason'])}</p>
  <p><strong>Next step:</strong> {e(row['next_step'])}</p>
  <details><summary>Evidence and related messages</summary><p>{evidence_text}</p><p><strong>Ticket reference:</strong> {e(row['ticket_reference'])} · <strong>Earlier mentions:</strong> {e(related)}</p><p class="muted">Snapshot age at email receipt: {e(row['snapshot_age_hours_at_receipt'])} h. Earlier mentions are possible relationships, not verified threads.</p></details>
  {draft_block}
  <div class="review-controls"><label>Review status<select class="decision"><option value="pending">Pending</option><option value="reviewed">Reviewed (not sent)</option><option value="needs_changes">Needs changes</option><option value="routed">Routed internally</option></select></label><label>Reviewer note<input class="note" placeholder="Optional note" maxlength="500"></label></div>
</article>""")
    disp = summary["dispositions"]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kelvin · Inbox review</title><style>
:root{{--ink:#19342e;--muted:#5a6d67;--line:#dce5df;--paper:#fff;--bg:#f3f6f2;--green:#28674e}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,sans-serif}}
main{{max-width:1000px;margin:auto;padding:32px 20px 72px}}header{{border-bottom:1px solid var(--line);padding-bottom:22px}}h1{{font-size:32px;margin:0 0 8px;letter-spacing:-1px}}h2{{font-size:19px;margin:2px 0;font-weight:650;line-height:1.3}}p{{margin:9px 0}}.muted,.meta{{color:var(--muted);font-size:13px}}
.notice{{border:1px solid #f0d6a0;background:#fff9e9;padding:12px;border-radius:8px;margin-top:14px}}
.stats{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:22px 0}}.stat{{border:1px solid var(--line);background:white;border-radius:10px;padding:14px}}.stat strong{{display:block;font-size:24px}}.stat span{{color:var(--muted);font-size:13px}}
.toolbar{{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;margin:18px 0 12px}}label{{font-size:13px;font-weight:600;display:flex;flex-direction:column;gap:4px}}input,select,textarea,button{{font:inherit;color:var(--ink);border:1px solid #bfcfc5;border-radius:7px;background:white;padding:8px 10px}}button{{background:var(--green);color:white;border-color:var(--green);cursor:pointer}}textarea{{font-size:14px;resize:vertical;width:100%}}
.message{{background:white;border:1px solid var(--line);border-radius:12px;padding:19px;margin:12px 0;box-shadow:0 2px 6px #263e2c08}}.row-head{{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}}.meta{{margin:0}}.pill{{font-size:12px;font-weight:700;text-transform:uppercase;border-radius:20px;padding:5px 9px;white-space:nowrap}}.urgent{{background:#fbe6e4;color:#982d29}}.high{{background:#fff0d5;color:#875808}}.normal{{background:#e7f4ea;color:#296340}}.non_support{{background:#e9edf0;color:#50606d}}
.tags{{display:flex;gap:8px;margin:11px 0;flex-wrap:wrap}}.tags span{{background:#eef3ee;padding:3px 8px;border-radius:5px;font-size:12px}}details{{border-top:1px solid var(--line);border-bottom:1px solid var(--line);margin:12px 0;padding:8px 0}}summary{{cursor:pointer;font-size:13px;font-weight:650}}.review-controls{{display:grid;grid-template-columns:220px 1fr;gap:10px;margin-top:14px}}[hidden]{{display:none!important}}
@media(max-width:600px){{main{{padding:18px 12px}}.stats{{grid-template-columns:repeat(2,1fr)}}.review-controls{{grid-template-columns:1fr}}h1{{font-size:26px}}}}
</style></head><body><main>
<header><p class="meta">KELVIN HOME APPLIANCES · SUPPORT OPERATIONS</p><h1>Inbox review queue</h1><p class="muted">Historical replay · snapshot {e(summary['snapshot_exported_at'])}</p>
<div class="notice"><strong>Review only.</strong> Nothing is connected to a mailbox or sent. These are historical records, not live ticket facts. Verify current ticket state and sender ownership before using a draft. Open the original email in the inbox when reviewing.</div></header>
<div class="stats"><div class="stat"><strong>{summary['messages']}</strong><span>Messages processed</span></div><div class="stat"><strong>{disp.get('draft_review',0)}</strong><span>Drafts for review</span></div><div class="stat"><strong>{disp.get('human_review',0)}</strong><span>Human review</span></div><div class="stat"><strong>{disp.get('route_only',0)}</strong><span>Route only</span></div></div>
<div class="toolbar"><label>Disposition<select id="filter"><option value="all">All messages</option><option value="draft_review">Drafts for review</option><option value="human_review">Human review</option><option value="route_only">Route only</option></select></label><label>Priority<select id="priority"><option value="all">All priorities</option><option value="urgent">Urgent</option><option value="high">High</option><option value="normal">Normal</option><option value="non_support">Non-support</option></select></label><label>Search<input id="search" placeholder="ID, subject, route…"></label><button id="download" type="button">Export review decisions</button></div>
<p class="muted" id="count">{summary['messages']} messages visible. Changes are local; export before closing the page. Do not enter sensitive information in review notes.</p>
<section id="messages">{''.join(items)}</section>
</main><script>
const cards=Array.from(document.querySelectorAll('.message'));
const filter=document.getElementById('filter'),priority=document.getElementById('priority'),search=document.getElementById('search');
function applyFilters(){{
 const q=search.value.toLowerCase().trim();
 let count=0;
 for(const card of cards){{
  card.hidden=!(filter.value==='all'||card.dataset.disposition===filter.value)||!(priority.value==='all'||card.dataset.priority===priority.value)||!card.textContent.toLowerCase().includes(q);
  if(!card.hidden)count++;
 }}
 document.getElementById('count').textContent=count+' of '+cards.length+' messages visible. Changes are local; export before closing.';
}}
for(const el of [filter,priority,search])el.addEventListener('input',applyFilters);
document.getElementById('download').addEventListener('click',()=>{{
 const decisions=cards.map(card=>({{message_id:card.dataset.id,decision:card.querySelector('.decision').value,reviewer_note:card.querySelector('.note').value,edited_draft:card.querySelector('.draft')?.value??null,send_allowed:false}}));
 const blob=new Blob([JSON.stringify({{mode:'review_only',decisions}},null,2)],{{type:'application/json'}});
 const url=URL.createObjectURL(blob);
 const a=document.createElement('a');a.href=url;a.download='review-decisions.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}});
</script></body></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline Kelvin support review pilot; never sends email.")
    parser.add_argument("--input", type=Path, default=ROOT / "data" / "client-inbox.json")
    parser.add_argument("--output", type=Path, default=ROOT / "output")
    args = parser.parse_args()
    dataset = json.loads(args.input.read_text(encoding="utf-8"))
    rows = run_pilot(dataset)
    write_outputs(rows, args.output, dataset)


if __name__ == "__main__":
    main()
