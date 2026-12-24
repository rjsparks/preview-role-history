"""Tests for validate.py and render.py: python -m unittest discover tools"""

import contextlib
import copy
import datetime
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import chairdata as cd  # noqa: E402
import render  # noqa: E402
import reseed  # noqa: E402
import validate  # noqa: E402

PEOPLE = [{"id": 1, "name": "Ada Chair", "uuid": "00000000-0000-4000-8000-000000000001"}]


def group(**overrides):
    g = {
        "acronym": "abc", "name": "A Big Charter", "type": "wg", "parent": "art",
        "state": "active", "started": "2010-01-01", "closed": None,
        "history_url": "https://datatracker.ietf.org/group/abc/history/",
        "chairs": [{
            "person": 1, "name": "Ada Chair", "status": "confirmed",
            "periods": [{"start": {"certainty": "exact", "date": "2012-03-04"}, "end": {"certainty": "ongoing"}}],
        }],
    }
    g.update(overrides)
    return g


class DataDirMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        (self.data / "groups").mkdir(parents=True)
        self.write_people(PEOPLE)

    def tearDown(self):
        self.tmp.cleanup()

    def write_people(self, people):
        (self.data / "people.yaml").write_text(yaml.safe_dump(people))

    def write_group(self, g, name=None):
        (self.data / "groups" / f"{name or g['acronym']}.yaml").write_text(yaml.safe_dump(g, sort_keys=False))

    def problems(self):
        return [msg for _, msg in validate.check(cd.load(self.data))]


class ValidateTests(DataDirMixin, unittest.TestCase):
    def test_valid_data_passes(self):
        self.write_group(group())
        self.assertEqual(self.problems(), [])

    def test_unquoted_and_partial_dates_are_accepted(self):
        g = group()
        g["chairs"][0]["periods"][0]["start"] = {"certainty": "approximate", "date": "2012-03"}
        text = yaml.safe_dump(g, sort_keys=False).replace("'2012-03'", "2012-03")
        (self.data / "groups" / "abc.yaml").write_text(text.replace("date: 2012-03\n", "date: 2012-03-04\n"))
        self.assertEqual(self.problems(), [])

    def test_file_name_must_match_acronym(self):
        self.write_group(group(), name="xyz")
        self.assertTrue(any("file is named xyz.yaml" in m for m in self.problems()))

    def test_unknown_person(self):
        g = group()
        g["chairs"][0]["person"] = 99
        self.write_group(g)
        self.assertTrue(any("person 99 is not in data/people.yaml" in m for m in self.problems()))

    def test_person_without_id_needs_name(self):
        g = group()
        g["chairs"][0]["person"] = None
        g["chairs"][0]["name"] = ""
        self.write_group(g)
        self.assertTrue(any("needs `person`" in m for m in self.problems()))

    def test_ongoing_needs_open_group(self):
        self.write_group(group(state="conclude", closed="2015-01-01"))
        self.assertTrue(any("end is `ongoing` but the group is concluded" in m for m in self.problems()))

    def test_period_must_not_end_before_it_starts(self):
        g = group()
        g["chairs"][0]["periods"][0]["end"] = {"certainty": "exact", "date": "2011-01-01"}
        self.write_group(g)
        self.assertTrue(any("ends before it starts" in m for m in self.problems()))

    def test_bad_dates_and_certainties(self):
        g = group()
        g["chairs"][0]["periods"][0]["start"] = {"certainty": "exact", "date": "2012-13-01"}
        g["chairs"][0]["periods"][0]["end"] = {"certainty": "sometime"}
        self.write_group(g)
        problems = self.problems()
        self.assertTrue(any("must be a date" in m for m in problems))
        self.assertTrue(any("`certainty` must be one of" in m for m in problems))

    def test_overlapping_firm_periods(self):
        g = group()
        g["chairs"][0]["periods"] = [
            {"start": {"certainty": "exact", "date": "2012-01-01"}, "end": {"certainty": "exact", "date": "2014-01-01"}},
            {"start": {"certainty": "exact", "date": "2013-01-01"}, "end": {"certainty": "ongoing"}},
        ]
        self.write_group(g)
        self.assertTrue(any("periods overlap" in m for m in self.problems()))

    def test_people_need_a_uuid(self):
        self.write_people([{"id": 1, "name": "Ada Chair"}])
        self.write_group(group())
        self.assertTrue(any("person 1 needs `uuid`" in m for m in self.problems()))

    def test_links_must_be_https(self):
        g = group()
        g["chairs"][0]["evidence"] = [{"kind": "list message", "url": "javascript:alert(1)"}]
        g["chairs"][0]["sources"] = ["javascript:alert(2)"]
        self.write_group(g)
        self.assertEqual(sum("links must start with https://" in m for m in self.problems()), 2)

    def test_ranges_and_starts_after_closing(self):
        g = group(state="conclude", closed="2009-05-01")
        g["chairs"][0]["periods"] = [{"start": {"certainty": "between", "not_before": "2010-07-25", "not_after": "2010-01-01"},
                                       "end": {"certainty": "group-closed"}}]
        self.write_group(g)
        problems = self.problems()
        self.assertTrue(any("`not_after` is before `not_before`" in m for m in problems))
        self.assertTrue(any("starts after the group closed" in m for m in problems))

    def test_rejections(self):
        g = group(rejected=[{"person": 1, "sources": ["issue #5: never chaired it"]}])
        self.write_group(g)
        self.assertTrue(any("listed under `rejected`" in m for m in self.problems()))
        g = group(rejected=[{"person": 2}])
        self.write_group(g)
        self.assertTrue(any("each `rejected` item needs" in m for m in self.problems()))

    def test_duplicate_person(self):
        g = group()
        g["chairs"].append(dict(g["chairs"][0]))
        self.write_group(g)
        self.assertTrue(any("appears twice" in m for m in self.problems()))


class MissingGroupTests(DataDirMixin, unittest.TestCase):
    def jabber(self, **overrides):
        g = group(acronym="jabber", name="Jabber Protocol BOF", type="bof", state="bof-conc", parent=None,
                  started=None, closed=None, history_url=None, datatracker=False,
                  sources=["https://www.ietf.org/proceedings/54/minutes/jabber.htm"])
        g["chairs"][0]["status"] = "contributed"
        g["chairs"][0]["sources"] = ["https://www.ietf.org/proceedings/54/minutes/jabber.htm"]
        g["chairs"][0]["periods"] = [{"start": {"certainty": "approximate", "date": "2002-07-15"},
                                       "end": {"certainty": "approximate", "date": "2002-07-15"}}]
        g.update(overrides)
        return g

    def test_a_group_unknown_to_the_datatracker(self):
        self.write_group(self.jabber())
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        page = (out / "groups" / "jabber.html").read_text()
        self.assertIn("Not in the datatracker", page)
        self.assertNotIn("datatracker.ietf.org/group/jabber", page)
        self.assertIn("missing-group.yml", (out / "groups.html").read_text())

    def test_it_needs_sources(self):
        self.write_group(self.jabber(sources=[]))
        self.assertTrue(any("needs a `sources` list" in m for m in self.problems()))


class MissingPersonTests(DataDirMixin, unittest.TestCase):
    jane = {"key": "jane-doe", "name": "Jane Doe", "datatracker": False, "sources": ["IETF 54 minutes"]}

    def chair_entry(self):
        return {"person": "jane-doe", "name": "Jane Doe", "status": "contributed", "sources": ["issue #7"],
                "periods": [{"start": {"certainty": "approximate", "date": "2002"}, "end": {"certainty": "approximate", "date": "2003"}}]}

    def test_a_person_unknown_to_the_datatracker_chairs_two_groups(self):
        self.write_people(PEOPLE + [self.jane])
        g = group()
        g["chairs"].append(self.chair_entry())
        self.write_group(g)
        other = group(acronym="xyz", name="Another Group")
        other["chairs"] = [self.chair_entry()]
        self.write_group(other)
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        page = (out / "people" / "c-jane-doe.html").read_text()
        self.assertIn("Not in the datatracker", page)
        self.assertIn("groups/abc.html", page)
        self.assertIn("groups/xyz.html", page)  # one page for both roles

    def test_people_need_sources_and_must_exist(self):
        self.write_people(PEOPLE + [{**self.jane, "sources": []}])
        g = group()
        g["chairs"].append({**self.chair_entry(), "person": "john-roe"})
        self.write_group(g)
        problems = self.problems()
        self.assertTrue(any("'jane-doe' needs a `sources` list" in m for m in problems))
        self.assertTrue(any("'john-roe' is not in data/people.yaml" in m for m in problems))

    def test_reseed_keeps_them(self):
        self.write_people(PEOPLE + [self.jane])
        self.write_group(group())
        seed = self.root / "seed"
        (seed / "groups").mkdir(parents=True)
        (seed / "reference").mkdir()
        (seed / "groups" / "abc.yaml").write_text(yaml.safe_dump(group(), sort_keys=False))
        (seed / "reference" / "people.yaml").write_text(yaml.safe_dump(PEOPLE))
        self.assertEqual(reseed.reseed(seed, self.data), [])
        self.assertIn("jane-doe", [p.get("key") for p in yaml.safe_load((self.data / "people.yaml").read_text())])


