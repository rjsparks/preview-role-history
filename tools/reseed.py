#!/usr/bin/env python3
"""Replace the extracted data with a new seed without losing contributions.

    python tools/reseed.py <seed dir> data

The seed directory is the extractor's output (groups/*.yaml and
reference/people.yaml). Contributions survive, and nothing that carries one is
deleted:

- corrected dates are kept: a start or end marked `contributed: {sources,
  was}` replaces the seed's in the seed's term it pairs with (by `was`, by a
  date nobody marked, or by overlap when neither term overlaps any other,
  both having a latest day), and the rest of that term, and the person's other terms,
  come from the new seed (so a chair whose start a contributor corrected
  still gets the end the datatracker records later). A term marked
  `rejected` keeps the seed's term it pairs with by its dates out, and takes
  that term's present dates. Where the records now give something else for a
  corrected date, or nothing pairs, the correction or rejection is kept and
  listed for a maintainer, as is an entry left with only rejected terms;
- chair entries with status `contributed` (people the seed didn't have) are
  kept, and replace the seed's entry for the same person; if the seed now
  has them, that is listed for a maintainer to turn into marked corrections;
- groups with `datatracker: false` are kept. If the datatracker has since
  learned of the group (same acronym and name), its seed file is used and the
  contributed chairs and sources are merged in. A seed group with the same
  acronym but a different name is a clash for a maintainer to resolve, and
  nothing is written;
- `confirmations` ("This is right") move to the seed's entry for that
  person, which keeps updating from new evidence; a confirmed person the new
  seed no longer has is kept as a contributed entry;
- `rejected` people stay rejected: the seed's entries for them are dropped;
- `overrides` (corrected group fields) are applied over the seed's values;
- a group file the new seed no longer has is kept if it carries any of these;
- people contributors added to people.yaml are kept: people the datatracker
  knows, added by `uuid` (folded into the seed's entry once it has them by
  id, along with chair entries naming them by UUID), and people it doesn't
  know, added by `key`;
- when the datatracker merges two Person records, the merged-away id is
  gone but its UUID stays with the survivor (the seed lists it under
  `merged_uuids`): contributions, confirmations and rejections naming the
  old id move to the survivor, and the old people.yaml entry goes.
"""

import argparse
import datetime
import sys
import unicodedata
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import chairdata as cd  # noqa: E402


def fold(text):
    plain = "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))
    return " ".join(plain.lower().replace("bof", "").split())


def load_yaml(path):
    return yaml.safe_load(path.read_text()) if path.exists() else None


def dump(path, data):
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100))


def contributed(entries):
    return {cd.person_key(e): e for e in entries or [] if isinstance(e, dict) and e.get("status") == "contributed"}


def merge_chairs(seed_chairs, kept, ids):
    """The seed's chairs with contributed entries in place of the seed's for the same person, then the rest.

    ids maps a UUID, or the id of a record merged into another, to the seed's id: a contributed entry
    naming someone that way is the seed's entry for them, and then names them by id.
    """
    kept = {ids.get(k, k): ({**e, "person": ids[k]} if k in ids else e) for k, e in kept.items()}
    out = [kept.pop(cd.person_key(e), e) for e in seed_chairs or []]
    return out + list(kept.values())


