"""Write the test container's public HTML and JSON status files."""
import datetime as dt
from html import escape
from http.client import HTTPException
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit, urlunsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler


TIMEOUT = 5
UNAVAILABLE = "unavailable"
STATE = Path("/var/lib/nix-test-app")
PROFILES = Path("/nix/var/nix/profiles")
SYSTEM = "/run/current-system"
NETWORK_URL = "http://169.254.169.42/v1/network"
CONTAINER_LABELS = {
    "host_name": "Host name",
    "nixos": "NixOS",
    "kernel": "Kernel",
    "up": "Up",
    "vcpu": "vCPU",
    "memory": "Memory",
    "disk": "Disk",
    "addresses": "Addresses",
    "public_address": "Public address",
    "ports": "Ports",
    "rendered": "Rendered",
}
NIX_LABELS = {
    "current_system": "Current system",
    "booted_system": "Booted system",
    "generations": "Generations",
    "versions": "Versions",
    "closure": "Closure",
    "largest_paths": "Largest paths",
    "deriver": "Deriver",
    "substituters": "Substituters",
    "trusted_keys": "Trusted keys",
    "deploy_agent": "Deploy agent",
}
VERSION_LABELS = {
    "nixos": "NixOS",
    "nixpkgs_revision": "nixpkgs revision",
    "configuration_revision": "Configuration revision",
    "nix": "Nix",
}


def command(*args):
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=TIMEOUT,
    ).stdout.strip()


def read(source, *args):
    """Keep a failed or malformed source local to its own fields."""
    try:
        return source(*args)
    except (OSError, subprocess.SubprocessError, HTTPException, ValueError,
            KeyError, IndexError, TypeError, AttributeError, OverflowError):
        return UNAVAILABLE


def timestamp(seconds=None):
    date = dt.datetime.now(dt.UTC) if seconds is None else dt.datetime.fromtimestamp(seconds, dt.UTC)
    return date.isoformat(timespec="seconds").replace("+00:00", "Z")


def memory():
    fields = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        name, _, value = line.partition(":")
        if name in {"MemTotal", "MemAvailable"}:
            fields[name] = int(value.split()[0]) * 1024
    return {"used_bytes": fields["MemTotal"] - fields["MemAvailable"], "total_bytes": fields["MemTotal"]}


def disk():
    stats = os.statvfs("/")
    return {
        "used_bytes": (stats.f_blocks - stats.f_bfree) * stats.f_frsize,
        "total_bytes": stats.f_blocks * stats.f_frsize,
    }


def addresses(run):
    interfaces = json.loads(run("ip", "-j", "-4", "addr"))
    return [
        str(address)
        for interface in interfaces
        for info in interface["addr_info"]
        if not (address := IPv4Address(info["local"])).is_loopback
    ]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def time_out(_signum, _frame):
    raise TimeoutError("Guest network info timed out")


def network():
    opener = build_opener(ProxyHandler({}), NoRedirect())
    # Socket timeouts cover each I/O operation. The alarm caps the whole read.
    previous = signal.signal(signal.SIGALRM, time_out)
    signal.setitimer(signal.ITIMER_REAL, TIMEOUT)
    try:
        with opener.open(NETWORK_URL, timeout=TIMEOUT) as response:
            payload = response.read(65537)
        if len(payload) > 65536:
            raise ValueError("Guest network info too large")
        return json.loads(payload)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def checked_port(value):
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError("Invalid port")
    return value


def ports(network_info):
    if network_info["address"] == "shared":
        port_slice = network_info["port_slice"]
        outgoing = port_slice["outgoing"]
        first = checked_port(outgoing["first_port"])
        count = checked_port(outgoing["ports"])
        return {
            "incoming": [
                {
                    "public_port": checked_port(mapping["public_port"]),
                    "guest_port": checked_port(mapping["guest_port"]),
                }
                for mapping in port_slice["incoming"]
            ],
            "outgoing": {"first_port": first, "last_port": checked_port(first + count - 1)},
        }
    if network_info["address"] == "dedicated":
        reserved = network_info.get("reserved_ports") or {}
        return {
            "reserved": {
                protocol: [checked_port(value) for value in reserved.get(protocol, [])]
                for protocol in ("tcp", "udp")
            },
        }
    return UNAVAILABLE


