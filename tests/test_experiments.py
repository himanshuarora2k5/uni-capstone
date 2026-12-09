"""The experiment runners must keep reproducing the behaviour the paper reports (Tables 3 and 5)."""
import unittest

from experiments import e2_formats, e3_integrity, e6_pilot

from .helpers import REPO, TmpCase


class E3(unittest.TestCase):
    def test_detection_table_matches_the_paper(self):
        rows = {(r["attacker"], r["anchor"]): r for r in e3_integrity.detection(records=100)}
        self.assertEqual(rows[("edit-only", False)]["detected"], 4)
        self.assertEqual(rows[("edit-only", True)]["detected"], 5)
        self.assertEqual(rows[("rewriting", False)]["detected"], 0)
        self.assertEqual(rows[("rewriting", True)]["detected"], 5)
        self.assertEqual(rows[("edit-only", False)]["position_correct"], 4)
        self.assertEqual(rows[("edit-only", True)]["position_correct"], 4)
        self.assertEqual(rows[("rewriting", True)]["position_correct"], 0)
        # truncation is the one change an edit-only attacker gets away with when there is no anchor
        pc = rows[("edit-only", False)]["per_change"]
        self.assertEqual([k for k, v in pc.items() if not v["detected"]], ["truncate"])

    def test_truncation_cuts_exactly_ten_records(self):
        recs = e3_integrity.make_records(50)
        import tempfile, json
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.jsonl"
            e3_integrity.build_chain(p, recs)
            entries = [json.loads(x) for x in p.read_text().splitlines()]
        self.assertEqual(len(e3_integrity.tamper(entries, "truncate", 25, rewriting=False)), 40)

    def test_timing_runner_returns_every_measure(self):
        t = e3_integrity.timing(runs=1, write_n=300, sizes=(50, 100))
        for key in ("events_per_second_chained", "events_per_second_plain", "verify_seconds_50", "verify_seconds_100"):
            self.assertEqual(len(t[key]), 1)
            self.assertGreater(t[key][0], 0)


class E6(unittest.TestCase):
    def test_coverage_matches_the_paper_pilot(self):
        rows = e6_pilot.run()
        self.assertEqual([round(r["coverage_percent"]) for r in rows], [25, 50, 50, 100])
        self.assertEqual([(r["found"], r["expected"]) for r in rows], [(1, 4), (2, 4), (2, 4), (4, 4)])

    def test_coverage_formula(self):
        self.assertEqual(e6_pilot.coverage({"a", "x"}, {"a", "b", "c", "d"}), 25.0)


LINUX_RAW = [
    "Jun 14 15:16:01 combo sshd(pam_unix)[19939]: authentication failure; uid=0",
    "Jun  9 06:07:04 combo syslogd 1.4.1: restart.",
    "Jun 15 04:06:18 combo cron: job done",
]
LINUX_ROWS = [
    ("1", "Jun", "14", "15:16:01", "combo", "sshd(pam_unix)", "19939", "authentication failure; uid=0"),
    ("2", "Jun", "9", "06:07:04", "combo", "syslogd 1.4.1", "", "restart."),
    ("3", "Jun", "15", "04:06:18", "combo", "cron", "", "job done"),
]
OPENSSH_RAW = ["Dec 10 06:55:46 LabSZ sshd[24200]: Invalid user webmaster from 10.0.0.1"]
OPENSSH_ROWS = [("1", "Dec", "10", "06:55:46", "LabSZ", "24200", "Invalid user webmaster from 10.0.0.1")]
APACHE_RAW = ["[Sun Dec 04 04:47:44 2005] [notice] workerEnv.init() ok /etc/httpd/conf/workers2.properties"]
APACHE_ROWS = [("1", "Sun Dec 04 04:47:44 2005", "notice", "workerEnv.init() ok /etc/httpd/conf/workers2.properties")]


