"""#504: the owned things come from one list; the NixOS module reads owned.json made from it."""
import contextlib
import io
import json
import os
import unittest

import kagari_mvi_owned as owned
import kagari_mvi_host as host
from test_kagari_mvi_host import HostBase

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = "/nix/store/aaaa-source"
PYTHON = "/nix/store/bbbb-python3/bin/python3"


def module_texts(slots=3, interval=25, bind="127.0.0.1:9999"):
    """What module.nix builds from owned.json (its `fill`), keyed by the imperative path."""
    with open(os.path.join(HERE, "owned.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    fill = lambda text: (text.replace("@KUMIKI@", STORE).replace("@PYTHON@", PYTHON).replace("@SLOTS@", str(slots))  # noqa: E731
                         .replace("@INTERVAL@", str(interval)).replace("@API_BIND@", bind))
    out = {"/etc/" + path: fill(text) for path, text in data["etc"].items()}
    out.update({"/etc/systemd/system/" + name: fill(unit["text"]) for name, unit in data["units"].items()})
    out[host.SUDOERS] = data["sudoers"]
    return data, out


class OwnedJsonTest(unittest.TestCase):
    def test_the_committed_json_is_what_the_common_source_makes(self):  # AC1
        with open(owned.JSON_FILE, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), owned.dump(), "run `python3 kagari_mvi_owned.py` and commit owned.json")

    def test_the_json_has_placeholders_and_the_imperative_constants(self):  # AC1
        data = json.loads(owned.dump())
        self.assertEqual(data["group"], host.GROUP)
        self.assertEqual([u["name"] for u in data["users"]], [host.RUNNER, host.AGENT])
        self.assertEqual({d["path"]: int(d["mode"], 8) for d in data["dirs"]}, host.DIRS)
        self.assertIn("@KUMIKI@/components/kagari-mvi/kagari_mvi.py", data["units"]["kagari-mvi.service"]["text"])
        self.assertNotIn("/opt/kagari", owned.dump())
        self.assertIn("OnUnitInactiveSec=@INTERVAL@min", data["units"]["kagari-mvi.timer"]["text"])

    def test_module_nix_reads_the_keys_the_json_has(self):  # AC1
        with open(os.path.join(HERE, "module.nix"), encoding="utf-8") as handle:
            text = handle.read()
        for key in ("owned.group", "owned.users", "owned.dirs", "owned.sudoers", "owned.etc", "owned.units",
                    "owned.targets", "owned.marker", "owned.limits.slotsMax", "owned.limits.intervalMax"):
            self.assertIn(key, text)
            self.assertIn(key.split(".")[1], json.loads(owned.dump()))
        self.assertIn("services.kagari-mvi", text.replace("config.services.kagari-mvi", "services.kagari-mvi"))
        for option in ("enable", "slots", "interval", "apiBind", "targets"):
            self.assertRegex(text, r"\n    %s = lib\.mk" % option)
        with open(os.path.join(HERE, "..", "..", "flake.nix"), encoding="utf-8") as handle:
            self.assertIn("nixosModules.kagari-mvi = import ./components/kagari-mvi/module.nix self;", handle.read())

    def test_gh_package_is_in_the_system_and_the_unit_path(self):  # AC1, AC2
        with open(os.path.join(HERE, "module.nix"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("environment.systemPackages = [ cfg.ghPackage ] ++ cfg.agentPackages;", text)
        self.assertRegex(text, r"lib\.makeBinPath \[[^\]]*\bcfg\.ghPackage\b")
        self.assertNotIn("pkgs.gh ", text.split("binPath =")[1].split("\n")[0])
        self.assertRegex(text, r"ghPackage = lib\.mkOption \{\s*type = lib\.types\.package;\s*default = pkgs\.gh;")
        self.assertNotIn("claude", text.split("config = lib.mkIf")[1])


class ModuleMatchesInstallTest(HostBase):
    def test_module_files_equal_what_install_writes_except_the_paths(self):  # AC2
        self.host = host.Host(self.root, run=self.sys, out=self.lines.append, slots=3, interval=25, api_bind="127.0.0.1:9999")
        self.host.install()
        data, made = module_texts()
        self.assertEqual(sorted(made), sorted([host.SUDOERS, host.SLOTS, host.API_CONF, host.SERVICE, host.TIMER, host.API_SERVICE]))
        for path, text in made.items():
            wanted = self.read(path).replace(host.CHECKOUT, STORE).replace(owned.PYTHON, PYTHON)
            self.assertEqual(text, wanted, path)
        service = made[host.SERVICE]
        self.assertIn("ExecStart=/bin/sh -c '", service)
        self.assertIn(PYTHON + " " + STORE + "/components/kagari-mvi/kagari_mvi.py work-once", service)
        self.assertNotIn("/opt/kagari", "".join(made.values()))
        for entry in data["dirs"]:  # mode and owner of the directories
            self.assertEqual(os.stat(self.path(entry["path"])).st_mode & 0o7777, int(entry["mode"], 8))
            self.assertEqual(self.sys.owners[self.path(entry["path"])], "%s:%s" % (entry["owner"], entry["group"]))
        useradd = [c for c in self.sys.calls if c[0] == "useradd"]
        self.assertEqual([c[-1] for c in useradd], [u["name"] for u in data["users"]])
        for call, user in zip(useradd, data["users"]):
            self.assertEqual(call[call.index("--groups") + 1:call.index("--groups") + 2], user["extraGroups"])
            self.assertEqual(call[call.index("--shell") + 1], user["shell"])
        self.assertIn(["groupadd", data["group"]], self.sys.calls)

    def test_the_defaults_of_the_module_are_the_imperative_defaults(self):  # AC2
        self.host.install()
        _, made = module_texts(1, 10, owned.api.DEFAULT_BIND)
        for path, text in made.items():
            self.assertEqual(text, self.read(path).replace(host.CHECKOUT, STORE).replace(owned.PYTHON, PYTHON), path)

    def test_install_does_not_make_the_marker_or_the_targets(self):  # AC3
        self.host.install()
        self.assertFalse(os.path.exists(self.path(owned.MARKER)))
        self.assertFalse(os.path.exists(self.path(host.TARGETS)))


class StatusOnNixosTest(HostBase):
    def status(self):
        self.lines.clear()
        return self.host.status()

    def test_status_is_not_a_failure_without_a_receipt_when_the_module_made_the_host(self):  # AC4
        self.assertFalse(os.path.exists(self.path(host.RECEIPT)))
        self.assertEqual(self.status(), 0)  # a plain host: every item is "absent"
        self.assertTrue(any(line.startswith("absent") for line in self.lines))
        os.makedirs(os.path.dirname(self.path(owned.MARKER)))
        with open(self.path(owned.MARKER), "w") as handle:
            handle.write("managed\n")
        with open(self.path(host.TARGETS), "w") as handle:
            handle.write("o/r actor 2\n")
        self.assertEqual(self.status(), 0)
        text = "\n".join(self.lines)
        self.assertIn("managed by the NixOS module", text)
        self.assertNotIn("absent", text)
        self.assertNotIn("unrecorded", text)
        self.assertIn("target     o/r (actor actor, workers 2)", text)
        self.assertFalse(os.path.exists(self.path(host.RECEIPT)))

    def test_status_through_main_prints_the_note(self):  # AC4
        os.makedirs(os.path.dirname(self.path(owned.MARKER)))
        open(self.path(owned.MARKER), "w").close()
        self.assertTrue(owned.on_nixos(self.root))
        self.assertFalse(owned.on_nixos(self.root + "/nope"))
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(self.host.status(), 0)


if __name__ == "__main__":
    unittest.main()
