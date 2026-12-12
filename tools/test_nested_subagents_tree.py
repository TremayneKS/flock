"""Focused regression tests for r246: nested/grandchild (and deeper descendant) subagents appearing
cleanly in the main chat's subagents selector with tree order, nest_level, parent_name, subtree
busy sorting, and ancestor SSE sub_chip bubbling.

Run:
    python -X utf8 tools/test_nested_subagents_tree.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import testhome  # noqa: F401,E402

TMP = tempfile.TemporaryDirectory(prefix="kch-nested-subs-")
os.environ["KCH_HOME"] = TMP.name
os.environ["KCH_PROFILE"] = str(Path(TMP.name) / "profile.json")

from harness import agent, config, store, subagents  # noqa: E402

assert testhome.ok(config.DATA)
config.load()
config.update(lambda c: c.update(endpoints=[{'id':'dummy', 'name':'Demo', 'kind':'openai', 'model':'dummy'}], endpoint='dummy'))


class TestNestedSubagentsTree(unittest.TestCase):
    def setUp(self):
        self.ep = config.get()["endpoints"][0]["id"]
        self.main = store.create(TMP.name, self.ep, title="Main chat")

    def _add_sub(self, parent_id, name, depth, origin="agent"):
        ch = store.create(TMP.name, self.ep, title=f"Subagent: {name}")
        ch.update_meta(sub_of=parent_id, sub_origin=origin, sub_name=name, sub_desc=name, depth=depth)
        subagents._link_child(parent_id, ch.id)
        return ch

    def test_full_descendant_tree_preorder_and_metadata(self):
        c_other = self._add_sub(self.main.id, "Other sibling", depth=1, origin="agent")
        c_flock = self._add_sub(self.main.id, "Design", depth=1, origin="user")
        gc_host = self._add_sub(c_flock.id, "Layout", depth=2, origin="agent")
        gc_test = self._add_sub(c_flock.id, "Review", depth=2, origin="user")
        ggc = self._add_sub(gc_host.id, "Deep verifier", depth=3, origin="agent")

        tree = subagents.children_of(self.main.id)
        ids = [x["id"] for x in tree]
        self.assertEqual(set(ids), {c_other.id, c_flock.id, gc_host.id, gc_test.id, ggc.id})

        by_id = {x["id"]: x for x in tree}
        self.assertEqual(by_id[c_flock.id]["nest_level"], 0)
        self.assertEqual(by_id[c_flock.id]["parent_id"], self.main.id)
        self.assertEqual(by_id[c_flock.id]["parent_name"], "")

        self.assertEqual(by_id[gc_host.id]["nest_level"], 1)
        self.assertEqual(by_id[gc_host.id]["parent_id"], c_flock.id)
        self.assertEqual(by_id[gc_host.id]["parent_name"], "Design")

        self.assertEqual(by_id[ggc.id]["nest_level"], 2)
        self.assertEqual(by_id[ggc.id]["parent_id"], gc_host.id)
        self.assertEqual(by_id[ggc.id]["parent_name"], "Layout")

        # Pre-order: gc_host appears after c_flock and immediately before ggc
        self.assertLess(ids.index(c_flock.id), ids.index(gc_host.id))
        self.assertLess(ids.index(gc_host.id), ids.index(ggc.id))

        # Direct-only mode excludes grandchildren
        direct = subagents.children_of(self.main.id, recursive=False)
        self.assertEqual({x["id"] for x in direct}, {c_other.id, c_flock.id})

        # Viewing child directly shifts nest_level relative to child
        child_tree = subagents.children_of(c_flock.id)
        c_by_id = {x["id"]: x for x in child_tree}
        self.assertEqual(c_by_id[gc_host.id]["nest_level"], 0)
        self.assertEqual(c_by_id[gc_host.id]["parent_name"], "")
        self.assertEqual(c_by_id[ggc.id]["nest_level"], 1)
        self.assertEqual(c_by_id[ggc.id]["parent_name"], "Layout")

    def test_running_grandchild_bubbles_branch_and_notifies_ancestors(self):
        c_idle_new = self._add_sub(self.main.id, "Newer idle sibling", depth=1)
        c_flock = self._add_sub(self.main.id, "Design", depth=1)
        gc_host = self._add_sub(c_flock.id, "Layout", depth=2)

        # Make c_idle_new strictly newer than c_flock
        c_idle_new.update_meta(updated=9_999_999_999.0)

        # When gc_host is busy, the c_flock branch must float to the top ahead of c_idle_new
        with mock.patch.object(agent, "busy", side_effect=lambda cid: cid == gc_host.id):
            tree = subagents.children_of(self.main.id)
        self.assertEqual(tree[0]["id"], c_flock.id)
        self.assertEqual(tree[1]["id"], gc_host.id)
        self.assertTrue(tree[1]["busy"])

        # A grandchild should notify both its immediate parent and the root.
        subagents.children_of(self.main.id)
        subagents.children_of(c_flock.id)
        published = []
        with mock.patch.object(agent.hub, "publish", side_effect=published.append):
            subagents.notify_parent_chip(gc_host.id, status="running")

        chats_notified = {ev["chat"]: ev["chip"] for ev in published if ev.get("type") == "sub_chip"}
        self.assertIn(c_flock.id, chats_notified)
        self.assertIn(self.main.id, chats_notified)
        self.assertEqual(chats_notified[c_flock.id]["nest_level"], 0)
        self.assertEqual(chats_notified[c_flock.id]["parent_name"], "")
        self.assertEqual(chats_notified[self.main.id]["nest_level"], 1)
        self.assertEqual(chats_notified[self.main.id]["parent_name"], "Design")


if __name__ == "__main__":
    unittest.main()
