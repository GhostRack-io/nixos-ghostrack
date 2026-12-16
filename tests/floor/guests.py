"""Local KVM build and the platform-kernel stock floor check."""

from collections import deque
from contextlib import contextmanager, suppress
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time

HARNESS = Path(__file__).resolve().parent
MAX_TRANSFER = 6 * 1024**3
STORE = re.compile(r"/nix/store/[0-9a-z]{32}-[A-Za-z0-9._+-]{1,188}")
FLAT = {"flake.lock": 16384, "system": 256, "version": 128, "closures": 512, "fallback": 64,
        "deploy-agent.sh": 65536, "oci/index.json": 16384, "oci/oci-layout": 128,
        "cache/nix-cache-info": 4096}
BLOB = re.compile(r"oci/blobs/sha256/[0-9a-f]{64}")
NAR = re.compile(r"cache/(?:nar/[0-9a-z]+\.nar\.(?:xz|zst|bz2)|[0-9a-z]{32}\.narinfo)")


class GuestFailure(ValueError):
    pass


def check(condition, message):
    if not condition:
        raise GuestFailure(message)


def remaining(deadline, maximum):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("the kept image VM deadline expired")
    return min(remaining, maximum)


def checked(argv, deadline, *, timeout=300, data=None):
    stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    return subprocess.run(argv, **stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=remaining(deadline, timeout), check=True).stdout


def port_number():
    with socket.socket(socket.AF_INET) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def ssh_key(runtime, name, deadline):
    key = runtime / name
    checked(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], deadline, timeout=10)
    return key


class Guest:
    def __init__(self, kind, work, runtime, deadline, login=None, known_hosts=None):
        self.kind, self.deadline = kind, deadline
        self.port = port_number() if login else None
        self.ssh = []
        if login:
            self.ssh = ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                        "-o", "ConnectTimeout=3", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
                        "-o", f"UserKnownHostsFile={known_hosts}", "-o", "GlobalKnownHostsFile=/dev/null",
                        "-o", "StrictHostKeyChecking=" + ("yes" if kind == "builder" else "accept-new"),
                        "-i", str(login), "-p", str(self.port)]
        self.process = subprocess.Popen(
            ["bash", str(HARNESS / "qemu.sh"), kind, str(work), str(runtime), str(self.port or "")],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
        )
        self.log = deque(maxlen=64)
        self.drain = threading.Thread(target=self.drain_log, daemon=True)
        self.drain.start()

    def drain_log(self):
        while chunk := self.process.stdout.read(4096):
            self.log.append(chunk)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.drain.join(timeout=3)
        self.process.stdout.close()

    def check_port_owner(self):
        sockets = set()
        for descriptor in Path(f"/proc/{self.process.pid}/fd").iterdir():
            with suppress(FileNotFoundError):
                target = os.readlink(descriptor)
                if target.startswith("socket:["):
                    sockets.add(target[8:-1])
        with open("/proc/net/tcp", encoding="ascii") as tcp:
            for line in tcp:
                row = line.split()
                if row[1] == f"0100007F:{self.port:04X}" and row[3] == "0A":
                    if row[9] not in sockets:
                        raise GuestFailure("the local floor SSH port was bound by another process")
                    return True
        return False

    def ready(self):
        started = time.monotonic()
        while self.process.poll() is None and time.monotonic() - started < 180:
            remaining(self.deadline, 10)
            if self.check_port_owner():
                try:
                    self.command("true", timeout=8)
                except subprocess.CalledProcessError:
                    pass
                else:
                    check(self.check_port_owner(), "the guest lost its SSH port during connection")
                    return
            time.sleep(1)
        raise GuestFailure(f"the {self.kind} guest did not answer SSH")

    def argv(self, command, forward=()):
        check(self.process.poll() is None and self.check_port_owner(), "the guest's local SSH channel is unavailable")
        return [*self.ssh, *forward, "root@127.0.0.1", command]

    def command(self, command, *, data=None, timeout=300, forward=()):
        return checked(self.argv(command, forward), self.deadline, timeout=timeout, data=data)

    def wait(self, seconds):
        return self.process.wait(timeout=remaining(self.deadline, seconds))


class LimitedStream:
    def __init__(self, source, deadline):
        self.file, self.deadline, self.total = source, deadline, 0

    def read(self, size):
        check(size > 0, "invalid guest transfer read")
        ready, _, _ = select.select([self.file], [], [], remaining(self.deadline, 30))
        if not ready:
            raise TimeoutError("the build guest stopped transferring its result")
        chunk = os.read(self.file.fileno(), size)
        self.total += len(chunk)
        check(self.total <= MAX_TRANSFER, "the build guest exceeded its transfer cap")
        return chunk


