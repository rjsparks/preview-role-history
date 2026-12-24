"""Load the chair history data and describe it in words.

Shared by validate.py and render.py.
"""

import calendar
import datetime
import json
import re
from pathlib import Path

import yaml

STATUSES = {
    "confirmed": "from datatracker records",
    "unconfirmed": "unconfirmed: suggested by indirect evidence",
    "contributed": "added or corrected by a contributor",
}

# Which date fields each certainty label needs, for a start and for an end.
CERTAINTIES = {
    "exact": ("date",),
    "approximate": ("date",),
    "announced": ("date",),  # dated by an announcement or list message about the change
    "on-or-before": ("date",),
    "between": ("not_before",),
    "group-closed": (),  # date optional: some groups closed without a dated record
    "evidence-only": (),  # start needs not_after, end needs not_before (checked separately)
    "ongoing": (),
}
# Area Director terms, maintained by hand (from the secretariat's records); people named by datatracker UUID.
AREA_DIRECTORS = "area-directors.json"
# The datatracker's area acronyms (groups of type area), current and concluded.
AREAS = {"app", "art", "gen", "int", "ipng", "mgt", "ops", "ops-old", "osi", "rai", "rtg", "sap", "sec", "sub", "tsv",
         "usv", "wit"}
# What a term's start or end time marks.
AD_BASES = {
    "plenary": "the plenary where NomCom seats ADs",
    "announcement": "an announcement: a mid-term appointment or an area reorganisation",
    "effective": "the time a resignation took effect",
}
CLOSED_STATES = {"conclude", "bof-conc", "abandon", "replaced"}
# The datatracker's names for its group state slugs (ietf.name GroupStateName), for people to read.
STATE_NAMES = {
    "bof": "BOF", "proposed": "Proposed", "active": "Active", "dormant": "Dormant", "conclude": "Concluded",
    "unknown": "Unknown", "abandon": "Abandoned", "bof-conc": "BOF Concluded", "replaced": "Replaced",
}


def state_text(slug):
    """A group state as it reads mid-sentence: "conclude" -> "concluded", "bof-conc" -> "BOF concluded"."""
    name = STATE_NAMES.get(slug)
    if name is None:
        return slug or "state unknown"
    return " ".join(w if w.isupper() else w.lower() for w in name.split())
DATATRACKER = "https://datatracker.ietf.org"

_PARTIAL_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def norm_date(value):
    """Return a date field as a string, whatever YAML made of it."""
    if value is None:
        return None
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()[:10]
    return str(value)


def valid_date(value):
    """True for YYYY, YYYY-MM or YYYY-MM-DD that names a real date."""
    if not _PARTIAL_DATE.match(value):
        return False
    parts = [int(p) for p in value.split("-")]
    try:
        datetime.date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
    except ValueError:
        return False
    return True


def earliest(value):
    """The first day a partial date could mean."""
    parts = value.split("-")
    return datetime.date(int(parts[0]), int(parts[1]) if len(parts) > 1 else 1, int(parts[2]) if len(parts) > 2 else 1)


def latest(value):
    """The last day a partial date could mean."""
    parts = value.split("-")
    year = int(parts[0])
    if len(parts) == 1:
        return datetime.date(year, 12, 31)
    month = int(parts[1])
    if len(parts) == 2:
        return datetime.date(year, month, calendar.monthrange(year, month)[1])
    return datetime.date(year, month, int(parts[2]))


def bound_fields(bound):
    return {k: norm_date(bound.get(k)) for k in ("date", "not_before", "not_after")}


def earliest_start(start):
    f = bound_fields(start)
    value = f["not_before"] or f["date"] or f["not_after"]
    return earliest(value) if value and valid_date(value) else None


def latest_end(end):
    f = bound_fields(end)
    if end.get("certainty") == "ongoing":
        return datetime.date.max
    value = f["not_after"] or f["date"]
    return latest(value) if value and valid_date(value) else None


def firm_start(start):
    """The latest day a firmly dated start could be, or None if it is not firm."""
    f = bound_fields(start)
    if start.get("certainty") in ("exact", "approximate", "announced") and f["date"] and valid_date(f["date"]):
        return latest(f["date"])
    return None


def firm_end(end):
    """The earliest day a firmly dated end could be, or None if it is not firm."""
    f = bound_fields(end)
    if end.get("certainty") == "ongoing":
        return datetime.date.max
    if end.get("certainty") in ("exact", "approximate", "announced", "group-closed") and f["date"] and valid_date(f["date"]):
        return earliest(f["date"])
    return None