class KnownPersonNewChairTests(DataDirMixin, unittest.TestCase):
    uuid = "5f065c18-439d-4462-81b0-7647979d946c"

    def chair_entry(self):
        return {"person": self.uuid, "name": "Lars Example", "status": "contributed", "sources": ["issue #9"],
                "periods": [{"start": {"certainty": "approximate", "date": "1999"}, "end": {"certainty": "approximate", "date": "2001"}}]}

    def test_added_by_uuid_then_seeded_by_id(self):
        self.write_people(PEOPLE + [{"uuid": self.uuid, "name": "Lars Example"}])
        g = group()
        g["chairs"].append(self.chair_entry())
        self.write_group(g)
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        self.assertTrue((out / "people" / f"{self.uuid}.html").exists())  # the same page the seed would give them

        seed = self.root / "seed"
        (seed / "groups").mkdir(parents=True)
        (seed / "reference").mkdir()
        other = group(acronym="xyz", name="Another Group")
        other["chairs"] = [{"person": 77, "name": "Lars Example", "status": "confirmed",
                            "periods": [{"start": {"certainty": "exact", "date": "2012-01-01"}, "end": {"certainty": "ongoing"}}]}]
        for x in (group(), other):
            (seed / "groups" / f"{x['acronym']}.yaml").write_text(yaml.safe_dump(x, sort_keys=False))
        (seed / "reference" / "people.yaml").write_text(yaml.safe_dump(PEOPLE + [{"id": 77, "name": "Lars Example", "uuid": self.uuid}]))
        self.assertEqual(reseed.reseed(seed, self.data), [])
        abc = yaml.safe_load((self.data / "groups" / "abc.yaml").read_text())
        self.assertIn(77, [c["person"] for c in abc["chairs"]])  # the contributed entry now names them by id
        people = yaml.safe_load((self.data / "people.yaml").read_text())
        self.assertEqual([p.get("id") for p in people if p.get("uuid") == self.uuid], [77])  # one entry, not two
        self.assertEqual(self.problems(), [])


class ReseedTests(DataDirMixin, unittest.TestCase):
    def seed(self, groups, people=PEOPLE):
        seed = self.root / "seed"
        (seed / "groups").mkdir(parents=True, exist_ok=True)
        (seed / "reference").mkdir(exist_ok=True)
        for p in (seed / "groups").glob("*.yaml"):
            p.unlink()
        for g in groups:
            (seed / "groups" / f"{g['acronym']}.yaml").write_text(yaml.safe_dump(g, sort_keys=False))
        (seed / "reference" / "people.yaml").write_text(yaml.safe_dump(people))
        return seed

    def entry(self, person, name, status="contributed"):
        return {"person": person, "name": name, "status": status, "sources": ["issue #1"],
                "periods": [{"start": {"certainty": "approximate", "date": "2002"}, "end": {"certainty": "approximate", "date": "2003"}}]}

    def test_a_reports_b_adds_then_the_datatracker_learns_of_the_group(self):
        jabber = group(acronym="jabber", name="Jabber Protocol BOF", type="bof", state="unknown", datatracker=False,
                       sources=["IETF 54 proceedings"], chairs=[self.entry(1, "Ada Chair")])
        self.write_group(jabber)                       # person A reports the group and their role
        jabber["chairs"].append(self.entry(None, "Bea Helper"))
        self.write_group(jabber)                       # person B adds another chair
        self.assertEqual(reseed.reseed(self.seed([group()]), self.data), [])
        kept = yaml.safe_load((self.data / "groups" / "jabber.yaml").read_text())
        self.assertEqual([c["name"] for c in kept["chairs"]], ["Ada Chair", "Bea Helper"])  # untouched by the reseed

        later = group(acronym="jabber", name="Jabber Protocol", type="wg", state="conclude",
                      chairs=[{**self.entry(2, "Cy Recorded", status="confirmed"), "sources": None}])
        self.assertEqual(reseed.reseed(self.seed([group(), later]), self.data), [])
        merged = yaml.safe_load((self.data / "groups" / "jabber.yaml").read_text())
        self.assertNotIn("datatracker", merged)
        self.assertEqual(sorted(c["name"] for c in merged["chairs"]), ["Ada Chair", "Bea Helper", "Cy Recorded"])
        self.assertIn("IETF 54 proceedings", merged["sources"])

    def test_contributed_entries_in_seeded_groups_survive(self):
        g = group()
        g["chairs"][0] = self.entry(1, "Ada Chair")
        self.write_group(g)
        self.assertEqual(reseed.reseed(self.seed([group()]), self.data), [])
        kept = yaml.safe_load((self.data / "groups" / "abc.yaml").read_text())
        self.assertEqual(kept["chairs"][0]["status"], "contributed")

    def test_confirmations_rejections_and_overrides_survive(self):
        g = group(overrides={"bof": True}, rejected=[{"person": 9, "sources": ["issue #4"]}])
        g["chairs"][0]["confirmations"] = ["issue #3"]
        self.write_group(g)
        newer = group(bof=False)
        newer["chairs"][0]["periods"][0]["end"] = {"certainty": "exact", "date": "2020-01-01"}
        newer["chairs"].append({"person": 9, "name": "Not Achair", "status": "unconfirmed",
                                "periods": [{"start": {"certainty": "approximate", "date": "2001"}, "end": {"certainty": "approximate", "date": "2002"}}]})
        self.assertEqual(reseed.reseed(self.seed([newer]), self.data), [])
        kept = yaml.safe_load((self.data / "groups" / "abc.yaml").read_text())
        self.assertTrue(kept["bof"])  # the override wins
        self.assertEqual([c["person"] for c in kept["chairs"]], [1])  # the rejected candidate stays out
        self.assertEqual(kept["chairs"][0]["confirmations"], ["issue #3"])
        self.assertEqual(kept["chairs"][0]["periods"][0]["end"]["date"], "2020-01-01")  # still updates

    def test_a_group_with_contributions_is_not_deleted(self):
        g = group(acronym="old")
        g["chairs"][0] = self.entry(1, "Ada Chair")
        self.write_group(g)
        notes = []
        self.assertEqual(reseed.reseed(self.seed([group()]), self.data, notes), [])
        self.assertTrue((self.data / "groups" / "old.yaml").exists())
        self.assertTrue(any("kept for its contributions" in n for n in notes))

    def test_a_merged_record_moves_to_the_survivor(self):
        # opsec: "Pat Cain" (137805) and "Patrick Cain" (20713), one person in two records; a contributor
        # rejected 137805 as a chair, then the datatracker merges 137805 into 20713.
        old_uuid, new_uuid = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
        people = PEOPLE + [{"id": 20713, "name": "Patrick Cain", "uuid": new_uuid},
                           {"id": 137805, "name": "Pat Cain", "uuid": old_uuid}]
        self.write_people(people)
        g = group(rejected=[{"person": 137805, "sources": ["issue #5"]}])
        g["chairs"] = [self.entry(137805, "Pat Cain", status="unconfirmed")]
        self.write_group(g)
        newer = group()
        newer["chairs"] = [{"person": 20713, "name": "Patrick Cain", "status": "unconfirmed",
                            "periods": [{"start": {"certainty": "approximate", "date": "2004"}, "end": {"certainty": "approximate", "date": "2007"}}]}]
        merged = PEOPLE + [{"id": 20713, "name": "Patrick Cain", "uuid": new_uuid, "merged_uuids": [old_uuid]}]
        notes = []
        self.assertEqual(reseed.reseed(self.seed([newer], merged), self.data, notes), [])
        kept = yaml.safe_load((self.data / "groups" / "abc.yaml").read_text())
        self.assertEqual(kept["rejected"][0]["person"], 20713)  # the rejection now names the survivor
        self.assertEqual(kept["chairs"], [])  # and so it applies to the survivor's entry
        written = yaml.safe_load((self.data / "people.yaml").read_text())
        self.assertNotIn(137805, [p.get("id") for p in written])
        self.assertFalse(any("merged_uuids" in p for p in written))
        self.assertTrue(any("merged into 20713" in n for n in notes))

    def test_a_confirmation_on_a_merged_record_moves_to_the_survivor(self):
        old_uuid, new_uuid = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
        self.write_people(PEOPLE + [{"id": 20713, "name": "Patrick Cain", "uuid": new_uuid},
                                    {"id": 137805, "name": "Pat Cain", "uuid": old_uuid}])
        g = group()
        g["chairs"] = [{**self.entry(137805, "Pat Cain", status="unconfirmed"), "confirmations": ["issue #6"]},
                       self.entry(20713, "Patrick Cain")]
        self.write_group(g)
        newer = group()
        newer["chairs"] = [{"person": 20713, "name": "Patrick Cain", "status": "unconfirmed",
                            "periods": [{"start": {"certainty": "approximate", "date": "2004"}, "end": {"certainty": "approximate", "date": "2007"}}]}]
        merged = PEOPLE + [{"id": 20713, "name": "Patrick Cain", "uuid": new_uuid, "merged_uuids": [old_uuid]}]
        self.assertEqual(reseed.reseed(self.seed([newer], merged), self.data), [])
        kept = yaml.safe_load((self.data / "groups" / "abc.yaml").read_text())
        # One entry for the person: the contributed one, which carries the confirmation made on the old record.
        self.assertEqual([(c["person"], c["status"]) for c in kept["chairs"]], [(20713, "contributed")])
        self.assertEqual(self.problems(), [])

    def test_an_acronym_clash_writes_nothing(self):
        self.write_group(group(acronym="sip", name="Simple Internet Protocol", datatracker=False, sources=["x"]))
        clash = group(acronym="sip", name="Session Initiation Protocol")
        self.assertEqual(len(reseed.reseed(self.seed([clash]), self.data)), 1)
        self.assertEqual(yaml.safe_load((self.data / "groups" / "sip.yaml").read_text())["name"], "Simple Internet Protocol")