def generations(profile_dir, current_system):
    # The profile link distinguishes two generations that share a store path.
    selected = read(lambda: Path(os.readlink(profile_dir / "system")).name)
    entries = []
    for link in profile_dir.iterdir():
        match = re.fullmatch(r"system-(\d+)-link", link.name)
        if match and link.is_symlink():
            try:
                date = timestamp(link.lstat().st_mtime)
                path = str(link.resolve(strict=True))
            except FileNotFoundError:
                # Nix may delete a generation while diagnostics are collected.
                continue
            entries.append((int(match[1]), date, path, link.name))
    entries.sort(reverse=True)
    active = next(
        (name for _, _, path, name in entries if name == selected and path == current_system),
        None,
    )
    if active is None:
        active = next((name for _, _, path, name in entries if path == current_system), None)
    return [
        {"number": number, "date": date, "store_path": path, "current": name == active}
        for number, date, path, name in entries[:20]
    ]


def closure(run, system_path):
    paths = json.loads(run(
        "nix", "--extra-experimental-features", "nix-command",
        "path-info", "--recursive", "--json", system_path,
    ))
    if isinstance(paths, list):
        paths = {info["path"]: info for info in paths}
    sizes = []
    for path, info in paths.items():
        size = info["narSize"]
        if type(size) is not int or size < 0:
            raise ValueError("Invalid NAR size")
        sizes.append((path, size))
    sizes.sort(key=lambda pair: (-pair[1], pair[0]))
    return (
        {"path_count": len(sizes), "nar_size": sum(size for _, size in sizes)},
        [{"store_path": path, "nar_size": size} for path, size in sizes[:10]],
    )


def public_url(value):
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if not parts.scheme or (parts.scheme != "file" and not host):
            return None
        if host and ":" in host:
            host = f"[{host}]"
        return urlunsplit((parts.scheme, host or "", parts.path, "", ""))
    except ValueError:
        return None


def settings(run):
    output = run("nix", "--extra-experimental-features", "nix-command", "config", "show")
    fields = dict(config_properties(output))
    substituters = trusted_keys = UNAVAILABLE
    if "substituters" in fields:
        substituters = [
            url for value in fields["substituters"].split() if (url := public_url(value))
        ]
    if "trusted-public-keys" in fields:
        trusted_keys = [entry.split(":", 1)[0] for entry in fields["trusted-public-keys"].split() if ":" in entry]
    return substituters, trusted_keys


def config_properties(output):
    for line in output.splitlines():
        name, separator, value = line.partition("=")
        if separator:
            yield name.strip(), value.strip()


def deploy_agent(run):
    output = run(
        "systemctl", "show", "ghostrack-deploy.service",
        "--property=ActiveState,SubState,StateChangeTimestamp",
    )
    fields = dict(config_properties(output))
    return {
        "active_state": fields["ActiveState"] or UNAVAILABLE,
        "sub_state": fields["SubState"] or UNAVAILABLE,
        "state_change_timestamp": fields["StateChangeTimestamp"] or UNAVAILABLE,
    }


def deriver(run, system_path):
    path = run("nix-store", "--query", "--deriver", system_path)
    return "unknown" if path == "unknown-deriver" else path