def describe_start(b):
    f, c = bound_fields(b), b.get("certainty")
    if c in ("exact", "group-closed"):
        return f["date"]
    if c == "approximate":
        return f"about {f['date']}"
    if c == "announced":
        return f"{f['date']} (announced)"
    if c == "on-or-before":
        return f"by {f['date']}" + (f", after {f['not_before']}" if f["not_before"] else "")
    if c == "between":
        return f"between {f['not_before']} and {f['not_after']}" if f["not_after"] else f"after {f['not_before']}"
    if c == "evidence-only":
        return f"by {f['not_after']}" if f["not_after"] else "unknown"
    return "unknown"


def describe_end(b):
    f, c = bound_fields(b), b.get("certainty")
    if c == "ongoing":
        return "present"
    if c == "exact":
        return f["date"]
    if c == "approximate":
        return f"about {f['date']}"
    if c == "announced":
        return f"{f['date']} (announced)"
    if c == "group-closed":
        return f"{f['date']} (group closed)" if f["date"] else "group closed (date unknown)"
    if c == "between":
        return f"between {f['not_before']} and {f['not_after']}" if f["not_after"] else f"after {f['not_before']}"
    if c == "evidence-only":
        return f"after {f['not_before']}" if f["not_before"] else "unknown"
    if c == "on-or-before":
        return f"ended by {f['date']}"
    return "unknown"


BOF_STATES = {"bof", "bof-conc"}
BOF_END_MARGIN = datetime.timedelta(days=14)  # an end known only to within days after chartering
CHARTER_MARGIN = datetime.timedelta(days=30)  # chairs named at chartering can predate the state change by days


def latest_start(start):
    """The latest day a start could be, or None if nothing bounds it."""
    f = bound_fields(start)
    value = f["date"] if start.get("certainty") in ("exact", "approximate", "announced", "on-or-before") else f["not_after"]
    return latest(value) if value and valid_date(value) else None


def earliest_end(end):
    """The earliest day an end could be, or None if nothing bounds it."""
    if end.get("certainty") == "ongoing":
        return datetime.date.max
    f = bound_fields(end)
    value = f["date"] if end.get("certainty") in ("exact", "approximate", "announced", "group-closed") else f["not_before"]
    return earliest(value) if value and valid_date(value) else None


def never_chartered(group):
    """A BOF never chartered under its own acronym, whatever state the datatracker gives it.

    It may still have gone on as a group under another acronym: see its `became`.
    """
    return bool(group.get("never_chartered")) or group.get("state") in BOF_STATES


def bof_phase(group, period):
    """"bof" for chairing only the BOF, "bof-wg" for the BOF and then the WG, or None.

    None also covers periods whose dates are too uncertain to place against
    the chartering date.
    """
    if never_chartered(group):
        return "bof"
    if not group.get("bof"):
        return None
    chartered = group.get("chartered")
    if not chartered or not valid_date(norm_date(chartered)):
        return None
    chartered = earliest(norm_date(chartered))
    # Ended before chartering, or could only have run a few days past it: a charter page or announcement
    # dated just after chartering is what bounds the end (oauth, Mark Nottingham: chartered 2009-05-12,
    # gone from the charter page last modified 2009-05-15).
    end, could_end = latest_end(period["end"]), earliest_end(period["end"])
    if end is not None and (end < chartered or (could_end is not None and could_end < chartered
                                                 and end <= chartered + BOF_END_MARGIN)):
        return "bof"
    start, finish = latest_start(period["start"]), earliest_end(period["end"])
    if start is not None and finish is not None and start < chartered - CHARTER_MARGIN and finish >= chartered:
        return "bof-wg"
    return None


def is_uncertain(bound, which):
    """Whether a boundary is worth asking someone about."""
    c = bound.get("certainty")
    if which == "end" and c == "ongoing":
        return False
    return c not in ("exact",)


