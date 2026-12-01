"""The sample CRM the agent gives tours of.

Generated from a fixed seed, so the dataset is the same on every start, in every
browser, and in tests. The agent answers questions from these functions (not
from what it "sees"), so what it says always matches what's on screen.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

SEED = 1024
CONTACT_COUNT = 1024
TODAY = date(2026, 12, 1)

COMPANY_NAME = "Lumen Analytics"
CURRENT_USER = {"name": "Emma Collins", "title": "Head of Sales", "initials": "EC"}

TEAM = [
    {"name": "Emma Collins", "initials": "EC", "role": "Admin", "email": "emma@lumen.example", "color": "#5b5bd6"},
    {"name": "Liam Parker", "initials": "LP", "role": "Sales", "email": "liam@lumen.example", "color": "#0e9f6e"},
    {"name": "Priya Nair", "initials": "PN", "role": "Sales", "email": "priya@lumen.example", "color": "#c2410c"},
    {"name": "Noah Turner", "initials": "NT", "role": "Sales", "email": "noah@lumen.example", "color": "#0284c7"},
    {"name": "Sophie Reed", "initials": "SR", "role": "Customer success", "email": "sophie@lumen.example", "color": "#9333ea"},
]
SALES_OWNERS = [m["name"] for m in TEAM[:4]]

# About 80% of contacts get Western names, 20% international ones.
WESTERN_SHARE = 0.8
WESTERN_FIRST = ["James", "Olivia", "William", "Emma", "Benjamin", "Charlotte", "Henry", "Amelia", "Jack",
                 "Sophia", "Daniel", "Grace", "Thomas", "Lucy", "Samuel", "Hannah", "Matthew", "Emily", "George",
                 "Chloe", "Oliver", "Isabella", "Ethan", "Ava", "Michael", "Ella", "David", "Lily", "Ryan", "Zoe",
                 "Andrew", "Mia", "Lucas", "Rachel", "Nathan", "Laura", "Peter", "Claire", "Mark", "Sarah",
                 "Luke", "Anna", "Adam", "Jessica", "Paul", "Megan", "Chris", "Natalie", "Robert", "Kate"]
WESTERN_LAST = ["Smith", "Johnson", "Williams", "Brown", "Taylor", "Anderson", "Thomas", "Moore", "Martin",
                "Thompson", "White", "Harris", "Clark", "Lewis", "Walker", "Hall", "Allen", "Young", "King",
                "Wright", "Scott", "Green", "Baker", "Adams", "Nelson", "Hill", "Campbell", "Mitchell", "Roberts",
                "Carter", "Phillips", "Evans", "Edwards", "Collins", "Stewart", "Morris", "Murphy", "Cook",
                "Rogers", "Morgan", "Bell", "Cooper", "Ward", "Hughes", "Price", "Bennett", "Wood", "Gray",
                "Fischer", "Weber", "Schmidt", "Becker", "Jensen", "Larsen", "Dubois", "Moreau", "Rossi", "Ferrari"]
INTL_FIRST = ["Aarav", "Priya", "Arjun", "Divya", "Rohan", "Kenji", "Yuki", "Chen", "Wen", "Omar", "Fatima",
              "Tariq", "Laila", "Kofi", "Amara", "Mateo", "Lucia", "Rafael", "Ximena", "Yusuf", "Hana", "Ivan",
              "Nikhil", "Meera", "Sofia"]
INTL_LAST = ["Patel", "Sharma", "Iyer", "Reddy", "Nakamura", "Tanaka", "Zhou", "Xu", "Haddad", "Ibrahim",
             "Okafor", "Mensah", "Garcia", "Lopez", "Silva", "Costa", "Yilmaz", "Petrov", "Novak", "Kim",
             "Menon", "Gupta", "Castillo", "Uddin", "Takahashi"]
TITLES = ["Head of Operations", "CTO", "Procurement Lead", "VP Sales", "Finance Director", "Data Lead",
          "Product Manager", "COO", "IT Manager", "Founder", "Marketing Director", "Analytics Manager"]
CITIES = ["Bengaluru", "Berlin", "London", "Austin", "Toronto", "Singapore", "Lisbon", "Sydney", "Dubai",
          "Amsterdam", "Mumbai", "Paris", "Stockholm", "Tokyo", "Chicago", "Madrid"]
SOURCES = ["Website", "Referral", "Event", "Outbound"]

COMPANY_PREFIX = ["Bright", "North", "Blue", "Silver", "Cedar", "Harbor", "Summit", "Atlas", "Nova", "Pine",
                  "Aurora", "Granite", "Coral", "Echo", "Orbit", "Maple"]
COMPANY_SUFFIX = ["Logistics", "Health", "Robotics", "Foods", "Energy", "Bank", "Studio", "Freight", "Labs",
                  "Software", "Retail", "Travel"]
INDUSTRY = {"Logistics": "Transport", "Freight": "Transport", "Health": "Healthcare", "Robotics": "Manufacturing",
            "Foods": "Food and drink", "Energy": "Energy", "Bank": "Financial services", "Studio": "Design",
            "Labs": "Research", "Software": "Software", "Retail": "Retail", "Travel": "Travel"}

STAGES = ["New", "Qualified", "Proposal", "Negotiation", "Won"]
STAGE_PROBABILITY = {"New": 0.1, "Qualified": 0.25, "Proposal": 0.5, "Negotiation": 0.75, "Won": 1.0}
MONTHLY_TARGET = 450_000

SCREENS = ["home", "contacts", "companies", "deals", "forecast", "tasks", "inbox", "reports", "automations",
           "settings"]

# Suggestion buttons shown after each screen (added by code, not by the model).
NEXT_STEPS: dict[str, list[str]] = {
    "home": ["Show the contacts", "Open the deals"],
    "contacts": ["Show the deals", "Find a contact"],
    "companies": ["Show the deals", "Open the forecast"],
    "deals": ["Open the forecast", "Show the inbox"],
    "forecast": ["Show the reports", "Show the tasks"],
    "tasks": ["Show the inbox", "Open automations"],
    "inbox": ["Show the reports", "Create a contact"],
    "reports": ["Open automations", "Create a contact"],
    "automations": ["Show the settings", "Create a contact"],
    "settings": ["Back to home", "Create a contact"],
}

# Elements the agent may point at, per screen (the UI tags them with data-tour="...").
TOUR_TARGETS: dict[str, list[str]] = {
    "home": ["kpi-pipeline", "kpi-won", "kpi-leads", "kpi-winrate", "revenue-chart", "due-today", "recent-activity",
             "search", "quick-add"],
    "contacts": ["contacts-count", "contacts-search", "contacts-table", "import-button", "new-contact",
                 "status-column", "owner-column"],
    "companies": ["companies-count", "companies-table", "open-deals-column"],
    "deals": ["deals-board", "stage-New", "stage-Qualified", "stage-Proposal", "stage-Negotiation", "stage-Won",
              "new-deal"],
    "forecast": ["forecast-expected", "forecast-won", "forecast-best", "forecast-target", "forecast-owners"],
    "tasks": ["tasks-today", "tasks-week", "tasks-done"],
    "inbox": ["inbox-list", "inbox-message", "suggested-replies"],
    "reports": ["report-pipeline", "report-revenue", "report-sources", "report-activity"],
    "automations": ["automations-list", "new-automation"],
    "settings": ["settings-team", "settings-stages"],
}


def _rng() -> random.Random:
    return random.Random(SEED)


def _relative(days: int) -> str:
    if days == 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if days < 7:
        return f"{days} days ago"
    if days < 14:
        return "Last week"
    return f"{days // 7} weeks ago"


def _money(n: float) -> str:
    return f"${n:,.0f}"


@lru_cache(maxsize=1)
def dataset() -> dict[str, Any]:
    rng = _rng()

    # Companies: 64 unique names.
    names: list[str] = []
    while len(names) < 64:
        n = f"{rng.choice(COMPANY_PREFIX)} {rng.choice(COMPANY_SUFFIX)}"
        if n not in names:
            names.append(n)
    companies = []
    for i, n in enumerate(names):
        companies.append({
            "id": f"co{i + 1:03d}", "name": n, "industry": INDUSTRY[n.split()[-1]],
            "owner": rng.choice(SALES_OWNERS), "domain": n.lower().replace(" ", "") + ".example",
            "contacts": 0, "open_deals": 0, "won": 0, "status": "Prospect",
        })

    # Contacts: 1024 unique people.
    contacts = []
    used: set[tuple[str, str]] = set()
    while len(contacts) < CONTACT_COUNT:
        western = rng.random() < WESTERN_SHARE
        first = rng.choice(WESTERN_FIRST if western else INTL_FIRST)
        last = rng.choice(WESTERN_LAST if western else INTL_LAST)
        if (first, last) in used:
            continue
        used.add((first, last))
        co = rng.choice(companies)
        co["contacts"] += 1
        days = rng.choice([0, 0, 1, 2, 3, 4, 6, 9, 12, 16, 21, 28, 35, 49, 63])
        status = rng.choices(["Customer", "Lead", "New"], weights=[30, 55, 15])[0]
        contacts.append({
            "id": f"c{len(contacts) + 1:04d}", "name": f"{first} {last}", "first_name": first, "last_name": last,
            "company": co["name"], "company_id": co["id"],
            "email": f"{first.lower()}.{last.lower()}@{co['domain']}",
            "phone": f"+1 555 {rng.randint(100, 999)} {rng.randint(1000, 9999)}",
            "title": rng.choice(TITLES), "city": rng.choice(CITIES), "owner": co["owner"],
            "status": status, "source": rng.choice(SOURCES),
            "last_contact_days": days, "last_contact": _relative(days),
        })
    contacts.sort(key=lambda c: (c["last_contact_days"], c["name"]))

    # Deals across the pipeline.
    deal_plan = {"New": 6, "Qualified": 5, "Proposal": 4, "Negotiation": 3, "Won": 4}
    deals = []
    deal_cos = rng.sample(companies, sum(deal_plan.values()))
    labels = ["Annual plan", "Pilot", "Team rollout", "Renewal", "Add-on", "Enterprise tier", "Data migration",
              "Analytics suite"]
    for stage, count in deal_plan.items():
        for _ in range(count):
            co = deal_cos.pop()
            amount = rng.choice(range(6_000, 64_000, 500))
            contact = next((c for c in contacts if c["company_id"] == co["id"]), None)
            deals.append({
                "id": f"d{len(deals) + 1:02d}", "name": f"{co['name']}: {rng.choice(labels)}", "company": co["name"],
                "amount": amount, "stage": stage, "owner": co["owner"],
                "contact": contact["name"] if contact else None,
                "close": (TODAY + timedelta(days=rng.randint(5, 60))).isoformat(),
            })
            if stage == "Won":
                co["won"] += amount
                co["status"] = "Customer"
            else:
                co["open_deals"] += amount

    tasks = [
        {"title": "Call Harbor Logistics about the renewal", "related": "Harbor Logistics", "type": "Call", "due": "Today", "done": False},
        {"title": "Send the proposal to Cedar Health", "related": "Cedar Health", "type": "Email", "due": "Today", "done": False},
        {"title": "Review the pricing change for Nova Software", "related": "Nova Software", "type": "Review", "due": "Today", "done": False},
        {"title": "Confirm Thursday's workshop", "related": "Summit Energy", "type": "Meeting", "due": "Today", "done": False},
        {"title": "Update the Atlas Travel contract", "related": "Atlas Travel", "type": "Document", "due": "Today", "done": False},
        {"title": "Prepare the quarterly review", "related": "Silver Bank", "type": "Meeting", "due": "Thu", "done": False},
        {"title": "Follow up on the robotics pilot", "related": "Orbit Robotics", "type": "Email", "due": "Thu", "done": False},
        {"title": "Send onboarding steps", "related": "Pine Health", "type": "Email", "due": "Fri", "done": False},
        {"title": "Send the contract", "related": "Maple Foods", "type": "Document", "due": "Yesterday", "done": True},
        {"title": "Book the demo", "related": "Echo Retail", "type": "Meeting", "due": "Yesterday", "done": True},
    ]
    inbox = [
        {"from": contacts[3]["name"], "company": contacts[3]["company"], "subject": "Renewal: plan for next year",
         "preview": "We'd like to add twelve seats from January and keep the plan for another year.", "time": "9:42",
         "unread": True,
         "body": f"Hi {CURRENT_USER['name'].split()[0]},\n\nWe'd like to add twelve seats from January and keep the plan for another year. "
                 "Could you send the renewal with the new total, and tell me whether the per-seat price changes "
                 "above fifty?\n\nI'm free for a call tomorrow morning.\n\nBest,\n" + contacts[3]["first_name"],
         "suggested": ["Send the renewal quote", "Offer Thursday 10:00", "Ask for the seat count"]},
        {"from": contacts[8]["name"], "company": contacts[8]["company"], "subject": "Thursday's workshop",
         "preview": "Could we move it to 2pm? Two of my team are out in the morning.", "time": "9:10", "unread": True},
        {"from": contacts[15]["name"], "company": contacts[15]["company"], "subject": "Questions on the proposal",
         "preview": "Thanks for sending it over. Legal asked about the data retention clause.", "time": "8:31",
         "unread": True},
        {"from": contacts[22]["name"], "company": contacts[22]["company"], "subject": "Contract, revised",
         "preview": "Attached is our redline. Section 4 is the only open point.", "time": "Yesterday", "unread": False},
        {"from": contacts[31]["name"], "company": contacts[31]["company"], "subject": "Dashboard brief",
         "preview": "Here is the brief we discussed, with the metrics the board wants.", "time": "Yesterday",
         "unread": False},
        {"from": contacts[40]["name"], "company": contacts[40]["company"], "subject": "Invoice received",
         "preview": "All good on our side. Looking forward to the rollout.", "time": "Mon", "unread": False},
    ]
    automations = [
        {"name": "Welcome a new lead", "rule": "When a contact is created, send the welcome email", "runs": 412, "on": True},
        {"name": "Hand over a won deal", "rule": "When a deal moves to Won, notify customer success", "runs": 58, "on": True},
        {"name": "Chase a quiet deal", "rule": "When a deal has no activity for 14 days, alert the owner", "runs": 131, "on": True},
        {"name": "Follow up on proposals", "rule": "When a deal reaches Proposal, wait 3 days, then create a task", "runs": 37, "on": True},
        {"name": "Renewal reminder", "rule": "90 days before a contract ends, create a deal", "runs": 24, "on": False},
    ]
    revenue_weeks = [rng.randint(30, 85) * 1000 for _ in range(8)]
    revenue_months = [rng.randint(60, 100) * 1000 for _ in range(6)]
    activity = [{"owner": o, "calls": rng.randint(12, 26), "emails": rng.randint(35, 65),
                 "meetings": rng.randint(3, 8), "deals_moved": rng.randint(2, 6)} for o in SALES_OWNERS]
    return {
        "company_name": COMPANY_NAME, "user": CURRENT_USER, "team": TEAM, "companies": companies,
        "contacts": contacts, "deals": deals, "tasks": tasks, "inbox": inbox, "automations": automations,
        "revenue_weeks": revenue_weeks, "revenue_months": revenue_months, "activity": activity,
        "stages": STAGES, "monthly_target": MONTHLY_TARGET,
    }


# ----------------------------------------------------------------- summaries

def all_contacts(extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The seeded contacts plus a user's imported ones (shown first)."""
    return list(extra or []) + dataset()["contacts"]


