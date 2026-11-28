"""The week's Baffling RFP as a Federal Data Stories email (Buttondown, through topic-mail).

Reads only what the daily job already collected: data/issues/<date>.json and data/days/. It calls no model.

Before anything is sent:
  - freshness: the newest data/days file must be at most MAX_AGE_DAYS old, and so must the issue. While
    collection is off, the job refuses to send (or save) old weeks.
  - quotes: every quote shown is fetched again from SAM.gov (the posting text and its PDF/.docx attachments)
    and must be found there word for word (rate.locate: case, whitespace and curly/straight quotes ignored;
    OCR text never counts). An issue whose quote is missing is left out; if the main one is, nothing is built.
  - house style (style_problems): no counts in the subject, at most one number in the lead, no he/she,
    no hype words or advice outside the quotes.

Modes: dry-run (writes out/ only), draft, send. --example saves a draft labelled "[Example]" with its own
edition and emails a test copy to --preview-to only. A real send also writes posts/baffling/<week>.md for
data-stories.abigailhaddad.com.

Usage: uv run python -m baffling.mail [--issue YYYY-MM-DD] [--mode dry-run|draft|send] [--example --preview-to ADDR]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

import requests

from . import attachments, rate, sam
from .daily import DAYS, ROOT, WORK
from .issue import ISSUES, OPP_URL
from .site import KIND_LABEL, date_label, deadline_label, name

TOPIC = "Baffling RFP of the Week"
SLUG = "baffling"
HUB = "https://data-stories.abigailhaddad.com"
METHODS_URL = f"{HUB}/{SLUG}/#how"
MAX_AGE_DAYS = 8
SENT = {"about_to_send", "in_flight", "sent", "scheduled", "imported"}

HYPE = re.compile(r"\b(shocking|incredible|unbelievable|insane|amazing|jaw-dropping|outrageous|stunning|"
                  r"must-read|bombshell|you won't believe)\b|!", re.I)
ADVICE = re.compile(r"\b(you should|you must|be sure to|make sure|we recommend|consider (applying|bidding|reading))\b", re.I)
PRONOUN = re.compile(r"\b(he|she|him|her|his|hers|himself|herself)\b", re.I)
COUNT_IN_SUBJECT = re.compile(r"\(\s*\d|\b\d[\d,]*\s+(postings?|notices?|solicitations?|items?|flagged|more|others?|rfps?)\b", re.I)
NUMBER = re.compile(r"\d[\d,.]*")


class Refused(RuntimeError):
    pass


def newest_day() -> dt.date | None:
    days = sorted(p.stem for p in DAYS.glob("*.json"))
    return dt.date.fromisoformat(days[-1]) if days else None


def freshness(issue: dict, today: dt.date) -> dict:
    """How old the collected data and the issue are. ok only if both are within MAX_AGE_DAYS."""
    nd = newest_day()
    data_age = (today - nd).days if nd else None
    issue_age = (today - dt.date.fromisoformat(issue["date"])).days
    ok = data_age is not None and data_age <= MAX_AGE_DAYS and issue_age <= MAX_AGE_DAYS
    return {"newest_day": nd.isoformat() if nd else None, "data_age_days": data_age, "issue": issue["date"],
            "issue_age_days": issue_age, "max_age_days": MAX_AGE_DAYS, "ok": ok}


def load_issue(date: str | None) -> dict:
    paths = sorted(ISSUES.glob("*.json"))
    if date:
        paths = [p for p in paths if p.stem == date]
    if not paths:
        raise Refused(f"no issue {'for ' + date if date else 'in data/issues'}")
    return json.loads(paths[-1].read_text())


def week_monday(issue: dict) -> str:
    """The Monday of the week the issue covers (its last day's week): the post's `week` on the hub."""
    last = dt.date.fromisoformat(issue["window"]["to"])
    return (last - dt.timedelta(days=last.weekday())).isoformat()


def live_documents(notice_id: str, session: requests.Session | None = None) -> tuple[dict, dict]:
    """The notice as SAM.gov has it now (following an amendment to its latest version) and its attachments."""
    s = session or requests.Session()
    o = s.get(OPP_URL.format(notice_id=notice_id), timeout=60, headers={"User-Agent": sam.USER_AGENT})
    o.raise_for_status()
    o = o.json()
    nid = notice_id
    if not o.get("latest", True):
        href = ((o.get("_links") or {}).get("opportunity:publish:latest") or {}).get("href", "")
        nid = href.rstrip("/").split("/")[-1] or notice_id
        r = s.get(OPP_URL.format(notice_id=nid), timeout=60, headers={"User-Agent": sam.USER_AGENT})
        r.raise_for_status()
        o = r.json()
    body = " ".join(d.get("body", "") for d in (o.get("description") or []))
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))
    title = (o.get("data2") or o.get("data") or {}).get("title") or ""
    files = attachments.fetch(nid, WORK / "att_mail", s)
    return {"notice_id": nid, "title": title, "description": text, "cancelled": bool(o.get("cancelled")),
            "archived": bool(o.get("archived")), "deleted": bool(o.get("deleted"))}, files


def check_quotes(issues: list[dict], posting: dict, files: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split issues into those whose every quote is found in the live documents and those that are not."""
    keep, dropped = [], []
    for x in issues:
        missing = [ev["quote"] for ev in x["evidence"] if not rate.locate(ev["quote"], ev["source"], posting, files)]
        (dropped if missing else keep).append({**x, "_missing": missing} if missing else x)
    return keep, dropped


def strip_quotes(md: str) -> str:
    """The email without the quoted document text, for the style checks (documents may say "his/her")."""
    md = re.sub(r"(?m)^\s*>.*$", "", md)
    return re.sub(r"“[^”]*”", "", md)


def style_problems(subject: str, lead: str, body: str) -> list[str]:
    out = []
    if COUNT_IN_SUBJECT.search(subject):
        out.append("a count in the subject")
    if len(NUMBER.findall(lead)) > 1:
        out.append("more than one number in the lead")
    own = strip_quotes(body) + " " + subject
    for label, pat in (("hype", HYPE), ("advice", ADVICE), ("he/she", PRONOUN)):
        m = pat.search(own)
        if m:
            out.append(f"{label}: {m.group(0)!r}")
    return out


TYPE_LABEL = {"Sources Sought": "sources-sought notice", "Presolicitation": "presolicitation notice",
              "Solicitation": "solicitation", "Combined Synopsis/Solicitation": "combined synopsis/solicitation"}


def agency_label(w: dict) -> str:
    """SAM's "VETERANS AFFAIRS, DEPARTMENT OF" as "Department of Veterans Affairs"; DoD postings by their
    component ("DEPT OF THE NAVY" -> "Department of the Navy")."""
    a = w.get("subtier") if w.get("agency") == "DEPT OF DEFENSE" and w.get("subtier") else w.get("agency") or ""
    a = re.sub(r"^DEPT\b\.?", "DEPARTMENT", a.strip())
    m = re.match(r"^(.*), (DEPARTMENT OF(?: THE)?|THE)$", a)
    if m:
        a = f"{m.group(2)} {m.group(1)}"
    a = re.sub(r"\bUS\b", "U.S.", a)
    out = name(a)
    return out[:1].upper() + out[1:]


def the_agency(w: dict) -> str:
    a = agency_label(w)
    return a if a.startswith("The ") else "the " + a


def quote_line(ev: dict) -> str:
    src = "posting text" if ev["source"] == "posting" else ev["source"] + (f", p. {ev['page']}" if ev.get("page") else "")
    return f"  > “{ev['quote'].strip()}” ({src})"


def item(x: dict, w: dict) -> str:
    lines = [f"- **{KIND_LABEL.get(x['kind'], x['kind'])}:** {x['why'].strip()}"]
    if x["evidence"]:
        lines += [quote_line(ev) for ev in x["evidence"]]
    else:  # "rushed": a computed fact, not a quote
        lines.append(f"  Posted {date_label(w['first_posted'])}; responses due {deadline_label(w)}.")
    return "\n".join(lines)


def build(issue: dict, shown: list[dict]) -> dict:
    """subject, lead and Markdown body from the issue and the issues that passed the quote check (hero first)."""
    w = issue["winner"]
    subject = f"{TOPIC}: {w['headline'].strip()}"
    lead = w["dek"].strip()
    kind = TYPE_LABEL.get(w["type"], w["type"].lower())
    if len(NUMBER.findall(lead)) > 1:  # house style: at most one number in the lead
        lead = f"A {kind} titled “{w['title'].strip()}” from {the_agency(w)} doesn't add up."
    where = f" in {w['place']}" if w.get("place") else ""
    posting = (f"- **The posting:** [{w['title'].strip()}]({w['link']}), a {kind} from {the_agency(w)}{where}. "
               f"First posted {date_label(w['first_posted'])}; responses due {deadline_label(w)}.")
    body = "\n\n".join([
        lead,
        "\n".join([posting] + [item(x, w) for x in shown]),
        f"Picked and written up by Claude from the week's new SAM.gov postings; each quote above was checked "
        f"word for word against the posting's documents. [How this works]({METHODS_URL})",
    ]) + "\n"
    return {"subject": subject, "lead": lead, "body": body}


def make(issue: dict, session: requests.Session | None = None) -> dict:
    w = issue["winner"]
    live, files = live_documents(w["notice_id"], session)
    if files.get("error"):
        raise Refused(f"could not re-read the attachments: {files['error']}")
    posting = {"title": w["title"] + " \n " + live["title"], "description": live["description"]}
    candidates = [w["hero"]] + list(w.get("support") or [])
    keep, dropped = check_quotes(candidates, posting, files["files"])
    if not keep or keep[0] is not candidates[0]:
        raise Refused("the main issue's quote is no longer in the documents on SAM.gov: "
                      + json.dumps([d.get("_missing") for d in dropped], ensure_ascii=False))
    e = build(issue, keep)
    e["problems"] = style_problems(e["subject"], e["lead"], e["body"])
    e["live"] = {k: live[k] for k in ("notice_id", "cancelled", "archived", "deleted")}
    e["dropped"] = [{"why": d["why"], "missing": d["_missing"]} for d in dropped]
    return e


def write_post(subject: str, body: str, week: str, sent_at: str | None = None) -> Path:
    sent_at = sent_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = ROOT / "posts" / SLUG / f"{week}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    front = "\n".join(["---", f"topic: {json.dumps(TOPIC)}", f"slug: {SLUG}", f"week: {week}",
                       f"subject: {json.dumps(subject, ensure_ascii=False)}", f"sent_at: {sent_at}", "---"])
    path.write_text(front + "\n" + body.rstrip("\n") + "\n", encoding="utf-8")
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--issue", help="issue date (default: the newest)")
    ap.add_argument("--mode", choices=["dry-run", "draft", "send"], default="dry-run")
    ap.add_argument("--example", action="store_true", help="labelled draft, own edition; never counts as a send")
    ap.add_argument("--preview-to", action="append", default=[])
    ap.add_argument("--out", type=Path, default=ROOT / "out")
    ap.add_argument("--today", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.preview_to and a.mode != "draft":
        ap.error("--preview-to needs --mode draft")
    if a.example and a.mode == "send":
        ap.error("--example never sends")

    today = dt.date.fromisoformat(a.today) if a.today else dt.datetime.now(dt.timezone.utc).date()
    issue = load_issue(a.issue)
    f = freshness(issue, today)
    print(json.dumps({"freshness": f}), file=sys.stderr)
    if not f["ok"] and not a.example:
        # collection is off or behind: never send (or save) an old week
        print(f"::warning::not built: newest collected day {f['newest_day']} / issue {f['issue']} older than "
              f"{MAX_AGE_DAYS} days", file=sys.stderr)
        return 0

    e = make(issue)
    a.out.mkdir(parents=True, exist_ok=True)
    stem = a.out / f"{issue['date']}{'-example' if a.example else ''}"
    stem.with_suffix(".md").write_text(f"Subject: {e['subject']}\n\n{e['body']}", encoding="utf-8")
    stem.with_suffix(".json").write_text(json.dumps({k: v for k, v in e.items() if k != "body"} | {"freshness": f},
                                                    indent=2, ensure_ascii=False))
    print(json.dumps({k: e[k] for k in ("subject", "problems", "live", "dropped")}, ensure_ascii=False), file=sys.stderr)
    if e["problems"]:
        raise Refused("house style: " + "; ".join(e["problems"]))
    if e["live"]["cancelled"] or e["live"]["deleted"]:
        raise Refused(f"the notice is now cancelled or deleted on SAM.gov: {e['live']}")
    if a.mode == "dry-run":
        return 0

    from topic_mail import send
    subject = ("[Example] " if a.example else "") + e["subject"]
    edition = issue["date"] + ("-example" if a.example else "")
    r = send(TOPIC, subject[:250], e["body"], edition=edition, mode=a.mode, preview_to=a.preview_to or None)
    print(json.dumps({"topic_mail": r}), file=sys.stderr)
    if a.mode == "send" and not a.example and (r.get("status") in SENT or str(r.get("action", "")).startswith("skipped: already sent")):
        print(write_post(e["subject"], e["body"], week_monday(issue)), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
