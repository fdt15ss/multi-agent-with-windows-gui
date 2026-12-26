import unittest

from magent.policy import initial_visibility
from magent.prompts import FormatError
from magent.store import Options


def not_called():
    raise AssertionError("호출되면 안 된다")


class PolicyTest(unittest.TestCase):
    def test_any_local_option_is_private_without_classifying(self):
        for o in (Options(private=True), Options(files=("a.md",)), Options(dir="/x")):
            self.assertEqual(initial_visibility(o, not_called), "private")

    def test_classifier_decides_otherwise(self):
        self.assertEqual(initial_visibility(Options(), lambda: "public"), "public")

    def test_format_error_is_unsure(self):
        def bad():
            raise FormatError("x")
        self.assertEqual(initial_visibility(Options(), bad), "unsure")
