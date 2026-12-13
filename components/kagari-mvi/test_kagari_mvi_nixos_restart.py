"""#662: a NixOS switch must not stop a running cycle; the agent's login shell gets python3."""
import json
import os
import re
import unittest

import kagari_mvi_host as host
import kagari_mvi_owned as owned
from test_kagari_mvi_host import HostBase

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "X-RestartIfChanged=false"


def module_text():
    with open(os.path.join(HERE, "module.nix"), encoding="utf-8") as handle:
        return handle.read()


def module_unit(name, data):
    """Python copy of module.nix's keepRunning: the cycle service gets the key after [Unit]."""
    text = data[name]["text"]
    if name == "kagari-mvi.service":
        text = text.replace("[Unit]\n", "[Unit]\n" + KEY + "\n")
    return text


class RestartIfChangedTest(unittest.TestCase):
    def test_module_adds_the_key_to_the_cycle_service_only(self):  # AC1
        text = module_text()
        self.assertIn('[ "[Unit]\\n" ] [ "[Unit]\\n' + KEY + '\\n" ]', text)
        self.assertEqual(text.count(KEY), 2)  # the comment and the one replacement
        self.assertRegex(text, r'if name == "kagari-mvi\.service" then keepRunning \(withPath')
        self.assertNotIn("kagari-mvi.timer", text)
        self.assertNotIn("kagari-mvi-api.service", text)

    def test_only_the_service_has_the_key_in_the_module_units(self):  # AC1
        with open(os.path.join(HERE, "owned.json"), encoding="utf-8") as handle:
            data = json.load(handle)["units"]
        self.assertEqual(sorted(data), ["kagari-mvi-api.service", "kagari-mvi.service", "kagari-mvi.timer"])
        for name in data:
            made = module_unit(name, data)
            self.assertEqual(KEY in made, name == "kagari-mvi.service", name)
            self.assertEqual(made.count("[Unit]\n"), 1, name)

    def test_owned_json_and_the_common_source_do_not_have_the_key(self):  # AC2
        self.assertNotIn("RestartIfChanged", owned.dump())
        with open(os.path.join(HERE, "kagari_mvi_owned.py"), encoding="utf-8") as handle:
            self.assertNotIn("RestartIfChanged", handle.read())


class ImperativeUnitTest(HostBase):
    def test_install_writes_the_service_without_the_key(self):  # AC2
        self.host.install()
        service = self.read(host.SERVICE)
        self.assertNotIn("RestartIfChanged", service)
        self.assertTrue(service.startswith("[Unit]\nDescription=KAGARI MVI: work-once"))
        self.assertNotIn("RestartIfChanged", self.read(host.TIMER) + self.read(host.API_SERVICE))


class AgentPackagesTest(unittest.TestCase):
    def test_agent_packages_default_to_python3_and_go_to_the_system(self):  # AC3
        text = module_text()
        self.assertIn("environment.systemPackages = [ cfg.ghPackage ] ++ cfg.agentPackages;", text)
        self.assertRegex(text, r"agentPackages = lib\.mkOption \{\s*type = lib\.types\.listOf lib\.types\.package;\s*default = \[ pkgs\.python3 \];")
        self.assertTrue(re.search(r"makeBinPath \[[^\]]*pkgs\.python3", text))


if __name__ == "__main__":
    unittest.main()