def receive_files(guest, work):
    argv = guest.argv("tar -C /var/tmp/ghostrack-kept/result -cf - .")
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        try:
            stream = LimitedStream(process.stdout, guest.deadline)
            with tarfile.open(fileobj=stream, mode="r|", bufsize=65536) as archive:
                for index, member in enumerate(archive):
                    check(index <= 4096, "the build guest emitted too many archive members")
                    if member.isdir():
                        continue
                    name = member.name.removeprefix("./")
                    cap = FLAT.get(name)
                    if cap is None and (BLOB.fullmatch(name) or NAR.fullmatch(name)):
                        cap = 2 * 1024**3
                    check(member.isfile() and cap is not None and 0 < member.size <= cap,
                          "the build guest emitted an invalid archive member")
                    output = work / name
                    output.parent.mkdir(parents=True, exist_ok=True)
                    with output.open("xb") as file:
                        shutil.copyfileobj(archive.extractfile(member), file, length=1024**2)
            check(process.wait(timeout=remaining(guest.deadline, 30)) == 0, "the build guest's transfer failed")
        finally:
            if process.poll() is None:
                process.kill()


def build_image(work, runtime, base, target, previous, fallback, deadline):
    fixture_cache = work.parent / "fixture"
    fixture = checked(
        ["bash", "-c", '. "$1"; nixos_builder_fixture "$2" "$3"', "fixture",
         str(HARNESS / "builder-fixture.sh"), str(fixture_cache), str(work)],
        deadline, timeout=380,
    ).decode().strip()
    overlay = work / "builder.qcow2"
    checked(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", fixture, str(overlay), "24G"],
            deadline, timeout=20)
    login = ssh_key(runtime, "builder-login", deadline)
    ssh_host = ssh_key(runtime, "builder-host", deadline)
    private = ssh_host.read_text()
    public = ssh_host.with_suffix(".pub").read_text().strip()
    login_public = login.with_suffix(".pub").read_text().strip()
    # JSON is valid YAML, including cloud-init's multi-line ed25519 key.
    (runtime / "user-data").write_text("#cloud-config\n" + json.dumps({
        "disable_root": False, "ssh_pwauth": False, "ssh_deletekeys": True, "ssh_genkeytypes": ["ed25519"],
        "users": ["default", {"name": "root", "ssh_authorized_keys": [login_public]}],
        "ssh_keys": {"ed25519_private": private, "ed25519_public": public},
    }))
    (runtime / "meta-data").write_text("instance-id: ghostrack-kept-builder\nlocal-hostname: kept-builder\n")
    checked(["cloud-localds", str(runtime / "seed.img"), str(runtime / "user-data"), str(runtime / "meta-data")],
            deadline, timeout=30)
    (runtime / "user-data").unlink()
    ssh_host.unlink()
    known = runtime / "builder-known-hosts"
    with Guest("builder", work, runtime, deadline, login, known) as guest:
        known.write_text(f"[127.0.0.1]:{guest.port} {public}\n")
        guest.ready()
        setup = "cloud-init status --wait --long && "
        arguments = shlex.join([base, target, previous, fallback])
        command = (
            f"{setup} {{ bash -s -- {arguments} >/var/tmp/kept-builder.log 2>&1; "
            "status=$?; tail -c 4096 /var/tmp/kept-builder.log; exit $status; }"
        )
        script = (HARNESS / "sandbox.sh").read_bytes()
        script += b"\n" + (HARNESS / "builder-guest.sh").read_bytes()
        try:
            guest.command(command, data=script, timeout=60 * 60)
        except subprocess.CalledProcessError as error:
            (work / "builder.failure").write_bytes(error.stdout[-4096:])
            raise GuestFailure("the builder guest did not assemble the image and closures") from error
        receive_files(guest, work)
    overlay.unlink()
    (runtime / "seed.img").unlink()
    (work / "vars.fd").unlink()


