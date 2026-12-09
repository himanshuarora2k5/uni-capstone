"""The workspace commands end to end: init, record, status, log, contract, enforce, watch, verify."""
import sys
import unittest

from .helpers import REPO, SHOP, TmpCase
from .test_cli import run


def child(*hosts):
    """A real program that contacts each host through the proxy named in HTTPS_PROXY (.example never resolves)."""
    return ("import os,urllib.request as u\n"
            "o=u.build_opener(u.ProxyHandler({'https':os.environ['HTTPS_PROXY']}))\n"
            f"for h in {list(hosts)!r}:\n"
            "    try: o.open('https://'+h+'/',timeout=5)\n"
            "    except OSError: pass\n")


class Workflow(TmpCase):
    def cli(self, *argv):
        return run("-C", self.tmp, *argv)

    def test_the_whole_story(self):
        code, out, _ = self.cli("init", "--application", "shop")
        self.assertEqual(code, 0)
        self.assertIn("initialised", out)

        code, out, _ = self.cli("record", "--", sys.executable, "-c", child("a.shopapp.example", "b.shopapp.example"))
        self.assertEqual(code, 0)
        self.assertIn("2 event(s) added", out)

        code, out, _ = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn("a.shopapp.example:443", out)
        self.assertIn("chain OK", out)
        self.assertIn("contract   none yet", out)
        self.assertIn("last run   record", out)

        code, out, _ = self.cli("log")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().splitlines()), 2)
        self.assertIn("b.shopapp.example:443", out)

        code, out, _ = self.cli("contract", "generate")
        self.assertEqual((code, "2 domains, 0 cloud actions" in out), (0, True))
        self.assertIn("draft", self.cli("contract", "show")[1])
        code, _, err = self.cli("watch")
        self.assertEqual(code, 2)
        self.assertIn("draft", err)

        self.assertEqual(self.cli("contract", "approve", "--by", "Asha")[0], 0)
        code, _, err = self.cli("contract", "approve", "--by", "Bo")
        self.assertEqual(code, 2)
        self.assertIn("already approved", err)
        code, _, err = self.cli("contract", "generate")
        self.assertEqual(code, 2)
        self.assertIn("--force", err)

        code, out, _ = self.cli("enforce", "--", sys.executable, "-c",
                                child("a.shopapp.example", "c.shopapp.example"))
        self.assertEqual(code, 0)
        self.assertIn("enforcing the approved contract", out)
        code, out, _ = self.cli("status")
        self.assertEqual(code, 1)                       # drift is a finding
        self.assertIn("c.shopapp.example", out)
        self.assertIn("1 item(s) outside the contract", out)
        code, out, _ = self.cli("watch")
        self.assertEqual(code, 1)
        self.assertIn("c.shopapp.example", out)
        self.assertIn("blocked", self.cli("log")[1])
        self.assertEqual(self.cli("verify")[0], 0)

    def test_tampering_is_a_finding_and_blocks_contract_drafting(self):
        self.cli("init", "--application", "shop")
        self.cli("record", "--", sys.executable, "-c", child("a.shopapp.example", "b.shopapp.example"))
        chain = self.tmp / ".leastpriv" / "chain.jsonl"
        chain.write_text(chain.read_text(encoding="utf-8").replace("b.shopapp.example", "x.shopapp.example"),
                         encoding="utf-8")
        code, out, _ = self.cli("verify")
        self.assertEqual(code, 1)
        self.assertIn("FAILED at entry 1", out)
        self.assertEqual(self.cli("status")[0], 1)
        code, _, err = self.cli("contract", "generate")
        self.assertEqual(code, 2)
        self.assertIn("fails verification", err)

    def test_enforcing_needs_an_approved_contract(self):
        self.cli("init", "--application", "shop")
        code, _, err = self.cli("enforce", "--", sys.executable, "-c", "pass")
        self.assertEqual(code, 2)
        self.assertIn("APPROVED", err)

    def test_ingest_into_the_workspace_matches_the_walking_skeleton(self):
        self.cli("init", "--application", "shopapp-mini")
        code, out, _ = self.cli("ingest", SHOP / "sandbox_proxy.log", SHOP / "sandbox_cloudtrail.json")
        self.assertEqual(code, 0)
        self.assertIn("workspace 'shopapp-mini'", out)
        self.assertEqual(self.cli("verify")[0], 0)
        code, out, _ = self.cli("contract", "generate")
        self.assertIn("2 domains, 1 cloud actions", out)

    def test_flag_mistakes_are_explained(self):
        code, _, err = self.cli("status")
        self.assertEqual(code, 2)
        self.assertIn("not inside a leastpriv workspace", err)
        self.cli("init", "--application", "shop")
        code, _, err = self.cli("contract", "generate", "--log", self.tmp / "x.jsonl")
        self.assertEqual(code, 2)
        self.assertIn("all of --log, --app and -o", err)
        code, _, err = self.cli("watch", "--log", self.tmp / "x.jsonl")
        self.assertEqual(code, 2)
        code, _, err = self.cli("ingest", SHOP / "sandbox_proxy.log", "--anchor-out", self.tmp / "a")
        self.assertEqual(code, 2)
        code, _, err = self.cli("init", "--application", "shop")
        self.assertEqual(code, 2)
        self.assertIn("already", err)

    def test_init_in_a_subfolder_and_the_anchor_kept_elsewhere(self):
        code, out, _ = self.cli("init", "proj", "--application", "shop", "--anchor-dir", self.tmp / "safe")
        self.assertEqual(code, 0)
        self.assertIn("kept elsewhere", out)
        self.assertTrue((self.tmp / "proj" / ".leastpriv" / "config.json").is_file())
        self.assertTrue((self.tmp / "safe" / "shop.anchor").is_file())
        self.assertEqual(run("-C", self.tmp / "proj", "verify")[0], 0)

    def test_commands_work_from_a_subfolder_like_git(self):
        self.cli("init", "--application", "shop")
        deep = self.tmp / "src" / "deep"
        deep.mkdir(parents=True)
        code, out, _ = run("-C", deep, "status")
        self.assertEqual(code, 0)
        self.assertIn("application: shop", out)

    def test_explicit_file_mode_still_works_inside_a_workspace(self):
        self.cli("init", "--application", "shop")
        log = self.tmp / "other.jsonl"
        self.assertEqual(self.cli("ingest", SHOP / "sandbox_proxy.log", "--log", log)[0], 0)
        self.assertEqual(self.cli("verify", "--log", log)[0], 0)
        self.assertEqual(self.cli("status")[1].count("0 event(s)"), 1)       # the workspace itself is untouched


    def test_the_sample_client_story_from_the_demo_script(self):
        client = str(REPO / "samples" / "demo_client.py")
        self.cli("init", "--application", "shop")
        code, out, _ = self.cli("record", "--", sys.executable, client)
        self.assertEqual(code, 0)
        self.assertIn("3 event(s) added", out)
        self.cli("contract", "generate")
        self.cli("contract", "approve", "--by", "Asha")
        code, out, _ = self.cli("enforce", "--", sys.executable, client, "exfil.example")
        self.assertEqual(code, 0)
        self.assertIn("exfil.example:443", out)
        code, out, _ = self.cli("status")
        self.assertEqual(code, 1)
        self.assertIn("exfil.example", out)
        self.assertIn("blocked", self.cli("log")[1])

if __name__ == "__main__":
    unittest.main()
