#!/usr/bin/env python3
"""Check the chair history data.

    python tools/validate.py data                       # check everything
    python tools/validate.py data --base origin/main    # also require sources on changes

With --base, every change a pull request makes to chair entries must carry its
sources, so that reviewers can check the claim, and must be marked so that the
next reseed keeps it: a corrected start or end carries `contributed: {sources,
was}` (`was` being the value it replaced), a term that wasn't one stays in the
file marked `rejected` with its sources, an added term has its start and end
marked `contributed` (and is deleted, not rejected, if it turns out wrong), and
a person the data lacked is added with `status: contributed` and a `sources`
list.

Problems are printed as GitHub Actions annotations when GITHUB_ACTIONS is set.
"""

import argparse
import datetime
import os
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import chairdata as cd  # noqa: E402

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
GROUP_KEYS = ("acronym", "name", "type", "state", "chairs")
GROUP_TYPES = ("wg", "rg", "edwg", "bof")
PERSON_KEY = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def check(data):
    """Return a list of (path, message)."""
    problems = list(data.problems)
    for pid, person in data.people.items():
        if isinstance(pid, int):
            if not UUID.match(str(person.get("uuid") or "")):
                problems.append((data.people_path, f"person {pid} needs `uuid`, their datatracker primary UUID"))
            continue
        if cd.is_uuid(pid):
            # Someone the datatracker knows, added by a contributor before the seed has them.
            if not person.get("name"):
                problems.append((data.people_path, f"person {pid} needs a `name`"))
            continue
        # Someone the datatracker doesn't know about yet.
        if not PERSON_KEY.match(str(pid)):
            problems.append((data.people_path, f"person key {pid!r} must be lower-case letters, digits and hyphens"))
        if person.get("datatracker") is not False:
            problems.append((data.people_path, f"person {pid!r} has no datatracker `id`, so needs `datatracker: false`"))
        if not person.get("name"):
            problems.append((data.people_path, f"person {pid!r} needs a `name`"))
        sources = person.get("sources")
        if not (isinstance(sources, list) and sources and all(isinstance(x, str) and x.strip() for x in sources)):
            problems.append((data.people_path, f"person {pid!r} needs a `sources` list saying how we know of them"))
    for acronym, g in data.groups.items():
        path = g["_path"]

        def bad(msg, path=path):
            problems.append((path, msg))

        for key in GROUP_KEYS:
            if key not in g:
                bad(f"missing `{key}`")
        if g.get("datatracker") is False:
            # A group the datatracker never knew about rests on what contributors tell us.
            sources = g.get("sources")
            if not (isinstance(sources, list) and sources and all(isinstance(x, str) and x.strip() for x in sources)):
                bad("a group with `datatracker: false` needs a `sources` list saying how we know it existed")
            if g.get("type") not in GROUP_TYPES:
                bad(f"`type` must be one of {', '.join(GROUP_TYPES)}")
        elif "datatracker" in g and g["datatracker"] is not True:
            bad("`datatracker` must be true or false")
        if not isinstance(g.get("state"), str) or g["state"] not in cd.STATE_NAMES:
            bad(f"`state` must be one of {', '.join(cd.STATE_NAMES)}")
            continue
        if g.get("acronym") != acronym:
            bad(f"`acronym` is {g.get('acronym')!r} but the file is named {acronym}.yaml")
        for flag in ("bof", "never_chartered"):
            if flag in g and not isinstance(g[flag], bool):
                bad(f"`{flag}` must be true or false")
        areas = g.get("areas")
        still_open = g.get("state") not in cd.CLOSED_STATES

        def area_ok(i, a):
            # Only an open group's current area may be left without an end (`last: null`).
            open_end = still_open and i == len(areas) - 1
            return (isinstance(a, dict) and isinstance(a.get("area"), str) and a["area"].strip()
                    and all(cd.valid_date(cd.norm_date(a[k])) if a.get(k) is not None else (k == "last" and open_end)
                            for k in ("first", "last")))
        if areas is not None and not (isinstance(areas, list) and all(area_ok(i, a) for i, a in enumerate(areas))):
            bad("`areas` must be a list of {area, first, last}, with dates written YYYY-MM-DD, YYYY-MM or YYYY;"
                " only an open group's last area may have `last: null`")
        became = g.get("became")
        if became is not None:
            if not (isinstance(became, dict) and isinstance(became.get("group"), str) and became["group"].strip()):
                bad("`became` must be null or {group, how}: the acronym of the group this one went on as")
            elif became["group"].lower() not in {a.lower() for a in data.groups} or became["group"].lower() == acronym.lower():
                bad(f"`became` names {became['group']!r}, which is not another group here")
        actions = g.get("iesg_actions")
        if actions is not None and not (isinstance(actions, list) and all(
                isinstance(a, dict) and a.get("date") is not None and cd.valid_date(cd.norm_date(a["date"]))
                and isinstance(a.get("decision"), str)
                for a in actions)):
            bad("`iesg_actions` must be a list of {date, decision, url}")
        if g.get("began_as") is not None and not (isinstance(g["began_as"], list) and all(isinstance(a, str) for a in g["began_as"])):
            bad("`began_as` must be a list of acronyms")
        if g.get("chartered") is not None and cd.valid_date(cd.norm_date(g["chartered"])) \
                and not 1900 <= int(cd.norm_date(g["chartered"])[:4]) <= 2999:
            bad("`chartered` must be a date in an IETF group's lifetime")
        if g.get("chartered") is not None and not cd.valid_date(cd.norm_date(g["chartered"])):
            bad("`chartered` must be a date written YYYY-MM-DD, YYYY-MM or YYYY")
        overrides = g.get("overrides")
        if overrides is not None and not (isinstance(overrides, dict) and set(overrides) <= OVERRIDABLE):
            bad(f"`overrides` may only set {', '.join(sorted(OVERRIDABLE))}")
        rejected = g.get("rejected") or []
        rejected_people = set()
        for r in rejected if isinstance(rejected, list) else [None]:
            if not (isinstance(r, dict) and isinstance(r.get("person"), (int, str)) and not isinstance(r["person"], bool)
                    and _string_list(r.get("sources"))):
                bad("each `rejected` item needs `person` and a `sources` list saying why they were not a chair")
                continue
            rejected_people.add(r["person"])
        for problem in _link_problems(g):
            bad(problem)
        closed = g.get("state") in cd.CLOSED_STATES
        closed_on = cd.norm_date(g.get("closed"))
        seen = set()
        if not isinstance(g.get("chairs") or [], list):
            bad("`chairs` must be a list of chair entries")
            continue
        for i, e in enumerate(g.get("chairs") or []):
            where = f"chairs[{i}] ({e.get('name', '?')})" if isinstance(e, dict) else f"chairs[{i}]"
            if not isinstance(e, dict):
                bad(f"{where}: must be a mapping")
                continue
            pid = e.get("person")
            if pid is None:
                if not e.get("name"):
                    bad(f"{where}: needs `person` (datatracker id) or, for someone with no datatracker record, `name`")
            elif isinstance(pid, bool) or not isinstance(pid, (int, str)):
                bad(f"{where}: `person` must be a datatracker person id, or the key of someone added to people.yaml")
                continue
            elif pid not in data.people:
                bad(f"{where}: person {pid!r} is not in data/people.yaml; add them there too")
            if e.get("person") in rejected_people:
                bad(f"{where}: this person is listed under `rejected`; remove one or the other")
            if "confirmations" in e and not _string_list(e["confirmations"]):
                bad(f"{where}: `confirmations` must be a list of sources (an issue, a link or a citation)")
            key = cd.person_key(e)
            if key in seen:
                bad(f"{where}: this person appears twice; put all their periods in one entry")
            seen.add(key)
            if not isinstance(e.get("status"), str) or e["status"] not in cd.STATUSES:
                bad(f"{where}: `status` must be one of {', '.join(cd.STATUSES)}")
                continue
            sources = e.get("sources")
            if sources is not None and not (isinstance(sources, list) and all(isinstance(s, str) and s.strip() for s in sources)):
                bad(f"{where}: `sources` must be a list of non-empty strings (links or citations)")
            periods = e.get("periods")
            if not isinstance(periods, list) or not periods:
                bad(f"{where}: needs at least one period")
                continue
            if not cd.shown_periods(e):
                bad(f"{where}: every period is `rejected`; list the person under the group's `rejected` instead")
            spans = []
            for j, p in enumerate(periods):
                pw = f"{where} period {j + 1}"
                if not isinstance(p, dict) or "start" not in p or "end" not in p:
                    bad(f"{pw}: needs `start` and `end`")
                    continue
                ok = True
                for which in ("start", "end"):
                    for msg in check_bound(p[which], which):
                        bad(f"{pw} {which}: {msg}")
                        ok = False
                    for msg in check_correction(p[which], which):
                        bad(f"{pw} {which}: {msg}")
                if "rejected" in p and not _string_list(p["rejected"]):
                    bad(f"{pw}: `rejected` must be a list of sources saying why this was not a term")
                if not ok or cd.is_rejected(p):
                    continue
                if p["end"].get("certainty") == "ongoing" and closed:
                    bad(f"{pw}: end is `ongoing` but the group is {cd.state_text(g.get('state'))}")
                s, t = cd.earliest_start(p["start"]), cd.latest_end(p["end"])
                if s and t and t < s:
                    bad(f"{pw}: ends before it starts")
                for which in ("start", "end"):
                    f = cd.bound_fields(p[which])
                    if f["not_before"] and f["not_after"] and cd.valid_date(f["not_before"]) and cd.valid_date(f["not_after"]) \
                            and cd.earliest(f["not_after"]) < cd.earliest(f["not_before"]):
                        bad(f"{pw} {which}: `not_after` is before `not_before`")
                if closed_on and cd.valid_date(closed_on) and s and s > cd.latest(closed_on):
                    bad(f"{pw}: starts after the group closed ({closed_on}): a sign that something has gone wrong")
                spans.append((p, s, t))
            # Only certain overlaps: the later period's latest possible start
            # falls before the earlier period's earliest possible end.
            firm = sorted(
                ((cd.firm_start(p["start"]), cd.firm_end(p["end"])) for p, _, _ in spans
                 if cd.firm_start(p["start"])), key=lambda se: se[0]
            )
            for (a1, b1), (a2, _) in zip(firm, firm[1:]):
                if b1 is not None and a2 < b1:
                    shown = "present" if b1 == datetime.date.max else b1
                    bad(f"{where}: periods overlap (one runs {a1} to {shown}, the next starts {a2}); merge them")
    problems += check_area_directors(data)
    return problems


TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def ad_moment(bound):
    """The instant a term bound marks, as UTC, when it has a time; else None."""
    if bound.get("certainty") != "exact" or not bound.get("time"):
        return None
    day = datetime.date.fromisoformat(str(bound["date"]))
    hour, minute = map(int, bound["time"].split(":"))
    local = datetime.datetime.combine(day, datetime.time(hour, minute), ZoneInfo(bound["zone"]))
    return local.astimezone(datetime.timezone.utc)


def check_area_directors(data):
    """Problems in data/area-directors.json, if there is one."""
    ad = data.area_directors
    if ad is None:
        return []
    path = data.area_directors_path
    problems = []

    def bad(msg):
        problems.append((path, msg))

    if not isinstance(ad, dict) or not isinstance(ad.get("terms"), list):
        return [(path, "must be an object with a `terms` list")]
    if not _string_list(ad.get("sources")):
        bad("needs a `sources` list saying where the terms come from")
    for problem in _link_problems(ad, "area-directors"):
        bad(problem)
    names = {}
    spans = {}
    for i, t in enumerate(ad["terms"]):
        where = f"terms[{i}] ({t.get('name', '?')})" if isinstance(t, dict) else f"terms[{i}]"
        if not isinstance(t, dict):
            bad(f"{where}: must be an object")
            continue
        uuid = t.get("person")
        if not (isinstance(uuid, str) and cd.is_uuid(uuid)):
            bad(f"{where}: `person` must be the person's datatracker UUID")
            uuid = None
        if not (isinstance(t.get("name"), str) and t["name"].strip()):
            bad(f"{where}: needs a `name`")
        elif uuid:
            if names.setdefault(uuid, t["name"]) != t["name"]:
                bad(f"{where}: person {uuid} is named {names[uuid]!r} elsewhere; use one name")
        if t.get("area") not in cd.AREAS:
            bad(f"{where}: `area` must be an area acronym ({', '.join(sorted(cd.AREAS))})")
        if "notes" in t and not (isinstance(t["notes"], str) and t["notes"].strip()):
            bad(f"{where}: `notes` must be text; leave it out if there is none")
        ok = True
        for which in ("start", "end"):
            b = t.get(which)
            msgs = check_bound(b, which)
            if not msgs and b.get("certainty") == "group-closed":
                msgs = ["`group-closed` is for chairs; an area's end is a date"]
            if not msgs and b.get("time") is not None:
                if b.get("certainty") != "exact":
                    msgs.append("a `time` needs `certainty: exact`")
                if not (isinstance(b["time"], str) and TIME.match(b["time"])):
                    msgs.append(f"`time` must be written HH:MM, not {b['time']!r}")
                try:
                    ZoneInfo(str(b.get("zone")))
                except (ZoneInfoNotFoundError, ValueError):
                    msgs.append(f"`zone` must be a time zone name such as Europe/Prague, not {b.get('zone')!r}")
                if b.get("basis") not in cd.AD_BASES:
                    msgs.append(f"`basis` must be one of {', '.join(cd.AD_BASES)}")
            elif not msgs and any(k in b for k in ("zone", "basis")):
                msgs.append("`zone` and `basis` go with a `time`")
            for msg in msgs:
                bad(f"{where} {which}: {msg}")
                ok = False
        meetings = [t.get("first_meeting"), t.get("last_meeting")]
        if not isinstance(meetings[0], int) or not (meetings[1] is None or isinstance(meetings[1], int)):
            bad(f"{where}: `first_meeting` must be a meeting number, and `last_meeting` one or null")
        elif ok and (meetings[1] is None) != (t["end"].get("certainty") == "ongoing"):
            bad(f"{where}: `last_meeting` is null exactly when the term is ongoing")
        elif meetings[1] is not None and meetings[1] < meetings[0]:
            bad(f"{where}: `last_meeting` is before `first_meeting`")
        if not ok:
            continue
        s, e = ad_moment(t["start"]), ad_moment(t["end"])
        if s and e and e <= s:
            bad(f"{where}: ends before it starts")
        elif not (s and e) and cd.earliest_start(t["start"]) and cd.latest_end(t["end"]) \
                and cd.latest_end(t["end"]) < cd.earliest_start(t["start"]):
            bad(f"{where}: ends before it starts")
        if uuid:
            # An untimed bound is its day anywhere on Earth: only certain overlaps are reported.
            first, last = cd.firm_start(t["start"]), cd.firm_end(t["end"])
            if s is None and first:
                s = datetime.datetime.combine(first, datetime.time(12), datetime.timezone.utc) + datetime.timedelta(days=1)
            if e is None and last and last != datetime.date.max:
                e = datetime.datetime.combine(last, datetime.time(10), datetime.timezone.utc) - datetime.timedelta(days=1)
            if s and (e or last == datetime.date.max):  # an end known only loosely can't show an overlap
                spans.setdefault(uuid, []).append((s, e, where))
    # One seat at a time: a term may begin the moment the last one ended (APP into ART), not before.
    for terms in spans.values():
        terms.sort(key=lambda x: x[0])
        for (s1, e1, w1), (s2, _, w2) in zip(terms, terms[1:]):
            if e1 is None or s2 < e1:
                bad(f"{w2}: overlaps {w1}")
    return problems


