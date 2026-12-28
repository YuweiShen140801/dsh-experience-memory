import unittest
from experiments.extraction import review_replay as replay
from experiments.extraction.test_review_v1 import reply, response
from experiments.extraction import review_v1


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.job = review_v1.jobs()[8]
        self.rows = response(self.job)

    def valid(self):
        data = dict(tools=[], final=[reply(self.rows)])
        return [r["valid"] for r in replay.inspect_items(data, self.job)]

    def test_user_event_does_not_invalidate_sibling(self):
        self.rows[0]["result_ids"].append("L5.1")
        self.assertEqual(self.valid(), [False, True])

    def test_fold_depends_on_valid_target(self):
        self.rows[0]["result_ids"] = []
        self.rows[1].update(decision="fold", merge_into=1)
        self.assertEqual(self.valid(), [False, False])

    def test_duplicate_id_does_not_displace_sibling(self):
        self.rows.append(self.rows[0])
        self.assertEqual(self.valid(), [False, True])