def merge_periods(seed_periods, mine_periods, notes, where):
    """The seed's periods with the corrected dates, added terms and rejected terms in mine applied.

    Each corrected or rejected term is paired with the seed's term it stands for (cd.pair_periods): by what
    the records said (`was`, or a date nobody marked), else, for a corrected term, by overlap, when the seed
    term overlaps no other of the person's terms. The person's unmarked terms take part in the pairing by
    dates, so a correction can't take the seed term one of them plainly is.
    """
    claims = [p for p in mine_periods or [] if isinstance(p, dict) and (
        cd.is_rejected(p) or cd.is_corrected(p.get("start")) or cd.is_corrected(p.get("end")))]
    if not claims:
        return seed_periods
    seed_periods = list(seed_periods or [])
    others = [p for p in mine_periods or [] if isinstance(p, dict) and isinstance(p.get("start"), dict)
              and isinstance(p.get("end"), dict) and not any(p is c for c in claims)]
    pairs = cd.pair_periods(claims, seed_periods, others=others, with_others=True)
    paired = {j: i for i, j in pairs.items() if i < len(claims)}
    unmatched = [k for k in range(len(seed_periods)) if k not in pairs.values()]

    def text(p):
        return f"{cd.describe_start(p['start'])} to {cd.describe_end(p['end'])}"

    out = []
    for j, s in enumerate(seed_periods):
        if j not in paired:
            out.append(s)
            continue
        c = claims[paired[j]]
        if cd.is_rejected(c):
            # Kept with the seed's present dates, so the next seed still finds it.
            out.append({"start": s["start"], "end": s["end"], "rejected": c["rejected"]})
            if cd.records_value(c["start"]) != cd.bound_value(s["start"]):
                notes.append(f"{where}: the new seed moves the start of the rejected term {text(c)} to "
                             f"{cd.describe_start(s['start'])}; it stays rejected, check it")
            for k in unmatched:  # a seed term no term of the entry stands for, inside the rejected one's time
                other = seed_periods[k]
                if cd.spans_overlap(cd.certain_span(c), cd.certain_span(other)):
                    notes.append(f"{where}: the new seed's term {text(other)} falls within the rejected term {text(c)} "
                                 f"(now paired with {text(s)}); check whether it is part of it")
            continue
        merged = {}
        for side in ("start", "end"):
            if not cd.is_corrected(c.get(side)):
                merged[side] = s[side]
                continue
            merged[side] = c[side]
            if cd.records_value(c[side]) != cd.bound_value(s[side]):
                notes.append(f"{where}: the records now give {cd.bound_value(s[side])} for the {side} a contributor "
                             f"corrected ({text(c)}); kept the correction, check it")
        kept_notes = [n for n in s.get("notes") or []
                      if not any(n.startswith(f"{side.capitalize()}:") and cd.is_corrected(c.get(side)) for side in ("start", "end"))]
        if kept_notes:
            merged["notes"] = kept_notes
        out.append(merged)
    for i, c in enumerate(claims):
        if i in pairs:
            continue
        if cd.is_rejected(c):
            notes.append(f"{where}: the new seed no longer suggests the rejected term {text(c)}; the rejection is kept")
        elif cd.is_added(c):
            if any(cd.pair_periods([c], [s], values=True) for s in seed_periods):
                notes.append(f"{where}: the records now show a term like the added {text(c)}; check whether it is the same")
        else:
            notes.append(f"{where}: no term in the new seed matches the corrected {text(c)}; kept the correction, check it")
        out.append(c)
    out.sort(key=lambda p: cd.earliest_start(p["start"]) or datetime.date.min)
    # A correction can contradict a term the records give now (a contributor's "still chair" against a
    # recorded reappointment after a gap): both would be shown.
    shown = [p for p in out if not cd.is_rejected(p)]
    for i, a in enumerate(shown):
        for b in shown[i + 1:]:
            if (cd.has_corrections({"periods": [a]}) or cd.has_corrections({"periods": [b]})) \
                    and cd.spans_overlap(cd.shown_span(a), cd.shown_span(b)):
                notes.append(f"{where}: the corrected terms now overlap: {text(a)} and {text(b)}; check them")
    return out


def has_contributions(group):
    chairs = group.get("chairs") or []
    return bool(
        group.get("datatracker") is False or group.get("rejected") or group.get("overrides")
        or any(isinstance(e, dict) and (e.get("status") == "contributed" or e.get("confirmations") or cd.has_corrections(e))
               for e in chairs)
    )