OVERRIDABLE = {"name", "state", "parent", "areas", "started", "closed", "bof", "never_chartered", "chartered", "became"}


def _string_list(value):
    return isinstance(value, list) and bool(value) and all(isinstance(x, str) and x.strip() for x in value)


def _link_problems(node, where="group"):
    """Links anywhere in a group file must be http(s): no javascript: or data: links reach the site."""
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, str) and (k == "url" or k.endswith("_url")) and v and not v.startswith(("https://", "http://")):
                yield f"{where}.{k}: links must start with https://"
            elif isinstance(v, str) and k != "url_template" and re.match(r"^\s*(javascript|data|vbscript):", v, re.I):
                yield f"{where}.{k}: links must start with https://"
            else:
                yield from _link_problems(v, f"{where}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            if isinstance(v, str) and re.match(r"^\s*(javascript|data|vbscript):", v, re.I):
                yield f"{where}[{i}]: links must start with https://"
            else:
                yield from _link_problems(v, f"{where}[{i}]")


def check_bound(b, which):
    if not isinstance(b, dict):
        return ["must be a mapping with `certainty`"]
    c = b.get("certainty")
    if not isinstance(c, str) or c not in cd.CERTAINTIES:
        return [f"`certainty` must be one of {', '.join(cd.CERTAINTIES)}"]
    msgs = []
    if which == "start" and c in ("ongoing", "group-closed"):
        msgs.append(f"`{c}` only makes sense for an end")
    f = cd.bound_fields(b)
    needed = list(cd.CERTAINTIES[c])
    if c == "evidence-only":
        needed.append("not_after" if which == "start" else "not_before")
    for k in needed:
        if not f[k]:
            msgs.append(f"`{c}` needs `{k}`")
    for k, v in f.items():
        if v is not None and not cd.valid_date(v):
            msgs.append(f"`{k}` must be a date written YYYY-MM-DD, YYYY-MM or YYYY, not {v!r}")
    return msgs


def check_correction(b, which):
    """A corrected start or end: `contributed: {sources, was}`, `was` being the seed's value it replaced."""
    if not isinstance(b, dict) or "contributed" not in b:
        return []
    c = b["contributed"]
    if not isinstance(c, dict) or not _string_list(c.get("sources")):
        return ["`contributed` must be a mapping with a `sources` list saying where the correction comes from"]
    if c.get("was") is not None:
        return [f"`contributed.was`: {msg}" for msg in check_bound(c["was"], which)]
    return []


def period_changes(old, new, new_sources=False):
    """What a pull request did to one entry's periods: problems, in words.

    old and new pair as the reseed pairs a correction with the seed (cd.pair_periods, here also by marked
    dates). Every change must be one the next reseed keeps, and carry its sources: a corrected date marked
    `contributed` with `was`, what the records said, an added term marked, a term that wasn't one marked
    `rejected`. An added term that wasn't one is deleted: no seed has it to bring back. Taking a mark off puts
    back what the records said; that, taking a rejection back and deleting an added term need a reason in the
    entry's `sources` (new_sources).
    """
    def text(p):
        return f"{cd.describe_start(p['start'])} to {cd.describe_end(p['end'])}"

    def same_marked(a, b):
        """The same bound, the same records value and the same mark, whatever form YAML gave the dates."""
        return cd.same_bound(a, b) and cd.records_value(a) == cd.records_value(b) \
            and cd.is_corrected(a) == cd.is_corrected(b)

    def shaped(p):
        return isinstance(p, dict) and isinstance(p.get("start"), dict) and isinstance(p.get("end"), dict)

    old = [p for p in old if shaped(p)]
    new = [p for p in new if shaped(p)]
    rest_old, rest_new = list(old), []
    for p in new:
        if p in rest_old:
            rest_old.remove(p)  # unchanged
        else:
            rest_new.append(p)
    pairs = cd.pair_periods(rest_new, rest_old, values=True)
    problems = []
    for i, p in enumerate(rest_new):
        if i not in pairs:
            for side in ("start", "end"):
                b = p[side]
                if cd.is_rejected(p):
                    problems.append(f"the term {text(p)} is marked `rejected` but it isn't one the data had; "
                                    f"mark the period as it stood")
                    break
                if not cd.is_corrected(b) and not (side == "end" and b.get("certainty") == "ongoing"):
                    problems.append(f"the added term {text(p)} needs its {side} marked `contributed` with its sources")
                elif cd.is_corrected(b) and cd.records_value(b) is not None:
                    problems.append(f"the added term {text(p)}: drop `was` from its {side}'s `contributed`; "
                                    f"the records had no such term")
            continue
        o = rest_old[pairs[i]]
        if (p.get("notes") or []) != (o.get("notes") or []):
            problems.append(f"the term {text(p)}: its `notes` are written by the seed; leave them as they are")
        if cd.is_rejected(o) and not cd.is_rejected(p) and not new_sources:
            problems.append(f"the term {text(p)} is no longer marked `rejected`; add the reason to the entry's `sources`")
        if cd.is_rejected(p):
            if cd.is_added(o):
                problems.append(f"the term {text(p)} was added by a contributor, so no seed will bring it back; "
                                f"delete it instead of marking it `rejected`, with the reason in the entry's `sources`")
            elif not (same_marked(p["start"], o["start"]) and same_marked(p["end"], o["end"])):
                problems.append(f"the term {text(p)} is marked `rejected`; leave its dates as they were")
            continue
        for side in ("start", "end"):
            b, ob = p[side], o[side]
            if cd.is_corrected(b):
                expected = cd.records_value(ob)
                was = cd.records_value(b)
                if expected is None and was is not None:
                    problems.append(f"the term {text(p)}: its {side} was added by a contributor; drop `was`")
                elif expected is not None and was != expected:
                    problems.append(f"the term {text(p)}: its {side}'s `contributed.was` must be what the records "
                                    f"said, {expected}")
                elif not cd.is_corrected(ob) and cd.same_bound(b, ob):
                    problems.append(f"the term {text(p)}: its {side} is marked `contributed` but not changed")
            elif cd.is_corrected(ob):
                said = cd.records_value(ob)
                if said is None:
                    problems.append(f"the term {text(p)}: its {side} was added by a contributor; keep it marked "
                                    f"`contributed`, or delete the term with the reason in the entry's `sources`")
                elif cd.bound_value(b) != said:
                    problems.append(f"the term {text(p)}: its {side} is no longer marked as a contributor's correction, "
                                    f"but isn't what the records said ({said}), which the next reseed would put back; "
                                    f"to change the correction, keep the mark")
                elif not new_sources:
                    problems.append(f"the term {text(p)}: its {side} is no longer marked as a contributor's correction "
                                    f"(the next reseed would put back {cd.records_value(ob)}); add the reason to the "
                                    f"entry's `sources`")
            elif not cd.same_bound(b, ob):
                problems.append(f"the term {text(p)} changes its {side}; mark it `contributed` with its sources and "
                                f"`was`, what it replaces ({cd.bound_value(ob)})")
    for j, o in enumerate(rest_old):
        if j in pairs.values():
            continue
        if cd.is_added(o, even_rejected=True):
            if not new_sources:
                problems.append(f"the added term {text(o)} was deleted; add the reason to the entry's `sources`")
        else:
            problems.append(f"the term {text(o)} was removed; keep it and mark it `rejected` with sources, so the "
                            f"next reseed doesn't bring it back")
    return problems


def changed_without_sources(data, base, repo_root):
    """Entries a change adds or alters that carry no sources."""
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD", "--", "data/groups"],
        cwd=repo_root, capture_output=True, text=True, check=True,
    ).stdout.split()
    problems = []
    for name in out:
        acronym = Path(name).stem
        g = data.groups.get(acronym)
        if g is None:
            continue  # deleted; reviewers see that in the diff
        show = subprocess.run(["git", "show", f"{base}:{name}"], cwd=repo_root, capture_output=True, text=True)
        before = {}
        if show.returncode == 0:
            for e in (yaml.safe_load(show.stdout) or {}).get("chairs") or []:
                before[cd.person_key(e)] = e
        for e in g.get("chairs") or []:
            if not isinstance(e, dict):
                continue
            old = before.get(cd.person_key(e))
            if old is not None and strip_sources(old) == strip_sources(e):
                continue
            if old is not None and e.get("status") != "contributed" and \
                    strip_periods(old) == strip_periods(e) and old.get("periods") != e.get("periods"):
                # Corrected dates and rejected terms carry their own sources, and keep the entry updating.
                added_sources = bool({s for s in e.get("sources") or [] if isinstance(s, str)}
                                     - {s for s in old.get("sources") or [] if isinstance(s, str)})
                problems += [(g["_path"], f"{e.get('name', '?')}: {msg}")
                             for msg in period_changes(old.get("periods") or [], e.get("periods") or [], added_sources)]
                continue
            verb = "adds" if old is None else "changes"
            confirming = old is not None and strip_confirmations(old) == strip_confirmations(e)
            if not e.get("sources") and not confirming:
                problems.append((g["_path"], f"this change {verb} the entry for {e.get('name', '?')}; "
                                             f"add a `sources` list saying where the information comes from"))
            if not confirming and e.get("status") != "contributed":
                problems.append((g["_path"], f"this change {verb} the entry for {e.get('name', '?')}; mark each "
                                             f"corrected start or end `contributed` (or, for a person the data "
                                             f"lacked, set `status: contributed`) so the next reseed keeps it"))
    return problems


