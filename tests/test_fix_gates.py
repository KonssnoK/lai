"""A follow-up of a failed job may not loosen or drop the asserts that caught the failure."""
from unittest import TestCase

import agent


class FixGateTests(TestCase):
    def test_lowered_or_deleted_asserts_are_found(self):
        before="x=1\n    assert changed >= 2000, 'paste bug'\nassert ok\n"
        self.assertEqual(agent.removed_asserts(before,before.replace('2000','500')),["assert changed >= 2000, 'paste bug'"])
        self.assertEqual(agent.removed_asserts(before,"x=1\n"),["assert changed >= 2000, 'paste bug'",'assert ok'])
        self.assertEqual(agent.removed_asserts(before,before.replace('x=1','x=2')),[])
        self.assertEqual(agent.removed_asserts(before,before+'assert more\n'),[])  # adding gates is fine