def collect(run=command, guest_network=network, profile_dir=PROFILES):
    # A deploy can switch the live link while this render is collecting facts.
    current_system = read(run, "readlink", "-e", SYSTEM)
    booted_path = read(run, "readlink", "-e", "/run/booted-system")
    booted_system = UNAVAILABLE if booted_path == UNAVAILABLE else {
        "store_path": booted_path,
        "differs": current_system != UNAVAILABLE and booted_path != current_system,
    }
    network_info = read(guest_network)
    public_address = read(lambda: str(IPv4Address(network_info["public_ipv4"])))
    os_version = closure_result = system_deriver = UNAVAILABLE
    if current_system != UNAVAILABLE:
        os_version = read(lambda: json.loads(run(f"{current_system}/sw/bin/nixos-version", "--json")))
        closure_result = read(closure, run, current_system)
        system_deriver = read(deriver, run, current_system)
    nixos = read(lambda: os_version["nixosVersion"])
    closure_summary, largest = (UNAVAILABLE, UNAVAILABLE) if closure_result == UNAVAILABLE else closure_result
    settings_result = read(settings, run)
    substituters, trusted_keys = (UNAVAILABLE, UNAVAILABLE) if settings_result == UNAVAILABLE else settings_result

    return {
        "container": {
            "host_name": read(socket.gethostname),
            "nixos": nixos,
            "kernel": read(run, "uname", "-r"),
            "up": read(lambda: int(float(Path("/proc/uptime").read_text().split()[0]))),
            "vcpu": os.cpu_count() or UNAVAILABLE,
            "memory": read(memory),
            "disk": read(disk),
            "addresses": read(addresses, run),
            "public_address": public_address,
            "ports": read(ports, network_info),
            "rendered": timestamp(),
        },
        "nix": {
            "current_system": current_system,
            "booted_system": booted_system,
            "generations": read(generations, profile_dir, current_system),
            "versions": {
                "nixos": nixos,
                "nixpkgs_revision": read(lambda: os_version.get("nixpkgsRevision") or "none"),
                "configuration_revision": read(lambda: os_version.get("configurationRevision") or "none"),
                "nix": read(run, "nix", "--version"),
            },
            "closure": closure_summary,
            "largest_paths": largest,
            "deriver": system_deriver,
            "substituters": substituters,
            "trusted_keys": trusted_keys,
            "deploy_agent": read(deploy_agent, run),
        },
    }


def plain(value):
    return escape(str(value))


def code(value, *, store_path=False):
    attrs = ' class="store-path"' if store_path else ""
    return f"<code{attrs}>{plain(value)}</code>"


def byte_size(size):
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    for unit in units[:-1]:
        if size < 1024:
            digits = 0 if unit == "B" else 1
            return f"{size:.{digits}f}\N{NO-BREAK SPACE}{unit}"
        size /= 1024
    return f"{size:.1f}\N{NO-BREAK SPACE}{units[-1]}"


def capacity(amount):
    total = amount["total_bytes"]
    unit, divisor = ("GiB", 1024**3) if total >= 1024**3 else ("MiB", 1024**2)
    return " / ".join(f"{amount[key] / divisor:.1f}\N{NO-BREAK SPACE}{unit}" for key in ("used_bytes", "total_bytes"))


def uptime(seconds):
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    if days:
        return f"{days}\N{NO-BREAK SPACE}d {hours}\N{NO-BREAK SPACE}h"
    if hours:
        return f"{hours}\N{NO-BREAK SPACE}h {remainder // 60}\N{NO-BREAK SPACE}min"
    if remainder >= 60:
        return f"{remainder // 60}\N{NO-BREAK SPACE}min"
    return f"{remainder}\N{NO-BREAK SPACE}s"


def port_text(value):
    if "reserved" in value:
        reserved = ", ".join(
            f"{protocol.upper()} {', '.join(map(str, values))}"
            for protocol, values in value["reserved"].items() if values
        )
        return f"reserved {reserved}" if reserved else "All"
    outgoing = value["outgoing"]
    forwards = [f'{pair["public_port"]}→{pair["guest_port"]}' for pair in value["incoming"]]
    outgoing_range = f'{outgoing["first_port"]}–{outgoing["last_port"]}'
    return ", ".join([*forwards, f"outgoing {outgoing_range}"])