def write_config(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def unpack(work, runtime, layers, deadline):
    with (work / "layers.img").open("xb") as file:
        for layer in layers:
            path = work / "oci" / "blobs" / "sha256" / layer["digest"].removeprefix("sha256:")
            with path.open("rb") as blob:
                shutil.copyfileobj(blob, file, 1024**2)
        file.write(b"\0" * (-file.tell() % 512))
    root = work / "root.img"
    with root.open("xb") as file:
        file.truncate(4 * 1024**3)
    checked(["mkfs.ext4", "-q", "-F", "-L", "root", "-m", "0.1", "-E", "root_owner=0:0", str(root)], deadline)
    write_config(runtime / "unpack.json", {"version": 3, "mode": "unpack",
                 "layers": [{"media_type": layer["mediaType"], "digest": layer["digest"],
                             "size": layer["size"]} for layer in layers]})
    with Guest("unpack", work, runtime, deadline) as guest:
        status = guest.wait(300)
        guest.drain.join(timeout=3)
        log = b"".join(guest.log)
        if status != 0 or not re.search(rb'"reason"\s*:\s*"unpacked"', log):
            (work / "floor.failure").write_bytes(log[-4096:])
            raise GuestFailure("the platform init did not unpack the exact OCI layers")
    (work / "layers.img").unlink()


class CacheHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def list_directory(self, _):
        self.send_error(403)


class CacheServer(HTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address


@contextmanager
def closure_cache(directory):
    with CacheServer(("127.0.0.1", 0), partial(CacheHandler, directory=directory)) as cache:
        thread = threading.Thread(target=cache.serve_forever, daemon=True)
        thread.start()
        try:
            yield cache.server_port
        finally:
            cache.shutdown()
            thread.join(timeout=12)


def floor_boot(work, runtime, deadline):
    login = ssh_key(runtime, "floor-login", deadline)
    known_hosts = runtime / "floor-known-hosts"
    public = login.with_suffix(".pub").read_text().strip()
    write_config(runtime / "floor.json", {
        "version": 3, "mode": "run", "argv": ["/sbin/init"], "env": ["container="],
        "user": "root", "workdir": "/",
        "stop_signal": 37, "init_system": True, "authorized_keys": {"user": "root", "keys": [public]},
    })
    floor_script = (HARNESS / "floor-guest.sh").read_bytes()
    stock_system = (work / "system").read_text().strip()
    version = (work / "version").read_text().strip()
    closures = (work / "closures").read_text().splitlines()
    check(re.fullmatch(r"[0-9][A-Za-z0-9.+-]{3,95}", version)
          and STORE.fullmatch(stock_system) and len(closures) == 2
          and all(STORE.fullmatch(item) for item in closures) and closures[0] != closures[1],
          "the build did not produce distinct tested closure paths")
    with closure_cache(work / "cache") as port, Guest("floor", work, runtime, deadline, login, known_hosts) as guest:
        guest.ready()
        guest.command("install -d -m 0700 /run/ghostrack-floor && cat >/run/ghostrack-floor/deploy-agent.sh",
                      data=(work / "deploy-agent.sh").read_bytes())
        args = shlex.join(["first", stock_system, "18080", *closures])
        command = ("bash -s -- " + args + " >/run/ghostrack-floor/proof.log 2>&1; "
                   "status=$?; tail -c 4096 /run/ghostrack-floor/proof.log; exit $status")
        try:
            guest.command(command, data=floor_script, timeout=900,
                          forward=("-o", "ExitOnForwardFailure=yes", "-R", f"127.0.0.1:18080:127.0.0.1:{port}"))
        except subprocess.CalledProcessError as error:
            (work / "floor.failure").write_bytes(error.stdout[-4096:])
            raise GuestFailure("a closure failed at the 4 GiB floor") from error
        with suppress(subprocess.CalledProcessError):
            guest.command("systemctl poweroff --no-block", timeout=20)
        check(guest.wait(120) == 0, "the floor guest did not shut down cleanly")
    # A new host-forward port connects to the same protected disk. Pin the
    # key acquired from the first guest's listening socket to the new port.
    previous = known_hosts.read_text().split(maxsplit=1)[1]
    with Guest("floor", work, runtime, deadline, login, known_hosts) as guest:
        known_hosts.write_text(f"[127.0.0.1]:{guest.port} {previous}")
        guest.ready()
        try:
            guest.command("bash -s -- " + shlex.join(["restarted", closures[-1]]) + " 2>&1",
                          data=floor_script, timeout=120)
        except subprocess.CalledProcessError as error:
            (work / "floor.failure").write_bytes(error.stdout[-4096:])
            raise GuestFailure("the deployed floor guest did not pass after restart") from error
        with suppress(subprocess.CalledProcessError):
            guest.command("systemctl poweroff --no-block", timeout=20)
        check(guest.wait(120) == 0, "the floor guest did not shut down cleanly after restart")
    (work / "root.img").unlink()
    shutil.rmtree(work / "cache")


def build_and_prove_floor(work, base, target, previous, fallback, deadline, inspect_layout, check_lock,
                          verify_fallback):
    with tempfile.TemporaryDirectory(prefix="k-", dir=tempfile.gettempdir()) as temp:
        runtime = Path(temp)
        build_image(work, runtime, base, target, previous, fallback, deadline)
        if (work / "fallback").is_file():
            check((work / "fallback").read_text().strip() == fallback, "the builder selected another fallback")
            verify_fallback(fallback, previous)
        check_lock((work / "flake.lock").read_bytes())
        _, layers, _ = inspect_layout(work / "oci")
        unpack(work, runtime, layers, deadline)
        floor_boot(work, runtime, deadline)
