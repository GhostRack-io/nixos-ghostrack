"""Fixture checks for the public status files."""
from contextlib import ExitStack
import errno
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "machines" / "test-app"))
import render  # noqa: E402


CURRENT = "/nix/store/" + "a" * 32 + "-nixos-system-test-app-26.11.20261202.113c616"
BOOTED = "/nix/store/" + "c" * 32 + "-nixos-system-test-app-26.11.20261129.113c616"
OTHER_PATHS = {
    f"/nix/store/{index:032d}-fixture-path-{index}-{'long-name-' * 8}package": {"narSize": index * 1024}
    for index in range(1, 13)
}
PATHS = {CURRENT: {"narSize": 4 * 1024**2}, **OTHER_PATHS}
GUEST_NETWORK = {
    "version": 1,
    "public_ipv4": "203.0.113.7",
    "address": "shared",
    "port_slice": {
        "incoming": [
            {"public_port": 20000, "guest_port": 22},
            {"public_port": 20001, "guest_port": 80},
        ],
        "outgoing": {"first_port": 30000, "ports": 100},
    },
    "ignored": "https://example.invalid/?token=metadata-secret",
}


def fake_run(*args):
    return {
        f"{CURRENT}/sw/bin/nixos-version --json": json.dumps({
            "nixosVersion": "26.11.20261202.113c616",
            "nixpkgsRevision": "113c61690ba6e41a3ad5d24e97c0e34f87667543",
            "configurationRevision": "e62c702fc577338e1d5a866ff554195cb35bdd1c2",
        }),
        "uname -r": "6.18.2",
        "ip -j -4 addr": json.dumps([
            {"addr_info": [{"local": "127.0.0.1"}]},
            {"addr_info": [{"local": "10.8.12.34"}, {"local": "192.0.2.25"}]},
        ]),
        "readlink -e /run/current-system": CURRENT,
        "readlink -e /run/booted-system": BOOTED,
        "nix --version": "nix (Nix) 2.34.7",
        f"nix --extra-experimental-features nix-command path-info --recursive --json {CURRENT}": json.dumps(PATHS),
        f"nix-store --query --deriver {CURRENT}": "unknown-deriver",
        "nix --extra-experimental-features nix-command config show": (
            "substituters = https://cache.nixos.org/ "
            "https://test-user:user-info-secret@cache.example.org/nix?token=query-secret#fragment-secret "
            "https://[2001:db8::1]/nix file:///local-cache https:malformed-user-info-secret\n"
            "trusted-public-keys = cache.nixos.org-1:key-one-secret cache.example.org-1:key-two-secret\n"
            "access-tokens = github.com=access-token-secret\n"
        ),
        "systemctl show ghostrack-deploy.service --property=ActiveState,SubState,StateChangeTimestamp": (
            "ActiveState=active\nSubState=running\nStateChangeTimestamp=Wed 2026-12-02 12:34:56 UTC"
        ),
    }[" ".join(args)]


def get_fixture(failed=False):
    def failed_source(*args):
        raise TimeoutError("fixture source failed")

    def failed_command(*args):
        raise subprocess.TimeoutExpired(args, render.TIMEOUT)

    def read_file(path):
        return {
            Path("/proc/uptime"): "273600.0 123456.0\n",
            Path("/proc/meminfo"): "MemTotal: 4194304 kB\nMemAvailable: 3670016 kB\n",
        }[path]

    with TemporaryDirectory() as temporary, ExitStack() as stack:
        profiles = Path(temporary) / "profiles"
        if not failed:
            profiles.mkdir()
            for number in range(1, 23):
                target = CURRENT if number in {21, 22} else BOOTED
                link = profiles / f"system-{number}-link"
                link.symlink_to(target)
                os.utime(link, (1796214896, 1796214896), follow_symlinks=False)
            (profiles / "system").symlink_to("system-21-link")
            stack.enter_context(patch.object(Path, "resolve", lambda path, strict: Path(os.readlink(path))))
        stack.enter_context(patch.object(Path, "read_text", failed_source if failed else read_file))
        stack.enter_context(patch.object(render.socket, "gethostname", side_effect=failed_source if failed else None,
                                        return_value="nix-test-app"))
        stack.enter_context(patch.object(render.os, "cpu_count", return_value=None if failed else 4))
        stack.enter_context(patch.object(render.os, "statvfs", side_effect=failed_source if failed else None,
                                        return_value=os.statvfs_result((4096, 4096, 4194304, 3145728, 3145728,
                                                                       0, 0, 0, 0, 255))))
        return render.collect(
            run=failed_command if failed else fake_run,
            guest_network=failed_source if failed else lambda: GUEST_NETWORK,
            profile_dir=profiles,
        )