class CorrectionTests(DataDirMixin, unittest.TestCase):
    """Corrected dates and rejected terms: kept per period, so the rest of an entry keeps updating."""
    WAS = {"certainty": "on-or-before", "date": "2012-03-04"}
    LATER_TERM = {"start": {"certainty": "exact", "date": "2010-01-01"}, "end": {"certainty": "exact", "date": "2015-01-01"}}

    def seed(self, chairs):
        seed = self.root / "seed"
        (seed / "groups").mkdir(parents=True, exist_ok=True)
        (seed / "reference").mkdir(exist_ok=True)
        (seed / "groups" / "abc.yaml").write_text(yaml.safe_dump(group(chairs=chairs), sort_keys=False))
        (seed / "reference" / "people.yaml").write_text(yaml.safe_dump(PEOPLE))
        return seed

    def ada(self, *periods, status="confirmed"):
        return {"person": 1, "name": "Ada Chair", "status": status, "periods": list(periods)}

    def corrected_start(self):
        return {"certainty": "announced", "date": "2004-03-01", "contributed": {"sources": ["issue #5"], "was": self.WAS}}

    def reseeded(self, seed_chairs):
        notes = []
        self.assertEqual(reseed.reseed(self.seed(seed_chairs), self.data, notes), [])
        return yaml.safe_load((self.data / "groups" / "abc.yaml").read_text())["chairs"], notes

    def test_a_sitting_chair_with_a_corrected_start_still_gets_their_recorded_end(self):
        self.write_group(group(chairs=[self.ada({"start": self.corrected_start(), "end": {"certainty": "ongoing"}})]))
        ended = {"certainty": "exact", "date": "2027-03-20"}
        later = {"start": {"certainty": "exact", "date": "2030-01-05"}, "end": {"certainty": "ongoing"}}
        chairs, notes = self.reseeded([self.ada({"start": self.WAS, "end": ended, "notes": ["Start: the record", "End: the record"]}, later)])
        self.assertEqual(notes, [])
        self.assertEqual(chairs[0]["status"], "confirmed")
        self.assertEqual(chairs[0]["periods"], [
            {"start": self.corrected_start(), "end": ended, "notes": ["End: the record"]}, later])
        self.assertEqual(self.problems(), [])

    def test_a_rejected_term_stays_out(self):
        early = {"start": {"certainty": "approximate", "date": "2005"}, "end": {"certainty": "approximate", "date": "2008"}}
        kept = {"start": {"certainty": "exact", "date": "2012-03-04"}, "end": {"certainty": "ongoing"}}
        self.write_group(group(chairs=[self.ada({**early, "rejected": ["issue #6"]}, kept)]))
        chairs, _ = self.reseeded([self.ada(early, kept)])
        self.assertEqual(chairs[0]["periods"], [{**early, "rejected": ["issue #6"]}, kept])
        html = self.render_group()
        self.assertNotIn("<td>2005", html)
        self.assertIn("Not a term, though the records suggested", html)

    def test_a_correction_whose_date_the_seed_changed_is_kept_for_a_maintainer(self):
        self.write_group(group(chairs=[self.ada({"start": self.corrected_start(), "end": {"certainty": "ongoing"}})]))
        chairs, notes = self.reseeded([self.ada({"start": {"certainty": "exact", "date": "2011-01-01"}, "end": {"certainty": "ongoing"}})])
        self.assertEqual(chairs[0]["periods"][0]["start"], self.corrected_start())
        self.assertTrue(any("kept the correction, check it" in n for n in notes))

    def test_corrections_on_someone_the_seed_dropped_are_kept_as_contributed(self):
        self.write_group(group(chairs=[self.ada({"start": self.corrected_start(), "end": {"certainty": "ongoing"}})]))
        chairs, notes = self.reseeded([])
        self.assertEqual(chairs[0]["status"], "contributed")
        self.assertEqual(chairs[0]["sources"], ["issue #5"])
        self.assertTrue(any("kept as contributed" in n for n in notes))

    def test_a_wholly_contributed_entry_the_seed_now_has_is_flagged(self):
        added = {"start": {"certainty": "approximate", "date": "2002"}, "end": {"certainty": "approximate", "date": "2003"}}
        self.write_group(group(chairs=[{**self.ada(added, status="contributed"), "sources": ["issue #1"]}]))
        chairs, notes = self.reseeded([self.ada({"start": self.WAS, "end": {"certainty": "ongoing"}})])
        self.assertEqual(chairs[0]["status"], "contributed")
        self.assertTrue(any("wholly contributed" in n for n in notes))

    def test_marks_must_carry_sources(self):
        p = {"start": {"certainty": "exact", "date": "2012-03-04", "contributed": {"was": self.WAS}},
             "end": {"certainty": "ongoing"}}
        self.write_group(group(chairs=[self.ada(p, {**p, "start": {"certainty": "exact", "date": "2001-01-01"},
                                                     "end": {"certainty": "exact", "date": "2002-01-01"}, "rejected": "no"})]))
        problems = self.problems()
        self.assertTrue(any("`contributed` must be a mapping with a `sources` list" in m for m in problems))
        self.assertTrue(any("`rejected` must be a list of sources" in m for m in problems))

    def test_the_corrected_date_is_shown_as_corrected(self):
        self.write_group(group(chairs=[self.ada({"start": self.corrected_start(), "end": {"certainty": "ongoing"}})]))
        html = self.render_group()
        self.assertIn('class="fix"', html)
        self.assertIn("Start corrected by a contributor (the records showed", html)
        self.assertIn("corrected by a contributor</span>", html)

    def test_a_recorded_end_replaces_nothing_a_contributor_set_but_the_term_stays_one(self):
        # The end a contributor gave (was: ongoing); the seed later records one too.
        end = {"certainty": "announced", "date": "2020-05-01", "contributed": {"sources": ["issue #8"], "was": {"certainty": "ongoing"}}}
        start = {"certainty": "exact", "date": "2010-01-01"}
        self.write_group(group(chairs=[self.ada({"start": start, "end": end})]))
        chairs, notes = self.reseeded([self.ada({"start": start, "end": {"certainty": "exact", "date": "2026-12-01"}})])
        self.assertEqual(chairs[0]["periods"], [{"start": start, "end": end}])
        self.assertTrue(any("the records now give" in n for n in notes))

    def test_a_corrected_start_follows_the_seeds_term_when_both_its_dates_move(self):
        self.write_group(group(chairs=[self.ada({"start": self.corrected_start(), "end": {"certainty": "ongoing"}})]))
        ended = {"certainty": "exact", "date": "2026-12-01"}
        chairs, _ = self.reseeded([self.ada({"start": {"certainty": "exact", "date": "2011-11-01"}, "end": ended})])
        self.assertEqual(chairs[0]["periods"], [{"start": self.corrected_start(), "end": ended}])

    def test_a_rejected_term_stays_out_when_the_seed_moves_it(self):
        def term(end):
            return {"start": {"certainty": "evidence-only", "not_after": "2001-03-01"},
                    "end": {"certainty": "evidence-only", "not_before": end}}
        self.write_group(group(chairs=[self.ada({**term("2001-08-01"), "rejected": ["issue #6"]},
                                                {"start": self.WAS, "end": {"certainty": "ongoing"}})]))
        chairs, _ = self.reseeded([self.ada(term("2001-12-01"), {"start": self.WAS, "end": {"certainty": "ongoing"}})])
        self.assertEqual(chairs[0]["periods"][0], {**term("2001-12-01"), "rejected": ["issue #6"]})
        self.assertEqual(len(chairs[0]["periods"]), 2)

    def test_a_rejected_term_with_a_corrected_date_pairs_by_what_the_records_said(self):
        self.write_group(group(chairs=[self.ada({"start": self.corrected_start(), "end": {"certainty": "exact", "date": "2015-01-01"},
                                                 "rejected": ["issue #9"]})]))
        chairs, _ = self.reseeded([self.ada({"start": self.WAS, "end": {"certainty": "exact", "date": "2015-01-01"}})])
        self.assertTrue(all(cd.is_rejected(p) for p in chairs[0]["periods"]))

    def test_a_correction_the_records_now_contradict_is_listed(self):
        end = {"certainty": "announced", "date": "2020-05-01", "contributed": {"sources": ["issue #8"], "was": {"certainty": "ongoing"}}}
        start = {"certainty": "announced", "date": "2009-06-01",
                 "contributed": {"sources": ["issue #8"], "was": {"certainty": "exact", "date": "2010-01-01"}}}
        self.write_group(group(chairs=[self.ada({"start": start, "end": end})]))
        chairs, notes = self.reseeded([self.ada({"start": {"certainty": "exact", "date": "2010-01-01"},
                                                 "end": {"certainty": "exact", "date": "2026-12-01"}})])
        self.assertEqual(chairs[0]["periods"], [{"start": start, "end": end}])
        self.assertTrue(any("for the end a contributor corrected" in n for n in notes))

    def render_group(self):
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        return (out / "groups" / "abc.html").read_text()


def exact(day):
    return {"certainty": "exact", "date": day}


def marked(bound, was=None, source="issue #20"):
    return {**bound, "contributed": {"sources": [source], **({"was": was} if was is not None else {})}}