def strip_sources(e):
    return {k: v for k, v in e.items() if k != "sources"}


def strip_periods(e):
    """An entry without what a correction may change: its periods, sources and confirmations."""
    return {k: v for k, v in e.items() if k not in ("periods", "sources", "confirmations")}


def strip_confirmations(e):
    """An entry without its confirmations: adding one is not a change to the record."""
    return {k: v for k, v in e.items() if k not in ("sources", "confirmations")}


def report(problems, repo_root):
    gha = os.environ.get("GITHUB_ACTIONS") == "true"
    for path, msg in problems:
        rel = os.path.relpath(path, repo_root)
        print(f"::error file={rel}::{msg}" if gha else f"{rel}: {msg}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data_dir")
    ap.add_argument("--base", help="git ref to compare with; changed entries must then have sources")
    args = ap.parse_args(argv)
    data_dir = Path(args.data_dir).resolve()
    repo_root = data_dir.parent
    data = cd.load(data_dir)
    problems = check(data)
    if args.base and problems:
        print("The sources check runs once these problems are fixed.")
    elif args.base:
        problems += changed_without_sources(data, args.base, repo_root)
    report(problems, repo_root)
    if problems:
        print(f"{len(problems)} problem(s) found.")
        return 1
    ads = len(data.area_directors["terms"]) if data.area_directors else 0
    print(f"OK: {len(data.groups)} groups, {len(data.people)} people, {ads} AD terms.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
