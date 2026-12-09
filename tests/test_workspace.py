"""The workspace layer: a project folder that commands write and the web page reads."""
import json
import unittest

from leastpriv.contract import ContractError
from leastpriv.recorder.lines import format_line
from leastpriv.workspace import DIRNAME, Workspace, WorkspaceError, discover_root

from .helpers import TmpCase

CLOUD = json.dumps({"eventTime": "2026-01-01T00:00:00Z", "eventSource": "s3.amazonaws.com", "eventName": "GetObject",
                    "awsRegion": "ap-south-1",
                    "userIdentity": {"arn": "arn:aws:sts::000000000000:assumed-role/shop/session"}})


def line(host, decision="recorded", port=443):
    return format_line("shop", host, port, decision)


class Basics(TmpCase):
    def test_init_creates_the_folder_and_an_empty_chain_that_verifies(self):
        ws = Workspace.init(self.tmp, "shop")
        self.assertTrue((self.tmp / DIRNAME / "config.json").is_file())
        self.assertEqual(ws.application, "shop")
        self.assertTrue(ws.verify().ok)
        self.assertEqual(ws.status()["events"], 0)

    def test_init_twice_is_refused(self):
        Workspace.init(self.tmp, "shop")
        with self.assertRaises(WorkspaceError):
            Workspace.init(self.tmp, "shop")

    def test_bad_application_names_are_refused(self):
        for bad in ("", "has space", "-lead", "a/b", "x" * 65):
            with self.assertRaises(WorkspaceError, msg=bad):
                Workspace.init(self.tmp / "w", bad)

    def test_discovery_walks_up_like_git_and_fails_outside(self):
        Workspace.init(self.tmp, "shop")
        deep = self.tmp / "a" / "b"
        deep.mkdir(parents=True)
        self.assertEqual(discover_root(deep), self.tmp.resolve())
        self.assertEqual(Workspace.open(deep).root, self.tmp.resolve())
        other = self.tmp.parent / "leastpriv-not-a-workspace"
        other.mkdir(exist_ok=True)
        try:
            with self.assertRaises(WorkspaceError):
                Workspace.open(other)
        finally:
            other.rmdir()

    def test_a_damaged_config_is_reported_not_a_traceback(self):
        Workspace.init(self.tmp, "shop")
        (self.tmp / DIRNAME / "config.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(WorkspaceError):
            Workspace(self.tmp)

    def test_the_anchor_can_live_in_another_folder(self):
        ws = Workspace.init(self.tmp / "proj", "shop", anchor_dir=self.tmp / "elsewhere")
        self.assertTrue(ws.anchor_is_external)
        with ws.appender() as ap:
            ap.add(line("a.example"))
        self.assertTrue((self.tmp / "elsewhere" / "shop.anchor").is_file())
        self.assertFalse((self.tmp / "proj" / DIRNAME / "anchor").exists())
        self.assertTrue(ws.verify().ok)
        with self.assertRaises(WorkspaceError):             # a second workspace may not reuse the same anchor file
            Workspace.init(self.tmp / "proj2", "shop", anchor_dir=self.tmp / "elsewhere")


class Appending(TmpCase):
    def setUp(self):
        super().setUp()
        self.ws = Workspace.init(self.tmp, "shop")

    def test_lines_are_normalised_chained_and_anchored_as_they_arrive(self):
        with self.ws.appender() as ap:
            ap.add(line("a.example"))
            self.assertTrue(self.ws.verify().ok)             # already consistent before the writer closes
            ap.add(line("b.example", "blocked"))
            ap.add(CLOUD)
            self.assertEqual(ap.count, 3)
            self.assertEqual(dict(ap.per_format), {"egress_proxy": 2, "cloudtrail": 1})
        res = self.ws.verify()
        self.assertTrue(res.ok)
        self.assertEqual(res.entries, 3)

    def test_a_second_writer_is_refused_until_the_first_closes(self):
        first = self.ws.appender()
        try:
            with self.assertRaises(WorkspaceError):
                self.ws.appender()
        finally:
            first.close()
        self.ws.appender().close()                           # free again

    def test_reopening_continues_the_same_chain(self):
        with self.ws.appender() as ap:
            ap.add(line("a.example"))
        with self.ws.appender() as ap:
            ap.add(line("b.example"))
        self.assertEqual(self.ws.verify().entries, 2)

    def test_event_views_for_network_cloud_and_unknown_lines(self):
        with self.ws.appender() as ap:
            ap.add(line("a.example", "allowed", 443))
            ap.add(CLOUD)
            ap.add("this is nothing any format knows")
        ev = self.ws.events()
        self.assertEqual([(e["n"], e["kind"], e["target"], e["decision"]) for e in ev], [
            (1, "network", "a.example:443", "allowed"),
            (2, "cloud", "s3:GetObject", "observed"),
            (3, "other", "this is nothing any format knows", "observed")])
        self.assertTrue(ev[0]["time"].startswith("20"))
        self.assertEqual(self.ws.events(since=2)[0]["n"], 3)
        self.assertEqual(self.ws.events(since=3), [])
        self.assertEqual(len(self.ws.events(limit=1)), 1)


class ContractFlow(TmpCase):
    def setUp(self):
        super().setUp()
        self.ws = Workspace.init(self.tmp, "shop")

    def record(self, *lines):
        with self.ws.appender() as ap:
            for ln in lines:
                ap.add(ln)

    def test_drafting_needs_something_recorded(self):
        with self.assertRaises(WorkspaceError):
            self.ws.draft_contract()

    def test_draft_lists_what_was_seen_and_leaves_out_what_the_proxy_refused(self):
        self.record(line("a.example"), line("evil.example", "blocked"), CLOUD)
        c = self.ws.draft_contract()
        self.assertEqual(c.status, "draft")
        self.assertEqual(c.allowed_domains, ["a.example"])
        self.assertEqual(c.allowed_actions, ["s3:GetObject"])
        self.assertEqual(self.ws.contract().allowed_domains, ["a.example"])
        self.assertIsNone(self.ws.drift())                   # a draft is not enforced, so there is no drift to report

    def test_approval_needs_a_name_and_a_contract_and_happens_once(self):
        with self.assertRaises(WorkspaceError):
            self.ws.approve("Asha")                          # nothing drafted yet
        self.record(line("a.example"))
        self.ws.draft_contract()
        with self.assertRaises(ContractError):
            self.ws.approve("  ")
        self.assertEqual(self.ws.approve("Asha").approved_by, "Asha")
        with self.assertRaises(WorkspaceError):
            self.ws.approve("Bo")

    def test_an_approved_contract_is_not_replaced_without_force(self):
        self.record(line("a.example"))
        self.ws.draft_contract()
        self.ws.approve("Asha")
        self.record(line("later.example"))
        with self.assertRaises(WorkspaceError):
            self.ws.draft_contract()
        self.assertEqual(self.ws.contract().allowed_domains, ["a.example"])
        c = self.ws.draft_contract(force=True)
        self.assertEqual((c.status, c.allowed_domains), ("draft", ["a.example", "later.example"]))

    def test_drift_after_approval_counts_what_is_outside_the_contract(self):
        self.record(line("a.example"))
        self.ws.draft_contract()
        self.ws.approve("Asha")
        self.record(line("a.example", "allowed"), line("evil.example", "blocked"), line("evil.example", "blocked"))
        d = self.ws.drift()
        self.assertEqual([(t, v, n) for t, v, n in d.unique()], [("domain", "evil.example", 2)])
        self.assertEqual(self.ws.status()["drift"]["total"], 2)

    def test_a_log_that_fails_verification_is_not_turned_into_a_contract(self):
        self.record(line("a.example"), line("b.example"))
        text = self.ws.chain_path.read_text(encoding="utf-8").replace("b.example", "c.example")
        self.ws.chain_path.write_text(text, encoding="utf-8")
        with self.assertRaises(WorkspaceError) as cm:
            self.ws.draft_contract()
        self.assertIn("fails verification", str(cm.exception))


class Evidence(TmpCase):
    def setUp(self):
        super().setUp()
        self.ws = Workspace.init(self.tmp, "shop")
        with self.ws.appender() as ap:
            for h in ("a.example", "b.example", "c.example"):
                ap.add(line(h))

    def lines(self):
        return self.ws.chain_path.read_text(encoding="utf-8").splitlines()

    def test_editing_an_entry_is_named(self):
        ls = self.lines()
        ls[1] = ls[1].replace("b.example", "x.example")
        self.ws.chain_path.write_text("\n".join(ls) + "\n", encoding="utf-8")
        res = self.ws.verify()
        self.assertFalse(res.ok)
        self.assertEqual(res.bad_index, 1)

    def test_cutting_off_the_end_is_caught_by_the_anchor_only(self):
        self.ws.chain_path.write_text("\n".join(self.lines()[:2]) + "\n", encoding="utf-8")
        res = self.ws.verify()
        self.assertFalse(res.ok)
        self.assertIsNone(res.bad_index)
        self.assertIn("anchor", res.reason)

    def test_a_missing_anchor_file_is_a_failure_not_a_pass(self):
        self.ws.anchor_path.unlink()
        res = self.ws.verify()
        self.assertFalse(res.ok)
        self.assertIn("missing", res.reason)

    def test_status_still_works_on_a_damaged_log_and_says_so(self):
        ls = self.lines()
        ls.insert(1, "{ this line is not json")
        self.ws.chain_path.write_text("\n".join(ls) + "\n", encoding="utf-8")
        st = self.ws.status()
        self.assertFalse(st["chain"]["ok"])
        self.assertEqual(st["events"], 3)                    # the readable entries are still shown

    def test_status_notices_new_events_and_a_broken_contract_file(self):
        self.assertEqual(self.ws.status()["events"], 3)
        with self.ws.appender() as ap:
            ap.add(line("d.example"))
        self.assertEqual(self.ws.status()["events"], 4)
        self.ws.contract_path.write_text("application: [", encoding="utf-8")
        st = self.ws.status()
        self.assertIn("error", st["contract"])
        self.assertEqual(st["events"], 4)

    def test_runs_are_listed_newest_first(self):
        self.ws.add_run("record", ["python", "x.py"], 0, "2026-01-01T00:00:00Z", 3, {"a:443/recorded": 3})
        self.ws.add_run("enforce", ["python", "y.py"], 1, "2026-01-02T00:00:00Z", 2, {})
        runs = self.ws.runs()
        self.assertEqual([r["mode"] for r in runs], ["enforce", "record"])
        self.assertEqual(runs[1]["command"], ["python", "x.py"])


if __name__ == "__main__":
    unittest.main()