def table(label, columns, rows):
    heads = "".join(
        f'<th scope="col" role="columnheader" class="{kind}">{plain(name)}</th>' for name, kind in columns
    )
    body = "".join(
        '<tr role="row">' + "".join(
            f'<td role="cell" class="{kind}">{cell}</td>' for (_, kind), cell in zip(columns, row)
        ) + "</tr>"
        for row in rows
    )
    return (
        f'<table role="table" aria-label="{plain(label)}">'
        f'<thead role="rowgroup"><tr role="row">{heads}</tr></thead>'
        f'<tbody role="rowgroup">{body}</tbody></table>'
    )


def list_text(items, format_item=plain):
    return "<br>".join(map(format_item, items)) if items else "none"


def date_text(value):
    date, separator, time = str(value).partition("T")
    return f'<time datetime="{plain(value)}">{plain(date + separator)}<wbr>{plain(time)}</time>'


def container_value(key, value):
    if key in {"memory", "disk"}:
        return plain(capacity(value))
    if key == "up":
        return plain(uptime(value))
    if key == "addresses":
        return list_text(value)
    if key == "ports":
        return plain(port_text(value))
    if key == "rendered":
        return date_text(value)
    return plain(value)


def booted_text(value):
    marker = ' <span class="marker">differs</span>' if value["differs"] else ""
    return code(value["store_path"], store_path=True) + marker


def generations_table(value):
    return table("Generations", [("Number", "number"), ("Date", "date"), ("Store path", "path")], [
        (
            plain(row["number"]),
            date_text(row["date"]),
            code(row["store_path"]) + (' <span class="marker">current</span>' if row["current"] else ""),
        )
        for row in value
    ]) if value else "none"


def largest_paths_table(value):
    return table("Largest paths", [("Store path", "path"), ("NAR size", "number")], [
        (code(row["store_path"]), plain(byte_size(row["nar_size"]))) for row in value
    ]) if value else "none"


def definitions(labels, data, format_value):
    return "<dl>" + "".join(
        f"<dt>{plain(label)}</dt><dd>"
        + (UNAVAILABLE if data[key] == UNAVAILABLE else format_value(key, data[key]))
        + "</dd>"
        for key, label in labels.items()
    ) + "</dl>"


def nix_value(key, value):
    if key in {"current_system", "deriver"}:
        return code(value, store_path=value != "unknown")
    if key == "booted_system":
        return booted_text(value)
    if key == "generations":
        return generations_table(value)
    if key == "versions":
        return definitions(VERSION_LABELS, value, lambda version, text: code(text) if version.endswith("revision") else plain(text))
    if key == "closure":
        return plain(f'{value["path_count"]:,}\N{NO-BREAK SPACE}paths / {byte_size(value["nar_size"])}')
    if key == "largest_paths":
        return largest_paths_table(value)
    if key in {"substituters", "trusted_keys"}:
        return list_text(value, code)
    if key == "deploy_agent":
        return plain(f'{value["active_state"]}/{value["sub_state"]}') + "<br>" + plain(value["state_change_timestamp"])
    return plain(value)


def page(data):
    container = definitions(CONTAINER_LABELS, data["container"], container_value)
    nix = definitions(NIX_LABELS, data["nix"], nix_value)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#f4f6f8" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#10161f" media="(prefers-color-scheme: dark)">