class E2(TmpCase):
    """Synthetic stand-ins for the Loghub files (the real ones are not committed)."""

    def make_data(self, linux_raw=LINUX_RAW, linux_rows=LINUX_ROWS):
        import csv
        d = self.tmp / "data"
        d.mkdir()
        specs = {
            "Linux": (linux_raw, ["LineId", "Month", "Date", "Time", "Level", "Component", "PID", "Content"], linux_rows),
            "OpenSSH": (OPENSSH_RAW, ["LineId", "Date", "Day", "Time", "Component", "Pid", "Content"], OPENSSH_ROWS),
            "Apache": (APACHE_RAW, ["LineId", "Time", "Level", "Content"], APACHE_ROWS),
        }
        for name, (raw, header, rows) in specs.items():
            (d / f"{name}_2k.log").write_text("\n".join(raw) + "\n", encoding="utf-8")
            with (d / f"{name}_2k.log_structured.csv").open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(header + ["EventId", "EventTemplate"])
                for r in rows:
                    w.writerow(list(r) + ["E1", "template"])
        return d

    def test_matching_data_scores_100_percent(self):
        res = e2_formats.run(self.make_data())
        by = {d["dataset"]: d for d in res["datasets"]}
        self.assertEqual(by["Linux"]["fields_per_line"], 7)
        self.assertEqual(by["OpenSSH"]["fields_per_line"], 6)
        self.assertEqual(by["Apache"]["fields_per_line"], 3)
        for d in by.values():
            self.assertEqual(d["matched"], d["lines"])
            self.assertEqual(d["fields_correct"], d["fields_total"])
            self.assertEqual(d["lines_all_correct"], d["lines"])
        self.assertEqual(res["apache_format_lines"], 12)

    def test_one_wrong_ground_truth_cell_is_counted_and_named(self):
        rows = list(LINUX_ROWS)
        rows[0] = rows[0][:6] + ("19938",) + rows[0][7:]
        d = e2_formats.score_dataset(self.make_data(linux_rows=rows), "Linux")
        self.assertEqual(d["fields_correct"], d["fields_total"] - 1)
        self.assertEqual(d["lines_all_correct"], 2)
        self.assertEqual(d["wrong_by_field"], {"pid": 1})
        self.assertIn("pid", d["examples"][0])

    def test_a_line_no_format_matches_is_not_counted_as_matched(self):
        raw = LINUX_RAW + ["this is not a syslog line"]
        rows = LINUX_ROWS + [("4", "Jun", "15", "04:06:19", "combo", "x", "", "this is not a syslog line")]
        d = e2_formats.score_dataset(self.make_data(linux_raw=raw, linux_rows=rows), "Linux")
        self.assertEqual((d["lines"], d["matched"], d["lines_all_correct"]), (4, 3, 3))

    def test_line_and_row_counts_must_agree(self):
        with self.assertRaises(e2_formats.DataError):
            e2_formats.score_dataset(self.make_data(linux_rows=LINUX_ROWS[:2]), "Linux")

    def test_missing_files_are_named_and_exit_code_is_2(self):
        with self.assertRaises(e2_formats.DataError) as cm:
            e2_formats.run(self.tmp)
        self.assertIn("Linux_2k.log", str(cm.exception))
        self.assertEqual(e2_formats.main(["--data", str(self.tmp)]), 2)

    def test_only_apache_registered_sends_every_linux_line_to_the_fallback_and_keeps_it(self):
        fb = e2_formats.fallback_check(self.make_data())
        self.assertEqual(fb, {"lines": 3, "events": 3, "fallback": 3, "raw_preserved": 3})

    @unittest.skipUnless((REPO / "loghub" / "Linux_2k.log").is_file(),
                         "Loghub files not downloaded (see experiments/README.md)")
    def test_real_samples_reproduce_the_paper(self):
        res = e2_formats.run(REPO / "loghub")
        for d in res["datasets"]:
            self.assertEqual((d["lines"], d["matched"], d["lines_all_correct"]), (2000, 2000, 2000), d["dataset"])
            self.assertEqual(d["fields_correct"], d["fields_total"], d["dataset"])
        self.assertEqual(res["fallback"], {"lines": 2000, "events": 2000, "fallback": 2000, "raw_preserved": 2000})


if __name__ == "__main__":
    unittest.main()