def settle(periods, group, notes, where):
    """Square a merged entry's corrections with the new seed's group and dates, as the update tool does.

    A contributor's "still chair" in a group the seed has since closed ends at the closing (the mark stays,
    so later seeds keep it over the records' end); a corrected term that now ends before it starts is noted.
    """
    for p in periods:
        if cd.is_rejected(p):
            continue
        end = p.get("end")
        if group.get("state") in cd.CLOSED_STATES and cd.is_corrected(end) and end.get("certainty") == "ongoing":
            closed = cd.norm_date(group.get("closed"))
            p["end"] = {"certainty": "group-closed", **({"date": closed} if closed else {}), "contributed": end["contributed"]}
            notes.append(f"{where}: a contributor said they chair on, but the group has closed; their term now ends "
                         f"at the closing")
        if cd.has_corrections({"periods": [p]}):
            first, last = cd.earliest_start(p["start"]), cd.latest_end(p["end"])
            if first and last and last < first:
                notes.append(f"{where}: the corrected term {cd.describe_start(p['start'])} to {cd.describe_end(p['end'])} "
                             f"now ends before it starts; check it")


def overlay(seed, mine, ids, notes, acronym):
    """The seed's group with the contributions in mine applied."""
    if mine.get("overrides"):
        seed["overrides"] = mine["overrides"]
    if mine.get("rejected"):
        seed["rejected"] = [{**r, "person": ids[r["person"]]} if isinstance(r, dict) and r.get("person") in ids else r
                            for r in mine["rejected"]]
    for k, v in (mine.get("overrides") or {}).items():
        seed[k] = v
    rejected = {r.get("person") for r in seed.get("rejected") or [] if isinstance(r, dict)}
    seed["chairs"] = [e for e in seed.get("chairs") or [] if e.get("person") not in rejected]
    by_key = {cd.person_key(e): e for e in seed["chairs"]}
    for e in mine.get("chairs") or []:
        if not isinstance(e, dict):
            continue
        key = ids.get(cd.person_key(e), cd.person_key(e))
        if e.get("status") == "contributed":
            if key in by_key:
                notes.append(f"{acronym}: {e.get('name')}'s entry is wholly contributed, and the seed now has them; "
                             f"mark the corrected dates and set its status back to keep later records coming in")
            continue
        if not cd.has_corrections(e):
            continue
        if key in by_key:
            target = by_key[key]
            where = f"{acronym}: {e.get('name')}"
            target["periods"] = merge_periods(target.get("periods"), e.get("periods"), notes, where)
            settle(target["periods"], seed, notes, where)
            if e.get("sources"):
                target["sources"] = list(dict.fromkeys((target.get("sources") or []) + e["sources"]))
        else:
            sources = list(dict.fromkeys((e.get("sources") or []) + [
                x for p in e.get("periods") or [] for side in ("start", "end") if cd.is_corrected(p.get(side))
                for x in p[side]["contributed"].get("sources") or []] + [
                x for p in e.get("periods") or [] if cd.is_rejected(p) for x in p["rejected"]]))
            notes.append(f"{acronym}: {e.get('name')} has corrected dates but the new seed no longer has them; kept as contributed")
            seed["chairs"].append({**e, "status": "contributed", "sources": sources,
                                   **({"person": key} if isinstance(key, int) else {})})
            by_key[key] = seed["chairs"][-1]
    for e in mine.get("chairs") or []:
        if not isinstance(e, dict) or e.get("status") == "contributed" or not e.get("confirmations"):
            continue
        key = ids.get(cd.person_key(e), cd.person_key(e))
        if key in by_key:
            by_key[key]["confirmations"] = list(dict.fromkeys((by_key[key].get("confirmations") or []) + e["confirmations"]))
        else:
            notes.append(f"{acronym}: {e.get('name')} was confirmed but the new seed no longer has them; kept as contributed")
            seed["chairs"].append({**e, "status": "contributed", **({"person": key} if isinstance(key, int) else {})})
    return seed


