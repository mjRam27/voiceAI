from app.demo import sample_data as data
from app.demo.tour_tools import TourToolkit


def test_dataset_has_1024_unique_contacts_and_is_deterministic():
    d = data.dataset()
    assert len(d["contacts"]) == 1024
    assert len({c["name"] for c in d["contacts"]}) == 1024
    assert len({c["email"] for c in d["contacts"]}) == 1024
    data.dataset.cache_clear()
    again = data.dataset()
    assert [c["email"] for c in again["contacts"]] == [c["email"] for c in d["contacts"]]


def test_company_contact_counts_add_up():
    d = data.dataset()
    assert sum(c["contacts"] for c in d["companies"]) == 1024


def test_overview_and_forecast_are_consistent():
    ov, fc = data.overview(), data.forecast()
    assert ov["contacts"] == 1024
    assert fc["already_won"] == ov["won_this_month"]
    assert fc["already_won"] <= fc["expected"] <= fc["best_case"]


def test_every_screen_has_a_summary_and_targets():
    for screen in data.SCREENS:
        assert data.screen_summary(screen)
        assert data.TOUR_TARGETS[screen]


def _toolkit():
    events = []
    t = TourToolkit()
    t.subscribe(lambda kind, p: events.append(p))
    return t, events


def test_show_screen_navigates_and_returns_facts():
    t, events = _toolkit()
    result = t.show_screen("Forecast")
    assert result["ok"] and result["facts"]["target"] == data.MONTHLY_TARGET
    assert events[0] == {"action": "navigate", "screen": "forecast"}
    assert events[1] == {"action": "chips", "options": data.NEXT_STEPS["forecast"]}


def test_unknown_screen_is_refused_without_ui_change():
    t, events = _toolkit()
    assert t.show_screen("payroll")["ok"] is False
    assert events == []


def test_point_at_only_allows_targets_on_current_screen():
    t, events = _toolkit()
    t.show_screen("contacts")
    assert t.point_at("import-button")["ok"]
    assert t.point_at("forecast-expected")["ok"] is False
    assert t.point_at("nav-deals")["ok"]  # sidebar links are always visible


def test_search_and_open_record():
    t, events = _toolkit()
    first = data.dataset()["contacts"][0]
    found = t.search_contacts(first["last_name"])
    assert found["total"] >= 1 and any(r["id"] == first["id"] for r in found["results"])
    opened = t.open_record("contact", first["name"])
    assert opened["ok"] and opened["record"]["email"] == first["email"]
    assert {"action": "open", "kind": "contact", "id": first["id"]} in events
    assert t.open_record("contact", "Nobody Atall")["ok"] is False


def test_open_message_and_draft_reply_stay_in_the_inbox():
    t, events = _toolkit()
    assert t.draft_reply("Thursday 10:00 works")["ok"] is False  # nothing open yet
    first = data.dataset()["inbox"][0]
    opened = t.open_message(first["from"].split()[-1])  # by sender's last name
    assert opened["ok"] and opened["number"] == 1 and "twelve seats" in opened["body"]
    assert opened["suggested_replies"]
    assert {"action": "open_message", "index": 0} in events
    assert not any(e.get("action") == "open" for e in events)  # never jumps to the contact
    assert t.open_message("2")["from"] == data.dataset()["inbox"][1]["from"]
    drafted = t.draft_reply("Hi, Thursday at 10:00 works for us.")
    assert drafted["ok"] and events[-1]["action"] == "draft_reply" and events[-1]["index"] == 1
    assert t.open_message("nobody-here")["ok"] is False


def test_chips_are_capped():
    t, events = _toolkit()
    shown = t.suggest_next(["Deals", "Forecast", "Inbox", "Reports", "x" * 80])["shown"]
    assert shown == ["Deals", "Forecast", "Inbox"]