class Data:
    def __init__(self, groups, people, problems, people_path=None, area_directors=None, area_directors_path=None):
        self.people_path = people_path
        self.area_directors = area_directors  # the parsed area-directors.json, or None if there is none
        self.area_directors_path = area_directors_path
        self.groups = groups  # acronym -> group dict
        self.people = people  # id -> person dict
        self.problems = problems  # load errors: (path, message)

    def chairs_by_person(self):
        """person key -> list of (group, entry). Key is the id, or "name:<name>" for people without one."""
        result = {}
        for g in self.groups.values():
            for e in shown_chairs(g):
                result.setdefault(person_key(e), []).append((g, e))
        return result


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def people_entry_key(p):
    """How chair entries refer to a people.yaml entry.

    By datatracker id (the seed); by datatracker UUID (someone the
    datatracker knows whom a contributor added, before the seed has them);
    or by a contributor-chosen key (someone the datatracker doesn't know).
    """
    if p.get("id") is not None:
        return p["id"]
    if p.get("uuid"):
        return str(p["uuid"])
    return p["key"]


def is_uuid(key):
    return isinstance(key, str) and bool(UUID_RE.match(key))


def is_contributed_person(key):
    """A people.yaml key for someone the datatracker doesn't know (not an id, a UUID or a bare name)."""
    return isinstance(key, str) and not key.startswith("name:") and not is_uuid(key)


def bound_value(bound):
    """What a start or end says, without its notes or contribution marks: for comparing two of them."""
    if not isinstance(bound, dict):
        return bound
    out = {"certainty": bound.get("certainty")}
    out.update({k: v for k, v in bound_fields(bound).items() if v is not None})
    return out


def same_bound(a, b):
    return bound_value(a) == bound_value(b)


def is_corrected(bound):
    """A start or end a contributor corrected: it carries `contributed: {sources, was}`."""
    return isinstance(bound, dict) and bound.get("contributed") is not None


def is_rejected(period):
    """A term the seed suggests that contributors showed was not one: kept, marked, and not shown."""
    return isinstance(period, dict) and bool(period.get("rejected"))


def shown_periods(entry):
    return [p for p in entry.get("periods") or [] if not is_rejected(p)]


def shown_chairs(group):
    """A group's chair entries with a term to show: one whose every term is rejected is not a chair here."""
    return [e for e in group.get("chairs") or [] if isinstance(e, dict) and shown_periods(e)]


def has_corrections(entry):
    return any(is_rejected(p) or is_corrected(p.get("start")) or is_corrected(p.get("end"))
               for p in entry.get("periods") or [] if isinstance(p, dict))


def records_value(bound):
    """What the records said for a start or end: the value a correction replaced (`was`), or the bound itself.

    None for a date a contributor added (marked, with no `was`): the records said nothing there.
    """
    if is_corrected(bound):
        was = bound["contributed"].get("was") if isinstance(bound["contributed"], dict) else None
        return bound_value(was) if isinstance(was, dict) else None
    return bound_value(bound)


def is_added(period, even_rejected=False):
    """A term contributors added: a marked date with no `was`, so no term in the records to pair it with.

    A rejected one counts only with even_rejected (earlier rules let contributors reject an added term).
    """
    return (even_rejected or not is_rejected(period)) and any(
        is_corrected(period.get(side)) and records_value(period.get(side)) is None for side in ("start", "end"))


def records_span(period):
    """The first and last day a term could cover, by what the records said; None if either is unbounded.

    An ongoing end runs to date.max. An end with no latest day (evidence-only, between with no `not_after`,
    an undated group-closed) leaves the term unbounded, and so does a start with no date at all.
    """
    start, end = (records_value(period.get(side)) or bound_value(period.get(side)) for side in ("start", "end"))
    first, last = earliest_start(start), latest_end(end)
    return None if first is None or last is None else (first, last)


def shown_span(period):
    """The first and last day a term could cover, as it is shown; None if either is unbounded."""
    first, last = earliest_start(period.get("start") or {}), latest_end(period.get("end") or {})
    return None if first is None or last is None else (first, last)


def spans_overlap(a, b):
    """Two records spans share more than a boundary day."""
    return a is not None and b is not None and a[0] < b[1] and b[0] < a[1]


def weak_bound(value):
    """An end too common to pair terms on by itself: ongoing, or group-closed with no date."""
    return value.get("certainty") == "ongoing" or (value.get("certainty") == "group-closed" and not value.get("date"))


