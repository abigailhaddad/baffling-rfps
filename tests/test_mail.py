import copy
import datetime as dt
import json

import pytest

from baffling import mail

ISSUE = json.loads((mail.ISSUES / "2026-10-26.json").read_text())
W = ISSUE["winner"]


def fake_docs(description, pages):
    def f(notice_id, session=None):
        files = [{"name": "SOW RFI.pdf", "type": "file", "pages": pages, "ocr_pages": []},
                 {"name": "RFI.pdf", "type": "file", "pages": [
                     "Please see Section 4.1 in attached Draft Statement of Work",
                     "There is no page limitation on subparagraphs 3(a) - 3(f)."], "ocr_pages": []}]
        return ({"notice_id": notice_id, "title": W["title"], "description": description,
                 "cancelled": False, "archived": True, "deleted": False}, {"files": files})
    return f


GOOD_DESC = "The VA requests purchase of a De Mayo Adapt2Fit Modular Knee Positioner. Thanks."
GOOD_SOW = ["The overall purpose is to acquire the Y-90 microspheres (SIR Spheres) intended for intra-arterial "
            "radiation therapy (radioembolization)\nto liver tumors."]


def test_every_quote_shown_is_in_the_live_documents(monkeypatch):
    monkeypatch.setattr(mail, "live_documents", fake_docs(GOOD_DESC, GOOD_SOW))
    e = mail.make(ISSUE)
    assert e["dropped"] == [] and e["problems"] == []
    shown = [ln for ln in e["body"].splitlines() if ln.strip().startswith(">")]
    assert len(shown) == 4
    assert "De Mayo Adapt2Fit Modular Knee Positioner." in e["body"]
    assert e["body"].rstrip().endswith("(https://data-stories.abigailhaddad.com/baffling/#how)")


def test_main_issue_missing_from_documents_refuses(monkeypatch):
    monkeypatch.setattr(mail, "live_documents", fake_docs("Something else entirely.", GOOD_SOW))
    with pytest.raises(mail.Refused):
        mail.make(ISSUE)


def test_supporting_issue_with_missing_quote_is_left_out(monkeypatch):
    issue = copy.deepcopy(ISSUE)
    issue["winner"]["support"][0]["evidence"][0]["quote"] = "There is a page limitation of 2 pages."
    monkeypatch.setattr(mail, "live_documents", fake_docs(GOOD_DESC, GOOD_SOW))
    e = mail.make(issue)
    assert len(e["dropped"]) == 1 and "page limitation of 2" not in e["body"]


def test_ocr_text_does_not_count(monkeypatch):
    def f(notice_id, session=None):
        live, files = fake_docs(GOOD_DESC, GOOD_SOW)(notice_id)
        files["files"][0]["ocr_pages"] = [1]
        return live, files
    monkeypatch.setattr(mail, "live_documents", f)
    with pytest.raises(mail.Refused):
        mail.make(ISSUE)


def test_stale_data_is_not_sent(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(mail, "make", lambda *a, **k: called.append(1))
    # newest collected day is 2026-10-30: on 2026-11-27 it is 28 days old
    assert mail.main(["--issue", "2026-10-26", "--mode", "send", "--today", "2026-11-27", "--out", str(tmp_path)]) == 0
    assert called == []
    f = mail.freshness(ISSUE, dt.date(2026, 11, 27))
    assert not f["ok"] and f["data_age_days"] == 28


def test_fresh_within_eight_days():
    assert mail.freshness(ISSUE, dt.date(2026, 11, 3))["ok"]
    assert not mail.freshness(ISSUE, dt.date(2026, 11, 4))["ok"]  # issue 9 days old


def test_style_rules():
    assert mail.style_problems("Baffling RFP of the Week: 12 postings", "x", "") == ["a count in the subject"]
    assert mail.style_problems("S (8)", "x", "")
    assert "more than one number in the lead" in mail.style_problems("S", "Due in 3 days, posted 2 days ago", "")
    assert mail.style_problems("S", "x", "She bought it.")
    assert mail.style_problems("S", "x", "An incredible find")
    assert mail.style_problems("S", "x", "You should bid.")
    # document text may say his/her: quotes are not held to the house style
    assert mail.style_problems("S", "x", "  > “the contractor and his crew”") == []


def test_long_lead_falls_back_to_one_without_numbers():
    issue = copy.deepcopy(ISSUE)
    issue["winner"]["dek"] = "Posted 3 days before a 2-day deadline."
    e = mail.build(issue, [issue["winner"]["hero"]])
    assert len(mail.NUMBER.findall(e["lead"])) <= 1


def test_agency_labels():
    assert mail.agency_label({"agency": "VETERANS AFFAIRS, DEPARTMENT OF"}) == "Department of Veterans Affairs"
    assert mail.agency_label({"agency": "DEPT OF DEFENSE", "subtier": "DEPT OF THE NAVY"}) == "Department of the Navy"
    assert mail.the_agency({"agency": "SENATE, THE"}) == "The Senate"


def test_post_week_is_a_monday():
    assert mail.week_monday(ISSUE) == "2026-10-19"
    assert dt.date.fromisoformat(mail.week_monday(ISSUE)).weekday() == 0