<link rel="icon" href="data:,">
<title>GhostRack NixOS test app</title>
<style>
:root {{
  color-scheme: light dark;
  --background: #f4f6f8;
  --panel: #fff;
  --text: #172331;
  --muted: #445569;
  --border: #d9e0e8;
  --accent: #264f83;
  --mark: #e8eff8;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --background: #10161f;
    --panel: #171f2b;
    --text: #e8eef7;
    --muted: #b2c0d1;
    --border: #364354;
    --accent: #afccf5;
    --mark: #263b55;
  }}
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--background);
  color: var(--text);
  font: 1rem/1.5 system-ui, sans-serif;
}}
main {{ width: min(80rem, 100% - 2rem); margin: 2rem auto; }}
h1 {{ margin: 0 0 1.25rem; font-size: clamp(1.5rem, 1rem + 2vw, 2rem); line-height: 1.2; }}
h2 {{ margin: 0 0 .75rem; font-size: 1.2rem; }}
section {{
  margin: 0 0 1rem;
  padding: clamp(.75rem, 2.5vw, 1.5rem);
  border: .0625rem solid var(--border);
  border-radius: .75rem;
  background: var(--panel);
}}
dl {{
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: .45rem .9rem;
  margin: 0;
}}
dt {{ color: var(--muted); font-weight: 600; }}
dd {{ margin: 0; min-width: 0; overflow-wrap: anywhere; }}
code {{ font: .875rem/1.55 ui-monospace, monospace; overflow-wrap: anywhere; }}
table {{ border-collapse: collapse; width: 100%; text-align: left; }}
th, td {{ padding: .35rem .5rem; border-bottom: .0625rem solid var(--border); vertical-align: middle; }}
th {{ color: var(--muted); padding-top: 0; }}
tr > :first-child {{ padding-left: 0; }}
tr > :last-child {{ padding-right: 0; }}
tbody tr:last-child td {{ border-bottom: 0; }}
.number {{ text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }}
.date {{ white-space: nowrap; font-variant-numeric: tabular-nums; }}
.date wbr {{ display: none; }}
.marker {{
  padding: .05rem .35rem;
  border-radius: .25rem;
  white-space: nowrap;
  background: var(--mark);
  color: var(--accent);
  font-size: .8125rem;
}}
@media (max-width: 55rem) {{
  dt:has(+ dd > table), dd:has(> table) {{ grid-column: 1 / -1; }}
}}
@media (max-width: 39rem) {{
  main {{ margin-block: 1rem; }}
  dt:has(+ dd > dl), dd:has(> dl) {{ grid-column: 1 / -1; }}
  dd > dl {{ grid-template-columns: minmax(0, max-content) minmax(6.25rem, 1fr); }}
  table:has(.date) :is(thead, tbody) {{ display: block; }}
  table:has(.date) tr {{
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    align-items: baseline;
    border-bottom: .0625rem solid var(--border);
    padding-block: .35rem;
  }}
  table:has(.date) thead tr {{ padding-top: 0; }}
  table:has(.date) tbody tr:last-child {{ border-bottom: 0; }}
  table:has(.date) :is(th, td) {{ padding-block: 0; border: 0; }}
  table:has(.date) .number {{ min-width: 4.5rem; }}
  table:has(.date) .path {{ grid-column: 1 / -1; padding: 0; }}
  .date {{ white-space: normal; }}
  .date wbr {{ display: inline; }}
}}
@media (max-width: 25rem) {{
  dl {{ column-gap: .6rem; }}
  dt:has(+ dd > .store-path), dd:has(> .store-path) {{ grid-column: 1 / -1; }}
}}
@media (max-width: 18rem) {{
  dl, dd > dl {{ grid-template-columns: minmax(0, 1fr); }}
  dt {{ overflow-wrap: anywhere; }}
}}
</style>
</head>
<body>
<main>
<h1>GhostRack NixOS test app</h1>
<section><h2>Container</h2>{container}</section>
<section><h2>Nix</h2>{nix}</section>
</main>
</body>
</html>
"""


def write_state(directory, data):
    with TemporaryDirectory(dir=directory) as staging:
        html_path = Path(staging) / "index.html"
        json_path = Path(staging) / "nix.json"
        html_path.write_text(page(data), encoding="utf-8")
        json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        for path in (html_path, json_path):
            path.chmod(0o644)
        for path in (html_path, json_path):
            path.replace(directory / path.name)


if __name__ == "__main__":
    write_state(STATE, collect())