class PairingTests(unittest.TestCase):
    """Which seed term a correction or rejection stands for, and which edits the checks accept."""
    LATER = {"start": exact("2010-01-01"), "end": exact("2015-01-01")}

    def merged(self, seed, mine):
        notes = []
        return reseed.merge_periods(seed, mine, notes, "abc: Ada Chair"), notes

    def test_rejecting_an_added_term_is_refused_and_deleting_it_needs_a_reason(self):
        added = {"start": marked(exact("2001-01-01")), "end": marked(exact("2003-05-01"))}
        real = {"start": exact("2003-05-01"), "end": exact("2010-01-01")}
        refused = validate.period_changes([added, real], [{**added, "rejected": ["issue #21"]}, real], True)
        self.assertTrue(any("delete it instead" in m for m in refused))
        self.assertTrue(any("add the reason" in m for m in validate.period_changes([added, real], [real])))
        self.assertEqual(validate.period_changes([added, real], [real], True), [])

    def test_an_added_term_rejected_under_the_earlier_rules_can_be_deleted(self):
        legacy = {"start": marked(exact("2001-01-01")), "end": marked(exact("2003-05-01")), "rejected": ["issue #21"]}
        real = {"start": exact("2003-05-01"), "end": exact("2010-01-01")}
        self.assertEqual(validate.period_changes([legacy, real], [real], True), [])

    def test_a_rejected_added_term_does_not_hide_the_term_it_touches(self):
        added = {"start": marked(exact("2001-01-01")), "end": marked(exact("2003-05-01")), "rejected": ["issue #21"]}
        real = {"start": exact("2003-05-01"), "end": exact("2010-01-01")}
        out, notes = self.merged([real], [added, real])
        self.assertIn(real, out)
        self.assertTrue(any("no longer suggests the rejected term" in n for n in notes))

    def test_a_rejected_term_the_seed_drops_does_not_hide_a_later_one(self):
        for end in ({"certainty": "evidence-only", "not_before": "1997-04-01"},
                    {"certainty": "between", "not_before": "1997-04-01"}, {"certainty": "group-closed"},
                    exact("1997-04-01")):
            with self.subTest(end=end):
                gone = {"start": exact("1995-03-01"), "end": end, "rejected": ["issue #22"]}
                out, notes = self.merged([dict(self.LATER)], [gone, self.LATER])
                self.assertIn(self.LATER, out)
                self.assertTrue(any("no longer suggests the rejected term" in n for n in notes))

    def test_a_correction_on_an_unbounded_term_the_seed_drops_stays_on_it(self):
        gone = {"start": marked(exact("1994-01-01"), was=exact("1995-03-01")),
                "end": {"certainty": "evidence-only", "not_before": "1997-04-01"}}
        out, notes = self.merged([dict(self.LATER)], [gone, self.LATER])
        self.assertEqual(out, [gone, self.LATER])
        self.assertTrue(any("no term in the new seed matches" in n for n in notes))

    def test_a_still_chair_correction_against_a_recorded_reappointment_is_noted(self):
        start = {"certainty": "on-or-before", "date": "2011-12-09"}
        mine = [{"start": start, "end": marked({"certainty": "ongoing"}, was=exact("2026-10-01"))}]
        seed = [{"start": start, "end": exact("2026-10-01")}, {"start": exact("2026-12-01"), "end": {"certainty": "ongoing"}}]
        out, notes = self.merged(seed, mine)
        self.assertEqual(out, [mine[0], seed[1]])
        self.assertTrue(any("the corrected terms now overlap" in n for n in notes))

    def test_a_rejection_does_not_take_a_real_term_on_an_undated_closing(self):
        real = {"start": {"certainty": "approximate", "date": "1990-06-01"}, "end": {"certainty": "group-closed"}}
        rejected = {"start": {"certainty": "evidence-only", "not_after": "2001-10-09"}, "end": {"certainty": "group-closed"},
                    "rejected": ["issue #25"]}
        seed = [{"start": {"certainty": "approximate", "date": "1990-02-17"}, "end": {"certainty": "group-closed"}}]
        out, notes = self.merged(seed, [real, rejected])
        self.assertIn(seed[0], out)
        self.assertTrue(any("no longer suggests the rejected term" in n for n in notes))

    def test_a_correction_does_not_land_on_a_term_the_seed_merged(self):
        early = {"start": {"certainty": "evidence-only", "not_after": "1998-03-23"}, "end": {"certainty": "announced", "date": "2002-01-25"}}
        later = {"start": exact("2004-01-03"), "end": marked(exact("2009-07-16"), was={"certainty": "ongoing"})}
        merged = {"start": exact("1998-04-22"), "end": exact("2026-12-10")}
        out, notes = self.merged([merged], [early, later])
        self.assertEqual(out, [merged, later])
        self.assertTrue(any("no term in the new seed matches" in n for n in notes))

    def test_unmarked_terms_keep_the_seed_terms_they_share_dates_with(self):
        first = {"start": exact("1998-04-19"), "end": exact("2001-03-03")}
        corrected = {"start": marked({"certainty": "announced", "date": "1993-11-08"}, was=exact("2003-08-09")), "end": exact("2005-03-03")}
        seed = [{"start": exact("1998-04-19"), "end": {"certainty": "approximate", "date": "2005-07"}}]
        out, notes = self.merged(seed, [first, corrected])
        self.assertEqual(out, [corrected, seed[0]])
        self.assertTrue(any("no term in the new seed matches" in n for n in notes))

    def test_a_lone_undated_closing_still_pairs_when_the_seed_reestimates_the_start(self):
        # dnssdext, person 2348, seeds v57 and v65.
        closing = {"certainty": "group-closed"}
        mine = {"start": {"certainty": "on-or-before", "date": "2013-07-28"}, "end": dict(closing)}
        seed = {"start": {"certainty": "between", "not_before": "2013-03-13", "not_after": "2013-07-28"}, "end": dict(closing)}
        out, notes = self.merged([dict(seed)], [{**mine, "rejected": ["issue #9"]}])
        self.assertEqual(out, [{**seed, "rejected": ["issue #9"]}])
        self.assertTrue(len(notes) == 1 and "moves the start of the rejected term" in notes[0])
        corrected = {"start": mine["start"], "end": marked(exact("2014-01-01"), was=dict(closing))}
        out, notes = self.merged([dict(seed)], [corrected])
        self.assertEqual(out, [{"start": seed["start"], "end": corrected["end"]}])

    def test_a_correction_sharing_one_date_with_a_merged_seed_term_does_not_take_it(self):
        # geopriv, person 108049: v22's two terms are one term in v65.
        first = {"start": exact("2008-11-21"), "end": exact("2011-12-09")}
        second = {"start": marked(exact("2012-01-15"), was={"certainty": "between", "not_before": "2011-12-09",
                                                           "not_after": "2012-03-25"}),
                  "end": exact("2013-04-09")}
        merged = {"start": {"certainty": "announced", "date": "2008-11-16"}, "end": exact("2013-04-09")}
        out, notes = self.merged([dict(merged)], [first, second])
        self.assertIn(merged, out)
        self.assertIn(second, out)
        self.assertTrue(any("no term in the new seed matches" in n for n in notes))

    def test_on_a_tie_the_unmarked_term_pairs_first(self):
        unmarked = {"start": exact("1998-04-22"), "end": exact("2002-01-25")}
        corrected = {"start": exact("1998-04-22"), "end": marked(exact("2001-06-01"), was=exact("2002-01-25"))}
        target = {"start": exact("1998-04-22"), "end": exact("2003-01-01")}
        self.assertEqual(cd.pair_periods([corrected], [target], others=[unmarked]), {})

    def between(self, a, b):
        return {"certainty": "between", "not_before": a, "not_after": b}

    def test_a_merged_seed_term_ending_at_an_undated_closing_is_not_taken(self):
        first = {"start": {"certainty": "announced", "date": "2008-11-21"}, "end": self.between("2011-12-09", "2011-12-09")}
        second = {"start": marked(exact("2012-01-15"), was=self.between("2011-12-09", "2012-03-25")), "end": {"certainty": "group-closed"}}
        merged = {"start": {"certainty": "announced", "date": "2008-11-16"}, "end": {"certainty": "group-closed"}}
        for claim in (second, {**second, "start": second["start"]["contributed"]["was"], "rejected": ["issue #26"]}):
            with self.subTest(rejected=cd.is_rejected(claim)):
                out, notes = self.merged([dict(merged)], [first, claim])
                self.assertIn(merged, out)
                self.assertTrue(notes)

    def test_a_merged_seed_term_starting_by_a_date_is_not_taken(self):
        first = {"start": {"certainty": "on-or-before", "date": "2010-11-07"}, "end": self.between("2011-12-09", "2011-12-09")}
        second = {"start": marked(exact("2012-01-15"), was=self.between("2011-12-09", "2012-03-13")), "end": exact("2015-07-23")}
        merged = {"start": {"certainty": "on-or-before", "date": "2011-12-09"}, "end": exact("2015-07-23")}
        out, notes = self.merged([dict(merged)], [first, second])
        self.assertIn(merged, out)
        self.assertIn(second, out)

    def test_a_term_that_also_starts_by_the_import_date_still_pairs(self):
        earlier = {"start": exact("2001-01-01"), "end": exact("2005-01-01")}
        later = {"start": marked(exact("2008-01-01"), was={"certainty": "on-or-before", "date": "2011-12-09"}),
                 "end": {"certainty": "ongoing"}}
        seed = [dict(earlier), {"start": {"certainty": "on-or-before", "date": "2011-12-09"}, "end": exact("2026-11-15")}]
        out, notes = self.merged(seed, [earlier, later])
        self.assertEqual(out, [earlier, {"start": later["start"], "end": exact("2026-11-15")}])

    def test_a_term_by_a_date_inside_the_claims_time_does_not_reach_an_earlier_term(self):
        early = {"start": {"certainty": "announced", "date": "1998-03"}, "end": {"certainty": "evidence-only", "not_before": "1998-06"}}
        later = {"start": {"certainty": "announced", "date": "2009-07-16"}, "end": marked(exact("2027-01-01"), was=exact("2026-11-15"))}
        seed = [dict(early), {"start": {"certainty": "on-or-before", "date": "2012-02-02"}, "end": exact("2026-11-15")}]
        self.assertEqual(cd.pair_periods([later], seed, others=[early]), {0: 1})

    def test_a_vague_boundary_between_two_terms_is_not_a_merge(self):
        # idr, person 10535: the seed's single term ends a few weeks into the window the next term starts in.
        first = {"start": marked(exact("1990-01-01"), was={"certainty": "evidence-only", "not_after": "1994-12-05"}),
                 "end": self.between("2009-03-24", "2009-06-01")}
        second = {"start": self.between("2009-06-01", "2009-07-26"), "end": {"certainty": "evidence-only", "not_before": "2009-07-26"}}
        seed = [{"start": {"certainty": "evidence-only", "not_after": "1994-12-05"}, "end": {"certainty": "announced", "date": "2009-06-30"}}]
        self.assertEqual(cd.pair_periods([first], seed, others=[second]), {0: 0})

    def test_pairing_does_not_depend_on_the_order_of_the_terms(self):
        p1 = {"start": exact("2000-01-01"), "end": self.between("2005-01-01", "2005-02-01"), "rejected": ["issue #2"]}
        p2 = {"start": marked(exact("2005-08-01"), was=self.between("2005-06-01", "2005-09-01")), "end": exact("2010-01-01")}
        t1 = {"start": exact("2000-01-01"), "end": self.between("2005-01-01", "2005-07-01")}
        t2 = {"start": self.between("2005-07-01", "2005-09-01"), "end": exact("2010-01-01")}
        self.assertEqual(cd.pair_periods([p1, p2], [t1, t2]), {0: 0, 1: 1})
        self.assertEqual(cd.pair_periods([p2, p1], [t1, t2]), {0: 1, 1: 0})

    def test_an_out_of_range_chartering_date_does_not_crash_the_bof_check(self):
        term = {"start": exact("2001-01-01"), "end": exact("2002-01-01")}
        for day in ("0001-01-10", "9999-12-25"):
            self.assertIsNone(cd.bof_phase({"bof": True, "state": "active", "chartered": day}, term))

    def test_splitting_an_added_term_is_not_deleting_it(self):
        whole = {"start": marked(exact("2000-01-01")), "end": marked(exact("2010-01-01"))}
        parts = [{"start": marked(exact("2000-01-01")), "end": marked(exact("2005-01-01"))},
                 {"start": marked(exact("2006-01-01")), "end": marked(exact("2010-01-01"))}]
        self.assertEqual(validate.period_changes([whole], parts), [])

    def test_a_rejected_term_the_seed_splits_is_noted(self):
        rejected = {"start": exact("2008-11-16"), "end": exact("2013-04-09"), "rejected": ["issue #3"]}
        seed = [{"start": exact("2008-11-16"), "end": self.between("2011-12-09", "2011-12-09")},
                {"start": self.between("2011-12-09", "2012-03-25"), "end": exact("2013-04-09")}]
        out, notes = self.merged(seed, [rejected])
        self.assertTrue(any("falls within the rejected term" in n for n in notes))

    def test_a_seed_term_the_entry_already_has_is_not_noted_inside_a_rejected_one(self):
        first = {"start": {"certainty": "on-or-before", "date": "1999-01-01"}, "end": {"certainty": "announced", "date": "2000-06-15"}}
        second = {"start": {"certainty": "evidence-only", "not_after": "2005-03-03"}, "end": {"certainty": "ongoing"}}
        out, notes = self.merged([first, second], [dict(first), {**second, "rejected": ["issue #2"]}])
        self.assertEqual(notes, [])

    def test_terms_that_only_share_a_day_do_not_overlap(self):
        corrected = {"start": marked(exact("2004-01-01"), was=exact("2005-01-01")), "end": exact("2010-01-01")}
        self.assertEqual(cd.pair_periods([corrected], [{"start": exact("2010-01-01"), "end": exact("2012-01-01")}]), {})
        self.assertEqual(cd.pair_periods([corrected], [{"start": exact("2006-01-01"), "end": exact("2011-01-01")}]), {0: 0})

    def test_taking_a_mark_off_must_put_back_what_the_records_said(self):
        was = {"certainty": "on-or-before", "date": "2011-12-09"}
        old = [{"start": marked(exact("2004-03-01"), was=was), "end": {"certainty": "ongoing"}}]
        wrong = validate.period_changes(old, [{"start": exact("1999-09-09"), "end": {"certainty": "ongoing"}}], True)
        self.assertTrue(any("isn't what the records said" in m for m in wrong))
        self.assertEqual(validate.period_changes(old, [{"start": dict(was), "end": {"certainty": "ongoing"}}], True), [])
        added = [{"start": marked(exact("2004-03-01")), "end": {"certainty": "ongoing"}}]
        unmarked = validate.period_changes(added, [{"start": exact("2004-03-01"), "end": {"certainty": "ongoing"}}], True)
        self.assertTrue(any("was added by a contributor; keep it marked" in m for m in unmarked))

    def test_a_rejected_term_may_be_written_with_unquoted_dates(self):
        old = {"start": exact("2003-05-01"), "end": exact("2005-01-01")}
        new = {"start": {"certainty": "exact", "date": datetime.date(2003, 5, 1)}, "end": exact("2005-01-01"),
               "rejected": ["issue #23"]}
        self.assertEqual(validate.period_changes([old], [new]), [])

    def test_two_terms_with_the_same_firm_start_are_reported_not_a_crash(self):
        g = group(chairs=[{"person": 1, "name": "Ada Chair", "status": "confirmed", "periods": [
            {"start": exact("2010-01-01"), "end": {"certainty": "between", "not_before": "2011-01-01"}},
            {"start": exact("2010-01-01"), "end": exact("2012-01-01")}]}], _path="abc.yaml")
        validate.check(cd.Data({"abc": g}, {1: PEOPLE[0]}, []))