def reseed(seed_dir, data_dir, notes=None):
    """Return a list of clashes; write nothing if there are any. Messages for the maintainer go in notes."""
    notes = [] if notes is None else notes
    seed_dir, data_dir = Path(seed_dir), Path(data_dir)
    groups_dir = data_dir / "groups"
    current = {p.stem: load_yaml(p) for p in sorted(groups_dir.glob("*.yaml"))}
    seeded = {p.stem: load_yaml(p) for p in sorted((seed_dir / "groups").glob("*.yaml"))}
    seed_people = load_yaml(seed_dir / "reference" / "people.yaml") or []
    by_uuid = {str(p["uuid"]): p["id"] for p in seed_people if p.get("uuid")}
    by_uuid.update({str(u): p["id"] for p in seed_people for u in p.get("merged_uuids") or ()})
    # Records the datatracker has merged since: an id in people.yaml whose UUID now belongs to another id.
    merged_away = {}
    for p in load_yaml(data_dir / "people.yaml") or []:
        new = by_uuid.get(str(p.get("uuid")))
        if p.get("id") is not None and new is not None and new != p["id"]:
            merged_away[p["id"]] = new
            notes.append(f"{p.get('name')} ({p['id']}) was merged into {new}; what names {p['id']} now names {new}")
    ids = {**by_uuid, **merged_away}

    clashes = []
    result = {}
    for acronym, seed in seeded.items():
        mine = current.get(acronym) or {}
        kept = contributed(mine.get("chairs"))
        if mine.get("datatracker") is False:
            if fold(mine.get("name")) != fold(seed.get("name")):
                clashes.append(f"{acronym}: contributed group {mine.get('name')!r} and datatracker group "
                               f"{seed.get('name')!r} share an acronym; rename the contributed file")
                continue
            # Every chair of a contributed group came from contributors, whatever its status says.
            kept = {cd.person_key(e): {**e, "status": "contributed"} for e in mine.get("chairs") or [] if isinstance(e, dict)}
            seed["sources"] = list(dict.fromkeys((seed.get("sources") or []) + (mine.get("sources") or [])))
        seed = overlay(seed, mine, ids, notes, acronym)
        seed["chairs"] = merge_chairs(seed.get("chairs"), kept, ids)
        for e in seed["chairs"]:
            if isinstance(e, dict) and e.get("periods") and not cd.shown_periods(e):
                notes.append(f"{acronym}: every term the new seed gives {e.get('name')} is one contributors rejected; "
                             f"list them under the group's `rejected` instead")
        result[acronym] = seed
    for acronym, mine in current.items():
        if acronym in result or not mine:
            continue
        if mine.get("datatracker") is False:
            mine["chairs"] = merge_chairs([], {cd.person_key(e): e for e in mine.get("chairs") or []}, ids)
            result[acronym] = mine  # still unknown to the datatracker
        elif has_contributions(mine):
            notes.append(f"{acronym}: not in the new seed (renamed or out of scope?); kept for its contributions")
            result[acronym] = mine
    if clashes:
        return clashes

    for path in groups_dir.glob("*.yaml"):
        if path.stem not in result:
            path.unlink()
    for acronym, data in result.items():
        dump(groups_dir / f"{acronym}.yaml", data)

    # merged_uuids is for reseeding; the survivor's profile is at its primary UUID.
    people = {p["id"]: {k: v for k, v in p.items() if k != "merged_uuids"} for p in seed_people}
    for p in load_yaml(data_dir / "people.yaml") or []:
        # People contributors added: by UUID (dropped once the seed has them by id) or by key.
        if p.get("id") is None and p.get("uuid") and str(p["uuid"]) in by_uuid:
            continue
        if p.get("id") in merged_away:
            continue
        people.setdefault(cd.people_entry_key(p), p)
    dump(data_dir / "people.yaml", [people[k] for k in sorted(people, key=lambda k: (isinstance(k, str), str(k).zfill(12)))])
    return []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("seed_dir")
    ap.add_argument("data_dir")
    args = ap.parse_args(argv)
    notes = []
    clashes = reseed(args.seed_dir, args.data_dir, notes)
    for c in clashes:
        print(c, file=sys.stderr)
    for n in notes:
        print(n)
    return 1 if clashes else 0


if __name__ == "__main__":
    sys.exit(main())