def overview(extra: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    d = dataset()
    contacts = all_contacts(extra)
    open_deals = [x for x in d["deals"] if x["stage"] != "Won"]
    won = [x for x in d["deals"] if x["stage"] == "Won"]
    closed = len(won) + 6  # six lost deals this quarter, not shown on the board
    return {
        "contacts": len(contacts),
        "imported_contacts": len(extra or []),
        "companies": len(d["companies"]),
        "open_pipeline": sum(x["amount"] for x in open_deals),
        "won_this_month": sum(x["amount"] for x in won),
        "won_deals": len(won),
        "new_leads": sum(1 for c in contacts if c["status"] == "New"),
        "win_rate_pct": round(100 * len(won) / closed),
        "due_today": sum(1 for t in d["tasks"] if t["due"] == "Today" and not t["done"]),
    }


def forecast() -> dict[str, Any]:
    d = dataset()
    expected = sum(x["amount"] * STAGE_PROBABILITY[x["stage"]] for x in d["deals"])
    won = sum(x["amount"] for x in d["deals"] if x["stage"] == "Won")
    best = sum(x["amount"] for x in d["deals"])
    by_owner: dict[str, float] = {}
    for x in d["deals"]:
        by_owner[x["owner"]] = by_owner.get(x["owner"], 0) + x["amount"] * STAGE_PROBABILITY[x["stage"]]
    return {
        "expected": round(expected), "already_won": won, "best_case": best, "target": MONTHLY_TARGET,
        "target_pct": round(100 * expected / MONTHLY_TARGET),
        "by_owner": sorted(({"owner": k, "expected": round(v)} for k, v in by_owner.items()),
                           key=lambda r: -r["expected"]),
    }


def pipeline_by_stage() -> list[dict[str, Any]]:
    d = dataset()
    return [{"stage": s, "count": sum(1 for x in d["deals"] if x["stage"] == s),
             "amount": sum(x["amount"] for x in d["deals"] if x["stage"] == s)} for s in STAGES]


def lead_sources() -> list[dict[str, Any]]:
    d = dataset()
    total = len(d["contacts"])
    return [{"source": s, "pct": round(100 * sum(1 for c in d["contacts"] if c["source"] == s) / total)}
            for s in SOURCES]


def screen_summary(screen: str, extra: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Facts the agent may state about a screen. Everything comes from the dataset."""
    d = dataset()
    ov = overview(extra)
    if screen == "home":
        return {**ov, "open_pipeline_text": _money(ov["open_pipeline"]), "won_text": _money(ov["won_this_month"])}
    if screen == "contacts":
        contacts = all_contacts(extra)
        by_status = {s: sum(1 for c in contacts if c["status"] == s) for s in ("Customer", "Lead", "New")}
        return {"total": ov["contacts"], "imported_by_user": ov["imported_contacts"], "by_status": by_status,
                "first_rows": [c["name"] for c in contacts[:3]],
                "columns": ["Name", "Company", "Email", "Owner", "Last contact", "Status"]}
    if screen == "companies":
        top = sorted(d["companies"], key=lambda c: -c["contacts"])[:3]
        return {"total": len(d["companies"]), "most_contacts": [{"name": c["name"], "contacts": c["contacts"]}
                                                                 for c in top],
                "customers": sum(1 for c in d["companies"] if c["status"] == "Customer")}
    if screen == "deals":
        biggest = max((x for x in d["deals"] if x["stage"] != "Won"), key=lambda x: x["amount"])
        return {"stages": pipeline_by_stage(),
                "biggest_open_deal": {"name": biggest["name"], "amount": _money(biggest["amount"]),
                                      "stage": biggest["stage"]}}
    if screen == "forecast":
        f = forecast()
        return {**f, "expected_text": _money(f["expected"]), "won_text": _money(f["already_won"]),
                "best_text": _money(f["best_case"]), "target_text": _money(f["target"])}
    if screen == "tasks":
        return {"due_today": [t["title"] for t in d["tasks"] if t["due"] == "Today" and not t["done"]],
                "this_week": sum(1 for t in d["tasks"] if t["due"] in ("Thu", "Fri")),
                "done": sum(1 for t in d["tasks"] if t["done"])}
    if screen == "inbox":
        return {"unread": sum(1 for m in d["inbox"] if m["unread"]),
                "messages": [{"number": i + 1, "from": m["from"], "company": m["company"], "subject": m["subject"],
                              "preview": m["preview"], "unread": m["unread"]} for i, m in enumerate(d["inbox"])],
                "how_to": "Use open_message to read one, and draft_reply to write a reply for the user to send."}
    if screen == "reports":
        return {"pipeline_by_stage": pipeline_by_stage(), "lead_sources": lead_sources(),
                "revenue_by_month": d["revenue_months"], "activity": d["activity"]}
    if screen == "automations":
        return {"rules": [{"name": a["name"], "rule": a["rule"], "on": a["on"], "runs": a["runs"]}
                          for a in d["automations"]]}
    if screen == "settings":
        return {"team": [{"name": m["name"], "role": m["role"]} for m in d["team"]], "stages": STAGES,
                "seats": f"{len(d['team'])} of 10 seats used"}
    raise KeyError(screen)


def search_contacts(query: str, limit: int = 8, extra: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    q = query.strip().lower()
    hits = [c for c in all_contacts(extra)
            if q in c["name"].lower() or q in c["company"].lower() or q in c["email"].lower()
            or q in c["city"].lower() or q == c["status"].lower()]
    return {"query": query, "total": len(hits),
            "results": [{k: c[k] for k in ("id", "name", "company", "email", "owner", "status", "last_contact")}
                        for c in hits[:limit]]}


def find_record(kind: str, name: str, extra: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    q = name.strip().lower()
    pools = {"contact": all_contacts(extra), "company": dataset()["companies"], "deal": dataset()["deals"]}
    pool = pools.get(kind, [])
    exact = [r for r in pool if r["name"].lower() == q]
    partial = exact or [r for r in pool if q in r["name"].lower()]
    return partial[0] if partial else None