class OnlyRejectedTests(DataDirMixin, unittest.TestCase):
    def seed_with(self, g):
        seed = self.root / "seed"
        (seed / "groups").mkdir(parents=True, exist_ok=True)
        (seed / "reference").mkdir(exist_ok=True)
        (seed / "groups" / "abc.yaml").write_text(yaml.safe_dump(g, sort_keys=False))
        (seed / "reference" / "people.yaml").write_text(yaml.safe_dump(PEOPLE))
        return seed

    def test_still_chair_in_a_group_the_seed_has_closed_ends_at_the_closing(self):
        end = marked({"certainty": "ongoing"}, was=exact("2020-01-01"))
        self.write_group(group(chairs=[{"person": 1, "name": "Ada Chair", "status": "confirmed",
                                        "periods": [{"start": exact("2012-03-04"), "end": end}]}]))
        closed = group(state="conclude", closed="2026-12-01", chairs=[{"person": 1, "name": "Ada Chair", "status": "confirmed",
                       "periods": [{"start": exact("2012-03-04"), "end": exact("2020-01-01")}]}])
        notes = []
        self.assertEqual(reseed.reseed(self.seed_with(closed), self.data, notes), [])
        period = yaml.safe_load((self.data / "groups" / "abc.yaml").read_text())["chairs"][0]["periods"][0]
        self.assertEqual(period["end"], {"certainty": "group-closed", "date": "2026-12-01", "contributed": end["contributed"]})
        self.assertTrue(any("the group has closed" in n for n in notes))
        self.assertEqual(self.problems(), [])

    def test_a_corrected_end_the_seed_moves_the_start_past_is_noted(self):
        end = marked(exact("2013-01-01"), was=exact("2015-01-01"))
        self.write_group(group(chairs=[{"person": 1, "name": "Ada Chair", "status": "confirmed",
                                        "periods": [{"start": exact("2012-03-04"), "end": end}]}]))
        moved = group(chairs=[{"person": 1, "name": "Ada Chair", "status": "confirmed",
                               "periods": [{"start": exact("2014-02-01"), "end": exact("2015-01-01")}]}])
        notes = []
        self.assertEqual(reseed.reseed(self.seed_with(moved), self.data, notes), [])
        self.assertTrue(any("now ends before it starts" in n for n in notes))

    def test_an_entry_left_with_only_rejected_terms_is_noted_and_not_shown(self):
        early = {"start": exact("1995-03-01"), "end": exact("1997-04-01")}
        mine = group(chairs=[{"person": 1, "name": "Ada Chair", "status": "unconfirmed",
                              "periods": [{**early, "rejected": ["issue #24"]}, CorrectionTests.LATER_TERM]}])
        self.write_group(mine)
        seed = self.root / "seed"
        (seed / "groups").mkdir(parents=True)
        (seed / "reference").mkdir()
        (seed / "groups" / "abc.yaml").write_text(yaml.safe_dump(group(chairs=[
            {"person": 1, "name": "Ada Chair", "status": "unconfirmed", "periods": [early]}]), sort_keys=False))
        (seed / "reference" / "people.yaml").write_text(yaml.safe_dump(PEOPLE))
        notes = []
        self.assertEqual(reseed.reseed(seed, self.data, notes), [])
        self.assertTrue(any("every term the new seed gives Ada Chair is one contributors rejected" in n for n in notes))
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        index = (out / "index.html").read_text()
        self.assertIn("0 people", index)
        self.assertIn("0 suggested roles", index)
        self.assertNotIn("Ada Chair", (out / "people.html").read_text())
        self.assertIn("No chairs recorded yet", (out / "groups" / "abc.html").read_text())