def pair_periods(claims, targets, values=False, others=()):
    """claim index -> target index: which term in targets each term in claims stands for.

    Terms pair by what the records said: a corrected date's `was`, or a date nobody marked. The pair with the
    most such dates in common wins, and on a tie an unmarked term (in others) goes first. An ongoing end alone
    is too common to pair on, and so is an undated group-closed one (weak_bound), unless it is the only one on
    each side. A pair made on a single date (a start and an ongoing end together are not one) also needs the
    target to overlap no other unpaired term of the entry: a target the seed made by merging two terms has the
    first one's start and the second one's end. A
    term that pairs that way with nothing pairs by overlap: with the one unpaired target its dates overlap, if
    that target overlaps no other unpaired term of the entry. Both must have a latest day (records_span), and
    sharing only a boundary day is not overlapping. A rejected term pairs only
    by its dates: overlap would hide a real term next to it. Added terms pair with nothing, unless values is
    set (comparing two versions of the data): then marked dates count too. Others are the entry's unmarked
    terms: they pair by their dates too, so a claim can't take a target that plainly is one of them, but
    their pairs are not returned.
    """
    every = list(claims) + list(others)

    def end_said(p, own):
        b = p.get("end")
        v = records_value(b)
        return bound_value(b) if v is None and values and own else v

    def lone_closing(b, terms, own):
        return b == {"certainty": "group-closed"} and sum(end_said(p, own) == b for p in terms) == 1

    def score(c, t):
        n = 0.0
        for side in ("start", "end"):
            a, b = records_value(c.get(side)), records_value(t.get(side))
            if values and a is None:
                a, b = bound_value(c.get(side)), bound_value(t.get(side))
            if a is not None and a == b:
                lone = side == "end" and lone_closing(a, every, True) and lone_closing(b, targets, False)
                n += 0.5 if weak_bound(a) and not lone else 1
        return n

    def alone_on(j, i, paired):
        """Target j overlaps no term of the entry but every[i] that is unpaired and could be the records' own
        (an added term never is)."""
        span = records_span(targets[j])
        return all(k == i or k in paired or (is_added(every[k]) and not values)
                   or not spans_overlap(span, records_span(every[k])) for k in range(len(every)))

    pairs, taken = {}, set()
    candidates = sorted(((score(c, t), i, j) for i, c in enumerate(every) if i >= len(claims) or values or not is_added(c)
                         for j, t in enumerate(targets)), key=lambda x: (-x[0], x[1] < len(claims), x[1], x[2]))
    for n, i, j in candidates:
        if n >= 1 and i not in pairs and j not in taken and (n >= 1.5 or alone_on(j, i, pairs)):
            pairs[i] = j
            taken.add(j)
    scored = dict(pairs)
    for i, c in enumerate(claims):
        if i in pairs or is_rejected(c) or (is_added(c) and not values):
            continue
        span = records_span(c)
        overlapping = [j for j, t in enumerate(targets) if j not in taken and not is_rejected(t)
                       and spans_overlap(span, records_span(t))]
        if len(overlapping) != 1:
            continue
        if alone_on(overlapping[0], i, scored):
            pairs[i] = overlapping[0]
            taken.add(overlapping[0])
    return {i: j for i, j in pairs.items() if i < len(claims)}


def person_key(entry):
    return entry["person"] if entry.get("person") is not None else f"name:{entry.get('name', '')}"


def load(data_dir):
    data_dir = Path(data_dir)
    problems = []
    groups = {}
    for path in sorted((data_dir / "groups").glob("*.yaml")):
        try:
            g = yaml.safe_load(path.read_text())
        except yaml.YAMLError as err:
            problems.append((path, f"not valid YAML: {err}"))
            continue
        if not isinstance(g, dict):
            problems.append((path, "must be a mapping"))
            continue
        g["_path"] = path
        groups[path.stem] = g
    people = {}
    people_path = data_dir / "people.yaml"
    try:
        for p in yaml.safe_load(people_path.read_text()) or []:
            people[people_entry_key(p)] = p
    except (yaml.YAMLError, KeyError, TypeError) as err:
        problems.append((people_path, f"could not be read: {err}"))
    # A contributor may name someone the datatracker knows by their UUID before the seed has them
    # by id; once it does, both are the same person.
    by_uuid = {str(p["uuid"]): pid for pid, p in people.items() if isinstance(pid, int) and p.get("uuid")}
    for g in groups.values():
        for e in g.get("chairs") or []:
            if isinstance(e, dict) and isinstance(e.get("person"), str) and e["person"] in by_uuid:
                e["person"] = by_uuid[e["person"]]
    area_directors = None
    ad_path = data_dir / AREA_DIRECTORS
    if ad_path.exists():
        try:
            area_directors = json.loads(ad_path.read_text(encoding="utf-8"))
        except ValueError as err:
            problems.append((ad_path, f"not valid JSON: {err}"))
    return Data(groups, people, problems, people_path, area_directors, ad_path)