class TestRender(unittest.TestCase):
    def test_normal_render(self):
        data = get_fixture()
        container = data["container"]
        self.assertEqual(container["addresses"], ["10.8.12.34", "192.0.2.25"])
        self.assertEqual(container["public_address"], "203.0.113.7")
        self.assertEqual(container["ports"]["outgoing"], {"first_port": 30000, "last_port": 30099})
        self.assertRegex(container["rendered"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        nix = data["nix"]
        self.assertEqual(nix["current_system"], CURRENT)
        self.assertEqual(nix["booted_system"], {"store_path": BOOTED, "differs": True})
        self.assertEqual(nix["deriver"], "unknown")
        self.assertEqual(nix["deploy_agent"]["sub_state"], "running")
        self.assertEqual(nix["closure"], {
            "path_count": len(PATHS),
            "nar_size": sum(info["narSize"] for info in PATHS.values()),
        })
        self.assertEqual(len(nix["largest_paths"]), 10)
        self.assertEqual(nix["largest_paths"][0]["store_path"], CURRENT)
        self.assertEqual(nix["largest_paths"][1]["nar_size"], 12 * 1024)
        self.assertEqual([row["number"] for row in nix["generations"]], list(range(22, 2, -1)))
        self.assertEqual([row["number"] for row in nix["generations"] if row["current"]], [21])

        with TemporaryDirectory() as directory:
            directory = Path(directory)
            render.write_state(directory, data)
            # A second render replaces both files and preserves the nginx-readable mode.
            render.write_state(directory, data)
            self.assertEqual(sorted(path.name for path in directory.iterdir()), ["index.html", "nix.json"])
            self.assertEqual(json.loads((directory / "nix.json").read_text()), data)
            self.assertEqual((directory / "nix.json").stat().st_mode & 0o777, 0o644)
            page = (directory / "index.html").read_text()
        for value in ("3\xa0d 4\xa0h", "0.5\xa0GiB / 4.0\xa0GiB", "4.0\xa0GiB / 16.0\xa0GiB",
                      "20000→22, 20001→80, outgoing 30000–30099", "differs", "current"):
            self.assertIn(value, page)
        self.assertIn("<title>GhostRack NixOS test app</title>", page)

    def test_every_source_failing(self):
        data = get_fixture(failed=True)
        expected_container = dict.fromkeys(render.CONTAINER_LABELS, render.UNAVAILABLE)
        expected_container["rendered"] = data["container"]["rendered"]
        self.assertEqual(data["container"], expected_container)
        expected_nix = dict.fromkeys(render.NIX_LABELS, render.UNAVAILABLE)
        expected_nix["versions"] = dict.fromkeys(render.VERSION_LABELS, render.UNAVAILABLE)
        self.assertEqual(data["nix"], expected_nix)
        self.assertEqual(render.page(data).count(">unavailable<"), 23)

    def test_generation_reads_use_one_system_during_deploy(self):
        live_system = CURRENT

        def switch_system():
            nonlocal live_system
            live_system = BOOTED
            return GUEST_NETWORK

        def run(*args):
            if args == ("readlink", "-e", render.SYSTEM):
                return live_system
            args = tuple(arg.replace(render.SYSTEM, live_system) for arg in args)
            if args[0] == f"{BOOTED}/sw/bin/nixos-version":
                return '{"nixosVersion":"new version","configurationRevision":"new revision"}'
            if args[-1] == BOOTED:
                return json.dumps({BOOTED: {"narSize": 1}}) if args[0] == "nix" else BOOTED + ".drv"
            return fake_run(*args)

        commands = Mock(side_effect=run)
        with TemporaryDirectory() as profiles:
            data = render.collect(commands, switch_system, Path(profiles))
        self.assertEqual(live_system, BOOTED)
        calls = [call.args for call in commands.call_args_list]
        self.assertEqual(calls.count(("readlink", "-e", render.SYSTEM)), 1)
        self.assertEqual(data["container"]["nixos"], "26.11.20261202.113c616")
        nix = data["nix"]
        self.assertEqual(nix["current_system"], CURRENT)
        self.assertEqual(nix["versions"]["configuration_revision"], "e62c702fc577338e1d5a866ff554195cb35bdd1c2")
        self.assertEqual(nix["closure"]["path_count"], len(PATHS))
        self.assertEqual(nix["largest_paths"][0]["store_path"], CURRENT)
        self.assertEqual(nix["deriver"], "unknown")

    def test_missing_current_system_skips_dependent_commands(self):
        def run(*args):
            if args == ("readlink", "-e", render.SYSTEM):
                raise FileNotFoundError(render.SYSTEM)
            self.assertFalse(args[0].endswith("/nixos-version") or "path-info" in args or "--deriver" in args)
            return fake_run(*args)

        with TemporaryDirectory() as profiles:
            data = render.collect(run, lambda: GUEST_NETWORK, Path(profiles))
        self.assertEqual(data["container"]["nixos"], render.UNAVAILABLE)
        for key in ("current_system", "closure", "largest_paths", "deriver"):
            self.assertEqual(data["nix"][key], render.UNAVAILABLE)
        self.assertEqual(data["nix"]["versions"]["nix"], "nix (Nix) 2.34.7")

    def test_failed_json_staging_keeps_previous_snapshot(self):
        write_text = Path.write_text

        def fill_disk(path, content, **options):
            if path.name == "nix.json":
                write_text(path, content[:10], **options)
                raise OSError(errno.ENOSPC, "fixture disk full")
            return write_text(path, content, **options)

        data = get_fixture()
        with TemporaryDirectory() as state:
            directory = Path(state)
            render.write_state(directory, data)
            previous = {path.name: path.read_bytes() for path in directory.iterdir()}
            data["container"]["host_name"] = "new-host-name"
            with patch.object(Path, "write_text", autospec=True, side_effect=fill_disk):
                with self.assertRaises(OSError) as failure:
                    render.write_state(directory, data)
            self.assertEqual(failure.exception.errno, errno.ENOSPC)
            self.assertEqual({path.name: path.read_bytes() for path in directory.iterdir()}, previous)
            render.write_state(directory, data)
            self.assertEqual(json.loads((directory / "nix.json").read_text()), data)
            self.assertIn("new-host-name", (directory / "index.html").read_text())

    def test_empty_revision_and_dedicated_ports(self):
        def no_revision(*args):
            if args[0].endswith("/nixos-version"):
                return '{"nixosVersion":"26.11","nixpkgsRevision":null}'
            return fake_run(*args)

        with TemporaryDirectory() as profiles:
            data = render.collect(no_revision, lambda: {
                "public_ipv4": "203.0.113.8",
                "address": "dedicated",
                "reserved_ports": {"udp": [51820]},
            }, Path(profiles))
        self.assertEqual(data["nix"]["versions"]["configuration_revision"], "none")
        self.assertEqual(data["nix"]["versions"]["nixpkgs_revision"], "none")
        self.assertEqual(data["container"]["ports"], {"reserved": {"tcp": [], "udp": [51820]}})
        self.assertIn("reserved UDP 51820", render.page(data))

    def test_sensitive_values_are_dropped(self):
        with patch.dict(os.environ, {"FIXTURE_SECRET": "environment-value-secret"}):
            data = get_fixture()

        self.assertEqual(data["nix"]["substituters"], [
            "https://cache.nixos.org/", "https://cache.example.org/nix",
            "https://[2001:db8::1]/nix", "file:///local-cache",
        ])
        self.assertEqual(data["nix"]["trusted_keys"], ["cache.nixos.org-1", "cache.example.org-1"])
        for output in (render.page(data), json.dumps(data)):
            for value in ("test-user", "user-info-secret", "query-secret", "fragment-secret",
                          "malformed-user-info-secret", "key-one-secret", "key-two-secret",
                          "access-token-secret", "metadata-secret", "environment-value-secret"):
                self.assertNotIn(value, output)

    def test_only_public_files_are_read(self):
        with TemporaryDirectory() as profiles, patch.object(
            Path, "read_text", autospec=True, side_effect=FileNotFoundError,
        ) as read_text:
            data = render.collect(fake_run, lambda: GUEST_NETWORK, Path(profiles))
        self.assertEqual({call.args[0] for call in read_text.call_args_list},
                         {Path("/proc/meminfo"), Path("/proc/uptime")})
        for output in (render.page(data), json.dumps(data)):
            self.assertNotIn("/var/lib/ghostrack-deploy", output)
            self.assertNotIn("/run/ghostrack", output)

    def test_html_escapes_every_text_value(self):
        marker = "<script>&\"'</script>"
        data = get_fixture()
        container, nix = data["container"], data["nix"]
        for key in ("host_name", "nixos", "kernel", "public_address", "rendered"):
            container[key] = marker
        container["addresses"] = [marker]
        for key in ("current_system", "deriver"):
            nix[key] = marker
        nix["booted_system"]["store_path"] = marker
        nix["generations"] = [{"date": marker, "number": marker, "store_path": marker, "current": False}]
        nix["versions"] = dict.fromkeys(render.VERSION_LABELS, marker)
        nix["largest_paths"] = [{"store_path": marker, "nar_size": 0}]
        for key in ("substituters", "trusted_keys"):
            nix[key] = [marker]
        nix["deploy_agent"] = dict.fromkeys(nix["deploy_agent"], marker)

        page = render.page(data)
        self.assertNotIn(marker, page)
        self.assertEqual(page.count("&lt;script&gt;&amp;&quot;&#x27;&lt;/script&gt;"), 24)

    def test_supported_closure_formats(self):
        legacy = [{"path": path, **values} for path, values in PATHS.items()]
        self.assertEqual(render.closure(lambda *args: json.dumps(legacy), CURRENT), render.closure(fake_run, CURRENT))