class SourcesRequiredTests(DataDirMixin, unittest.TestCase):
    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def setUp(self):
        super().setUp()
        self.write_group(group())
        self.git("init", "-q", "-b", "main")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "seed")
        self.git("checkout", "-q", "-b", "change")

    def commit(self):
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "change")

    def sources_problems(self):
        return validate.changed_without_sources(cd.load(self.data), "main", self.root)

    def test_a_corrected_date_is_marked_with_its_sources_and_what_it_replaced(self):
        was = {"certainty": "exact", "date": "2012-03-04"}
        g = group()
        g["chairs"][0]["periods"][0]["start"] = {"certainty": "announced", "date": "2011-05-06"}
        self.write_group(g)
        self.commit()
        problems = [m for _, m in self.sources_problems()]
        self.assertTrue(any("changes its start; mark it `contributed`" in m for m in problems), problems)
        g["chairs"][0]["periods"][0]["start"]["contributed"] = {"sources": ["issue #5"]}
        self.write_group(g)
        self.commit()
        self.assertTrue(any("`contributed.was` must be what the records said" in m for _, m in self.sources_problems()))
        g["chairs"][0]["periods"][0]["start"]["contributed"]["was"] = was
        self.write_group(g)
        self.commit()
        self.assertEqual(self.sources_problems(), [])

    def corrected_base(self):
        """Base data whose start a contributor already corrected."""
        g = group()
        g["chairs"][0]["periods"][0]["start"] = {
            "certainty": "announced", "date": "2004-03-01",
            "contributed": {"sources": ["issue #5"], "was": {"certainty": "exact", "date": "2012-03-04"}}}
        self.write_group(g)
        self.commit()
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "change")
        self.git("checkout", "-q", "-b", "again")
        return g

    def again_problems(self):
        return [m for _, m in validate.changed_without_sources(cd.load(self.data), "change", self.root)]

    def test_a_corrected_date_can_be_corrected_again(self):
        g = self.corrected_base()
        start = g["chairs"][0]["periods"][0]["start"]
        start["date"] = "2004-02-01"
        start["contributed"]["sources"].append("issue #10")
        self.write_group(g)
        self.commit()
        self.assertEqual(self.again_problems(), [])

    def quiet_main(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return validate.main([str(self.data), "--base", "change"])

    def test_malformed_sources_or_person_are_reported_not_a_crash(self):
        g = self.corrected_base()
        g["chairs"][0]["sources"] = [{"See RFC 1234": "section 2"}]
        self.write_group(g)
        self.commit()
        self.assertEqual(self.quiet_main(), 1)
        g["chairs"][0]["sources"] = ["issue #11"]
        g["chairs"][0]["person"] = [1]
        g["rejected"] = [{"person": [1], "sources": ["issue #12"]}]
        self.write_group(g)
        self.commit()
        self.assertTrue(any("`person` must be" in m for m in self.problems()))
        self.assertEqual(self.quiet_main(), 1)

    def test_other_malformed_values_are_reported_not_a_crash(self):
        g = self.corrected_base()
        for field, value in (("state", ["active"]), ("status", ["confirmed"]), ("certainty", ["exact"]),
                             ("person", True), ("end", {"certainty": "exact", "date": "9999-12"}), ("chairs", 1),
                             ("chartered", "0001-01-10")):
            with self.subTest(field=field):
                bad = copy.deepcopy(g)
                if field in ("state", "chairs", "chartered"):
                    bad[field] = value
                elif field in ("status", "person"):
                    bad["chairs"][0][field] = value
                elif field == "certainty":
                    bad["chairs"][0]["periods"][0]["start"]["contributed"]["was"]["certainty"] = value
                else:
                    bad["chairs"][0]["periods"][0]["end"] = value
                self.write_group(bad)
                self.commit()
                if field == "end":
                    self.assertIn(self.quiet_main(), (0, 1))  # a real date, however far off: no crash
                else:
                    self.assertEqual(self.quiet_main(), 1)

    def test_taking_a_mark_off_needs_a_reason(self):
        g = self.corrected_base()
        periods = g["chairs"][0]["periods"]
        periods[0]["start"] = dict(periods[0]["start"]["contributed"]["was"])  # what the records said
        self.write_group(g)
        self.commit()
        self.assertTrue(any("no longer marked as a contributor's correction" in m for m in self.again_problems()))
        g["chairs"][0]["sources"] = ["issue #11: the 2004 date was a different group"]
        self.write_group(g)
        self.commit()
        self.assertEqual(self.again_problems(), [])

    def test_a_mark_on_an_unchanged_date_or_edited_notes_are_refused(self):
        g = group()
        g["chairs"][0]["periods"][0]["start"]["contributed"] = {"sources": ["issue #12"]}
        g["chairs"][0]["periods"][0]["notes"] = ["Start: my own reasoning"]
        self.write_group(g)
        self.commit()
        problems = [m for _, m in self.sources_problems()]
        self.assertTrue(any("`contributed.was` must be what the records said" in m for m in problems), problems)
        self.assertTrue(any("`notes` are written by the seed" in m for m in problems), problems)
        g["chairs"][0]["periods"][0]["start"]["contributed"]["was"] = {"certainty": "exact", "date": "2012-03-04"}
        self.write_group(g)
        self.commit()
        self.assertTrue(any("marked `contributed` but not changed" in m for _, m in self.sources_problems()))

    def test_a_term_that_was_not_one_is_marked_not_removed(self):
        g = group()
        g["chairs"][0]["periods"].insert(0, {"start": {"certainty": "approximate", "date": "2005"},
                                             "end": {"certainty": "approximate", "date": "2008"}})
        self.write_group(g)
        self.commit()
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "change")
        self.git("checkout", "-q", "-b", "fix")
        del g["chairs"][0]["periods"][0]
        self.write_group(g)
        self.commit()
        problems = [m for _, m in validate.changed_without_sources(cd.load(self.data), "change", self.root)]
        self.assertTrue(any("was removed; keep it and mark it `rejected`" in m for m in problems), problems)
        g["chairs"][0]["periods"].insert(0, {"start": {"certainty": "approximate", "date": "2005"},
                                             "end": {"certainty": "approximate", "date": "2008"},
                                             "rejected": ["issue #6"]})
        self.write_group(g)
        self.commit()
        self.assertEqual(validate.changed_without_sources(cd.load(self.data), "change", self.root), [])
        # Taking the rejection back needs a reason.
        self.git("checkout", "-q", "change")
        self.git("merge", "-q", "fix")
        self.git("checkout", "-q", "-b", "unreject")
        del g["chairs"][0]["periods"][0]["rejected"]
        self.write_group(g)
        self.commit()
        problems = [m for _, m in validate.changed_without_sources(cd.load(self.data), "fix", self.root)]
        self.assertTrue(any("no longer marked `rejected`" in m for m in problems), problems)

    def test_an_added_term_is_marked(self):
        g = group()
        added = {"start": {"certainty": "approximate", "date": "2005"}, "end": {"certainty": "approximate", "date": "2008"}}
        g["chairs"][0]["periods"].insert(0, added)
        self.write_group(g)
        self.commit()
        self.assertTrue(any("added term" in m for _, m in self.sources_problems()))
        for side in ("start", "end"):
            added[side]["contributed"] = {"sources": ["issue #7"]}
        self.write_group(g)
        self.commit()
        self.assertEqual(self.sources_problems(), [])

    def test_other_changes_still_need_a_contributed_entry(self):
        g = group()
        g["chairs"][0]["name"] = "Ada B. Chair"
        self.write_group(g)
        self.commit()
        problems = [m for _, m in self.sources_problems()]
        self.assertTrue(any("add a `sources` list" in m for m in problems))
        self.assertTrue(any("set `status: contributed`" in m for m in problems))

    def test_a_confirmation_is_not_a_change(self):
        g = group()
        g["chairs"][0]["confirmations"] = ["issue #3"]
        self.write_group(g)
        self.commit()
        self.assertEqual(self.sources_problems(), [])

    def test_unchanged_entries_need_nothing(self):
        g = group()
        g["chairs"].append({
            "person": None, "name": "Old Timer", "status": "contributed",
            "periods": [{"start": {"certainty": "approximate", "date": "1995"}, "end": {"certainty": "approximate", "date": "1998"}}],
            "sources": ["IETF 35 proceedings"],
        })
        self.write_group(g)
        self.commit()
        self.assertEqual(self.sources_problems(), [])


