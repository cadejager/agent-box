import unittest

from agtbox import discovery


class Discovery(unittest.TestCase):
    def test_finds_all_harnesses_sorted(self):
        harnesses = discovery.discover_harnesses()
        self.assertEqual(list(harnesses), ["bash", "claude", "codex", "opencode", "pi"])

    def test_finds_all_sandboxes_sorted(self):
        self.assertEqual(list(discovery.discover_sandboxes()), ["bwrap", "container", "krun", "podman"])

    def test_classes_registered_from_their_own_module(self):
        # A class is registered only from the module that defines it.
        for name, cls in discovery.discover_harnesses().items():
            self.assertEqual(cls.__module__, f"agtbox.harnesses.{name}")
        for name, cls in discovery.discover_sandboxes().items():
            self.assertEqual(cls.__module__, f"agtbox.sandboxes.{name}")


if __name__ == "__main__":
    unittest.main()