class RenderTests(DataDirMixin, unittest.TestCase):
    def test_pages_and_prefilled_issue_links(self):
        g = group()
        g["chairs"].append({
            "person": None, "name": "Old Timer", "status": "contributed",
            "periods": [{"start": {"certainty": "approximate", "date": "1995"}, "end": {"certainty": "approximate", "date": "1998"}}],
            "sources": ["IETF 35 proceedings"],
        })
        g["chairs"][0]["periods"][0]["notes"] = ["Start: the BOF met at IETF 49 (2000-12-10)"]
        g["chairs"][0]["evidence"] = [{
            "kind": "WG Action", "date": "2001-03-12", "subject": "WG ACTION: A Big Charter (abc)",
            "url": "https://mailarchive.ietf.org/arch/msg/ietf-announce-old/example/",
        }, {
            "kind": "list message", "date": "2013-06-08", "says": "start", "subject": "[abc] New co-chair",
            "url": "https://mailarchive.ietf.org/arch/msg/abc/example/", "excerpt": "Please welcome Ada <Chair>.",
        }, {
            "kind": "chair activity", "first": "2013-07-01", "last": "2015-02-03", "messages": 12,
            "examples": [{"date": "2014-01-02", "subject": "[abc] WGLC: draft-ietf-abc-foo",
                          "url": "https://mailarchive.ietf.org/arch/msg/abc/wglc/"}],
        }, {
            "kind": "proceedings", "listed_in": 3, "first": "1997-04-07", "last": "1998-11-25",
            "examples": [{"date": "1997-04-07", "subject": "IETF 38 proceedings charter",
                          "url": "https://www.ietf.org/proceedings/38/abc.htm"}],
        }, {
            "kind": "list message", "date": "2007-04-23", "says": "end", "implied": "another chair became the sole chair",
            "subject": "[abc] New chair", "url": "https://mailarchive.ietf.org/arch/msg/abc/sole/",
            "excerpt": "Bob has agreed to take over as the sole chair.",
        }, {
            "kind": "joined the IESG", "after_meeting": "74", "after": "2009-03-22", "by_meeting": "75", "by": "2009-07-26",
        }, {
            "kind": "BOF session", "meeting": "49", "date": "2000-12-10",
            "url": "https://www.ietf.org/proceedings/49/abc.htm",
        }, {
            "kind": "minutes without them", "date": "1999-03-01", "subject": "IETF 44 proceedings charter",
            "url": "https://www.ietf.org/proceedings/44/abc.htm",
        }]
        self.write_group(g)
        out = self.root / "site"
        site = render.Site(cd.load(self.data), out, "example/chairs")
        site.build(Path(__file__).parent.parent / "site")
        for page in ("index.html", "people.html", "groups.html", "groups/abc.html", "people/00000000-0000-4000-8000-000000000001.html", "people/n-old-timer.html"):
            self.assertTrue((out / page).exists(), page)
        person = (out / "people" / "00000000-0000-4000-8000-000000000001.html").read_text()
        self.assertIn("https://datatracker.ietf.org/person/00000000-0000-4000-8000-000000000001", person)
        link = next(part.split('"')[0] for part in person.split('href="') if "correction.yml" in part)
        query = parse_qs(urlparse(link.replace("&amp;", "&")).query)
        self.assertEqual(query["group"], ["abc"])
        self.assertEqual(query["person"], ["00000000-0000-4000-8000-000000000001"])
        self.assertIn("2012-03-04 to present", query["recorded"][0])
        self.assertIn('<a href="https://mailarchive.ietf.org/arch/msg/ietf-announce-old/example/">', person)
        self.assertIn("Group list message about joining, 2013-06-08", person)
        self.assertIn("<q>Please welcome Ada &lt;Chair&gt;.</q>", person)
        self.assertIn('Started 12 chair-type threads', person)
        self.assertIn("Listed as chair in 3 of the charter snapshots in meeting proceedings", person)
        self.assertIn('Not listed among the chairs in <a href="https://www.ietf.org/proceedings/44/abc.htm">', person)
        self.assertIn('<a href="https://mailarchive.ietf.org/arch/msg/abc/wglc/">', person)
        self.assertFalse((out / "people" / "1.html").exists())
        self.assertIn('href="../people/00000000-0000-4000-8000-000000000001.html"', (out / "groups" / "abc.html").read_text())
        self.assertIn('<section class="glossary" id="dates">', person)
        self.assertIn(">by 2006-03-19<", person)  # the legend shows each form as dates appear
        self.assertIn('href="#dates"', person)
        self.assertNotIn("on-or-before</dt>", person)
        self.assertIn("BOF only", (out / "index.html").read_text() + person)  # explained in the legend
        self.assertIn("Group list message naming a new sole chair, so the other chairs&#x27; terms ended, 2007-04-23", person)
        self.assertIn("Joined the IESG after IETF 74 (2009-03-22) and by IETF 75 (2009-07-26).", person)
        self.assertIn("How the dates were set:", person)
        self.assertIn("<b>Start:</b> the BOF met at IETF 49 (2000-12-10)", person)
        self.assertIn('The BOF met at <a href="https://www.ietf.org/proceedings/49/abc.htm">IETF 49</a>', person)
        self.assertIn("about 1995", (out / "people" / "n-old-timer.html").read_text())


class AreaHistoryTests(DataDirMixin, unittest.TestCase):
    def test_a_group_that_moved_shows_every_area(self):
        self.write_people(PEOPLE)
        self.write_group(group(acronym="avt", parent="rai", state="conclude", closed="2011-03-18", chairs=[], areas=[
            {"area": "tsv", "first": "1995-04-03", "last": "2005-03-06"},
            {"area": "rai", "first": "2006-07-09", "last": "2011-03-18"}]), "avt")
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        page = (out / "groups" / "avt.html").read_text()
        self.assertIn("concluded 2011-03-18.\nAreas: tsv (1995–2005), then rai (2006–2011).", page)
        index = (out / "groups.html").read_text()
        self.assertGreater(index.index("<h2>tsv</h2>"), index.index("<h2>rai</h2>"))
        self.assertEqual(index.count("groups/avt.html"), 2)  # under both areas

    def test_an_active_group_is_still_in_its_last_area(self):
        self.write_people(PEOPLE)
        self.write_group(group(acronym="nfsv4", parent="wit", areas=[
            {"area": "tsv", "first": "1998-08-05", "last": "2023-11-21"},
            {"area": "wit", "first": "2024-01-17", "last": None}]), "nfsv4")
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        self.assertIn("tsv (1998–2023), then wit (since 2024)", (out / "groups" / "nfsv4.html").read_text())

    def test_lifespan_puts_the_closing_date_with_the_closing_state(self):
        life = render.Site.lifespan_text
        self.assertEqual(life(group(state="conclude", closed="2014-11-08")),
                         "WG, started 2010-01-01, concluded 2014-11-08.")
        self.assertEqual(life(group()), "WG, started 2010-01-01, active.")
        self.assertEqual(life(group(state="bof-conc", started=None, never_chartered=True)), "BOF, concluded.")
        self.assertEqual(life(group(state="bof", started=None, never_chartered=True)), "BOF.")

    def test_state_names(self):
        self.assertEqual(cd.state_text("conclude"), "concluded")
        self.assertEqual(cd.state_text("bof-conc"), "BOF concluded")
        self.write_people(PEOPLE)
        self.write_group(group(state="concluded"))
        self.assertTrue(any("`state` must be one of" in m for m in self.problems()))

    def test_areas_need_dates(self):
        self.write_people(PEOPLE)
        self.write_group(group(areas=[{"area": "tsv", "first": "1995"}, {"area": "rai", "first": "2006"}]))
        self.assertTrue(any("`areas` must be" in m for m in self.problems()))  # only the current area is open

    def test_a_closed_groups_areas_all_end(self):
        self.write_people(PEOPLE)
        self.write_group(group(state="conclude", closed="2011-03-18", chairs=[],
                               areas=[{"area": "rai", "first": "2006", "last": None}]))
        self.assertTrue(any("`areas` must be" in m for m in self.problems()))


class RecordEvidenceTests(DataDirMixin, unittest.TestCase):
    def test_the_datatracker_record_is_shown_and_linked(self):
        self.write_people(PEOPLE)
        g = group(acronym="iasa20", state="bof", never_chartered=True, bof=True)
        g["history_url"] = "https://datatracker.ietf.org/group/iasa20/history/"
        g["chairs"][0]["evidence"] = [{"kind": "datatracker record", "date": "2017-02-27", "says": "start",
                                       "text": "Chairs changed to Gonzalo Camarillo, Leslie Daigle",
                                       "url": "https://datatracker.ietf.org/group/iasa20/history/"}]
        self.write_group(g, "iasa20")
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        page = (out / "groups" / "iasa20.html").read_text()
        self.assertIn('Datatracker record of joining, 2017-02-27: <a href="https://datatracker.ietf.org/group/iasa20/history/">'
                      "“Chairs changed to Gonzalo Camarillo, Leslie Daigle”</a>", page)
        self.assertIn('<a href="https://datatracker.ietf.org/group/iasa20/history/">from datatracker records</a>', page)


class ChartingAnnouncementTests(DataDirMixin, unittest.TestCase):
    def test_not_named_at_chartering_is_shown(self):
        self.write_people(PEOPLE)
        g = group(acronym="oauth", bof=True, chartered="2009-05-12")
        g["chairs"][0]["evidence"] = [{"kind": "chartering announcement without them", "date": "2009-05-13",
                                       "subject": "WG Action: Open Authentication Protocol (oauth)",
                                       "url": "https://mailarchive.ietf.org/arch/msg/ietf-announce/abc/"}]
        self.write_group(g, "oauth")
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        self.assertIn("Not named among the chairs when the group was chartered, 2009-05-13: "
                      '<a href="https://mailarchive.ietf.org/arch/msg/ietf-announce/abc/">“WG Action: Open Authentication Protocol (oauth)”</a>',
                      (out / "groups" / "oauth.html").read_text())


class IesgActionTests(DataDirMixin, unittest.TestCase):
    def test_iesg_decisions_are_listed_with_links(self):
        self.write_people(PEOPLE)
        g = group(acronym="can", state="replaced", never_chartered=True, bof=True, chairs=[])
        g["iesg_actions"] = [
            {"date": "2023-02-01", "decision": "bof approved", "url": "https://datatracker.ietf.org/doc/minutes-a/"},
            {"date": "2023-03-02", "decision": "chartered", "renamed_to": "cats", "url": "https://datatracker.ietf.org/doc/minutes-b/"}]
        self.write_group(g, "can")
        self.assertEqual(self.problems(), [])
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        page = (out / "groups" / "can.html").read_text()
        self.assertIn('IESG decisions in its telechat minutes: <a href="https://datatracker.ietf.org/doc/minutes-a/">BOF approved, '
                      '2023-02-01</a>; <a href="https://datatracker.ietf.org/doc/minutes-b/">charter approved as cats, 2023-03-02</a>.', page)

    def test_a_seating_the_secretariat_dated(self):
        self.write_people(PEOPLE)
        g = group(acronym="lemonade")
        g["chairs"][0]["evidence"] = [{"kind": "joined the IESG", "source": "secretariat", "date": "2012-03-28",
                                       "meeting": "83"}]
        self.write_group(g, "lemonade")
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        self.assertIn("Became an Area Director on 2012-03-28 (first meeting as AD: IETF 83), per the IETF Secretariat",
                      (out / "groups" / "lemonade.html").read_text())

    def test_narrative_minutes_reports_are_evidence(self):
        self.write_people(PEOPLE)
        g = group(acronym="l3vpn")
        g["chairs"][0]["evidence"] = [{"kind": "IESG minutes", "date": "2006-03-30", "says": "end",
                                       "subject": "IESG narrative minutes, 2006-03-30",
                                       "url": "https://datatracker.ietf.org/doc/narrative-minutes-x/",
                                       "excerpt": "Ross stepping down as L3VPN co-chair (after moving to IESG)."}]
        self.write_group(g, "l3vpn")
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        self.assertIn("Reported to the IESG as leaving, 2006-03-30", (out / "groups" / "l3vpn.html").read_text())

    def test_iesg_actions_need_dates(self):
        self.write_people(PEOPLE)
        g = group(chairs=[]); g["iesg_actions"] = [{"decision": "chartered"}]
        self.write_group(g)
        self.assertTrue(any("`iesg_actions` must be" in m for m in self.problems()))


class SuccessionTests(DataDirMixin, unittest.TestCase):
    def build(self):
        out = self.root / "site"
        render.Site(cd.load(self.data), out, "example/chairs").build(Path(__file__).parent.parent / "site")
        return out

    def test_a_bof_that_went_on_under_another_acronym(self):
        self.write_people(PEOPLE)
        self.write_group(group(acronym="iasa20", state="replaced", closed="2018-05-09", chairs=[], bof=True,
                               never_chartered=True, became={"group": "iasa2", "how": "the datatracker says so"}), "iasa20")
        self.write_group(group(acronym="iasa2", chairs=[], began_as=["iasa20"]), "iasa2")
        self.assertEqual(self.problems(), [])
        out = self.build()
        bof = (out / "groups" / "iasa20.html").read_text()
        self.assertIn('A BOF that went on as <a href="../groups/iasa2.html">iasa2</a> (the datatracker says so)', bof)
        self.assertIn('Carries on from <a href="../groups/iasa20.html">iasa20</a>.', (out / "groups" / "iasa2.html").read_text())

    def test_a_working_group_that_went_on_as_another(self):
        self.write_people(PEOPLE)
        for a in ("bmwg", "ippm"):
            self.write_group(group(acronym=a, state="conclude", closed="2026-11-04", chairs=[],
                                   became={"group": "bpm", "how": "the datatracker says so"}), a)
        self.write_group(group(acronym="bpm", chairs=[]), "bpm")
        out = self.build()
        self.assertIn('It went on as <a href="../groups/bpm.html">bpm</a> (the datatracker says so).',
                      (out / "groups" / "bmwg.html").read_text())
        self.assertIn("Carries on from <a href=\"../groups/bmwg.html\">bmwg</a> and <a href=\"../groups/ippm.html\">ippm</a>.",
                      (out / "groups" / "bpm.html").read_text())

    def test_no_known_successor_is_not_a_claim_there_was_none(self):
        self.write_people(PEOPLE)
        self.write_group(group(acronym="furi", state="conclude", closed="2003-12-10", chairs=[], bof=True,
                               never_chartered=True, became=None), "furi")
        page = (self.build() / "groups" / "furi.html").read_text()
        self.assertIn("no working group was chartered under this acronym", page)
        self.assertNotIn("not chartered as a working group", page)
        self.assertIn("template=successor.yml", page)

    def test_became_must_name_another_group(self):
        self.write_people(PEOPLE)
        self.write_group(group(acronym="iasa20", chairs=[], became={"group": "nosuch"}), "iasa20")
        self.assertTrue(any("`became` names 'nosuch'" in m for m in self.problems()))


class BofPhaseTests(unittest.TestCase):
    def period(self, start, end):
        return {"start": start, "end": end}

    def test_never_chartered_bof(self):
        g = {"bof": True, "state": "bof-conc"}
        self.assertEqual(cd.bof_phase(g, self.period({"certainty": "evidence-only", "not_after": "2010-03"},
                                                     {"certainty": "group-closed", "date": "2010-11-01"})), "bof")

    def test_bof_the_datatracker_shows_as_concluded(self):
        g = {"bof": True, "state": "conclude", "never_chartered": True, "chartered": None}
        p = self.period({"certainty": "on-or-before", "date": "2003-12-10"}, {"certainty": "group-closed", "date": "2003-12-10"})
        self.assertEqual(cd.bof_phase(g, p), "bof")

    def test_an_end_known_only_to_within_days_after_chartering_is_bof_only(self):
        g = {"bof": True, "state": "active", "chartered": "2009-05-12"}  # oauth
        def ending(not_before, not_after):
            return self.period({"certainty": "evidence-only", "not_after": "2008-11-16"},
                               {"certainty": "between", "not_before": not_before, "not_after": not_after})
        self.assertEqual(cd.bof_phase(g, ending("2008-12-01", "2009-05-15")), "bof")  # Mark Nottingham
        self.assertEqual(cd.bof_phase(g, ending("2008-12-01", "2009-05-12")), "bof")  # the charter date itself
        self.assertIsNone(cd.bof_phase(g, ending("2008-12-01", "2009-07-15")))  # could have chaired the WG for weeks

    def test_chartered_group(self):
        g = {"bof": True, "state": "conclude", "chartered": "2001-11-01"}
        bof_only = self.period({"certainty": "evidence-only", "not_after": "2001-08-05"},
                               {"certainty": "between", "not_before": "2001-08-05", "not_after": "2001-10-01"})
        through = self.period({"certainty": "on-or-before", "date": "2001-08-14"},
                              {"certainty": "group-closed", "date": "2009-05-01"})
        at_charter = self.period({"certainty": "approximate", "date": "2001-10-25"},
                                 {"certainty": "group-closed", "date": "2009-05-01"})
        unknown_end = self.period({"certainty": "evidence-only", "not_after": "2001-08-14"},
                                  {"certainty": "evidence-only", "not_before": "2001-09-01"})
        self.assertEqual(cd.bof_phase(g, bof_only), "bof")
        self.assertEqual(cd.bof_phase(g, through), "bof-wg")
        self.assertIsNone(cd.bof_phase(g, at_charter))  # named at chartering, days before the state change
        self.assertIsNone(cd.bof_phase(g, unknown_end))  # might have ended before or after chartering
        self.assertIsNone(cd.bof_phase({"bof": False, "chartered": "2001-11-01"}, through))


class DescribeTests(unittest.TestCase):
    def test_partial_date_ranges(self):
        self.assertEqual(str(cd.latest("2024-02")), "2024-02-29")
        self.assertEqual(str(cd.earliest("1998")), "1998-01-01")
        self.assertEqual(str(cd.latest("1998")), "1998-12-31")

    def test_descriptions(self):
        self.assertEqual(cd.describe_start({"certainty": "on-or-before", "date": "2011-12-09"}), "by 2011-12-09")
        self.assertEqual(cd.describe_end({"certainty": "between", "not_before": "2011-12-09"}), "after 2011-12-09")
        self.assertEqual(cd.describe_end({"certainty": "group-closed", "date": "2003-12-10"}), "2003-12-10 (group closed)")
        self.assertEqual(cd.describe_end({"certainty": "on-or-before", "date": "2000-03-26"}), "ended by 2000-03-26")


BARRY = "c048345f-4b8b-4ce9-9a66-0a142cace561"


def ad_term(**overrides):
    t = {
        "person": BARRY, "name": "Barry Leiba", "area": "app",
        "start": {"certainty": "exact", "date": "2012-03-28", "time": "16:30", "zone": "Europe/Paris", "basis": "plenary"},
        "end": {"certainty": "exact", "date": "2015-05-29", "time": "21:27", "zone": "UTC", "basis": "announcement"},
        "first_meeting": 83, "last_meeting": 92,
    }
    t.update(overrides)
    return t


class AreaDirectorTests(DataDirMixin, unittest.TestCase):
    def write_ads(self, terms, **top):
        doc = {"sources": ["IETF Secretariat"], "terms": terms}
        doc.update(top)
        (self.data / cd.AREA_DIRECTORS).write_text(json.dumps(doc))

    def test_none_is_fine(self):
        self.assertEqual(self.problems(), [])

    def test_a_reorganisation_hands_over_at_one_moment(self):
        art = ad_term(area="art", start=ad_term()["end"], first_meeting=93, last_meeting=None,
                      end={"certainty": "ongoing"})
        self.write_ads([ad_term(), art])
        self.assertEqual(self.problems(), [])

    def test_overlapping_seats(self):
        # Seated in Brisbane at 17:00 (07:00 UTC) while the last term runs to 22:50 UTC.
        sec = ad_term(area="sec", end={"certainty": "exact", "date": "2024-03-20", "time": "22:50", "zone": "UTC",
                                       "basis": "plenary"}, start={"certainty": "exact", "date": "2019-03-27"},
                      first_meeting=104, last_meeting=119)
        gen = ad_term(area="gen", start={"certainty": "exact", "date": "2024-03-20", "time": "17:00",
                                         "zone": "Australia/Brisbane", "basis": "plenary"},
                      end={"certainty": "ongoing"}, first_meeting=119, last_meeting=None)
        self.write_ads([sec, gen])
        self.assertEqual(len([p for p in self.problems() if "overlaps" in p]), 1)

    def test_people_are_named_by_uuid(self):
        self.write_ads([ad_term(person=1)])
        self.assertIn("`person` must be the person's datatracker UUID", self.problems()[0])

    def test_times_need_a_real_zone_and_a_basis(self):
        start = dict(ad_term()["start"], zone="Americas/Dallas", basis="dinner")
        self.write_ads([ad_term(start=start)])
        problems = " ".join(self.problems())
        self.assertIn("`zone` must be a time zone name", problems)
        self.assertIn("`basis` must be one of", problems)

    def test_last_meeting_goes_with_an_end(self):
        self.write_ads([ad_term(last_meeting=None)])
        self.assertIn("`last_meeting` is null exactly when the term is ongoing", self.problems()[0])

    def test_one_name_per_person_and_known_areas(self):
        self.write_ads([ad_term(), ad_term(name="B. Leiba", area="xyz", start={"certainty": "exact", "date": "2019-03-27"},
                                           end={"certainty": "exact", "date": "2021-03-10"})])
        problems = " ".join(self.problems())
        self.assertIn("use one name", problems)
        self.assertIn("`area` must be an area acronym", problems)

    def test_not_json(self):
        (self.data / cd.AREA_DIRECTORS).write_text("{")
        self.assertIn("not valid JSON", self.problems()[0])


if __name__ == "__main__":
    unittest.main()
