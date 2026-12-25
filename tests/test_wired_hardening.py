"""MusicDatabaseWired facing the internet (ADR-0006, "Needed before it faces the internet"):
many logins at once, one account or address taking everything, a really full disk (a tiny
tmpfs in a user namespace) and the server killed mid-write. The rule in all of them: a request
the phone was told is stored is there, and one that wasn't can be sent again."""

import http.client
import json
import os
import signal
import socket
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from musicdatabase_core import account_auth, accounts
from test_wired import MDW, PYTHON, REPO, _free_port
from test_wired_vetting import GOOD_SONG, REQUEST, SONGS, request_bytes

pytestmark = pytest.mark.skipif(not PYTHON.exists(), reason="wired/venv isn't installed here")

MB = 1024 * 1024


def _name(number: int, user: str = "ala") -> str:
    return f"{user}_2026-12-25_10-{number // 60:02d}-{number % 60:02d}_001.db"


class Server:
    def __init__(self, folder: Path, *options, wrap=()):
        self.folder, self.options, self.wrap = folder, options, wrap
        self.data = folder / "data"
        (self.data / "users").mkdir(parents=True)
        self.port = _free_port()
        self.program = MDW
        self.process = None
        self.tokens = {}

    def user(self, name: str) -> str:
        accounts.create_account(self.data / "users", name, "secret-pass", lambda: 0)
        self.tokens[name] = account_auth.issue_token(self.data / "users", name)
        return self.tokens[name]

    def start(self) -> None:
        log = open(self.folder / "server.log", "a")
        self.process = subprocess.Popen(
            [*self.wrap, PYTHON, self.program, "serve", "--port", str(self.port), "--address", "127.0.0.1", "--no-tls",
             *self.options], cwd=self.folder, stdout=log, stderr=log, env={"WIRED_DATA_DIR": str(self.data)})
        log.close()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            assert self.process.poll() is None, self.log()
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                return
            except OSError:
                time.sleep(0.05)
        raise AssertionError("the server didn't start")

    def kill(self) -> None:
        self.process.send_signal(signal.SIGKILL)
        self.process.wait(timeout=10)

    def log(self) -> str:
        return (self.folder / "server.log").read_text()

    def call(self, method: str, path: str, body=None, headers=None) -> int:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            return connection.getresponse().status
        finally:
            connection.close()

    def send(self, name: str, data: bytes) -> int:
        return self.call("PUT", f"/inbox/{name}", data,
                         {"Authorization": f"Bearer {self.tokens[name.split('_')[0]]}"})

    def files(self, folder: str) -> list[str]:
        return sorted(path.name for path in (self.data / "inbox" / folder).iterdir())


@pytest.fixture
def server(tmp_path):
    made = []

    def make(*options, wrap=()):
        made.append(Server(tmp_path, *options, wrap=wrap))
        return made[-1]
    yield make
    for each in made:
        if each.process is not None and each.process.poll() is None:
            each.process.terminate()
            each.process.wait(timeout=10)


@pytest.fixture
def request_data(tmp_path):
    return request_bytes(tmp_path, REQUEST + SONGS + GOOD_SONG)


# ---- load ----

def test_many_logins_at_once_take_little_memory_and_no_more_guesses(server, request_data):
    mdw = server("--connections-per-address", "64")
    mdw.user("ala")
    mdw.start()

    def guess(number):
        return mdw.call("POST", "/login", json.dumps({"username": f"user{number}", "password": "wrong"}))
    with ThreadPoolExecutor(41) as pool:
        guesses = [pool.submit(guess, number) for number in range(40)]
        assert mdw.send(_name(1), request_data) == 201  # a logged-in phone isn't kept out
        answers = [each.result() for each in guesses]
    assert set(answers) <= {401, 429, 503}
    # 5 are allowed, and at most one more was being checked beside the fifth
    assert answers.count(401) <= 6
    status = Path(f"/proc/{mdw.process.pid}/status").read_text()
    peak_kb = int(next(line for line in status.splitlines() if line.startswith("VmHWM")).split()[1])
    assert peak_kb < 200 * 1024


def test_one_address_cant_take_every_connection(server):
    mdw = server("--connections-per-address", "3")
    mdw.start()
    time.sleep(0.3)  # until start()'s own connection no longer counts
    held = [socket.create_connection(("127.0.0.1", mdw.port), timeout=5) for _ in range(3)]
    time.sleep(0.3)
    try:
        extra = socket.create_connection(("127.0.0.1", mdw.port), timeout=5)
        extra.settimeout(5)
        try:
            assert extra.recv(1) == b""
        except ConnectionResetError:
            pass
        other = socket.create_connection(("127.0.0.1", mdw.port), timeout=5, source_address=("127.0.0.2", 0))
        other.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        assert other.recv(100).startswith(b"HTTP/1.1 404")
        other.close()
    finally:
        for each in held:
            each.close()


def test_a_request_that_never_ends_gives_its_place_back(server):
    mdw = server("--request-timeout", "0.6")
    mdw.start()
    with socket.create_connection(("127.0.0.1", mdw.port), timeout=5) as sock:
        sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Slow: ")
        started = time.monotonic()
        with pytest.raises(OSError):
            while time.monotonic() - started < 15:
                sock.sendall(b"a")
                time.sleep(0.2)
        assert time.monotonic() - started < 10


def _in_mdw(code: str, *arguments) -> str:
    script = ("import sys; sys.path[:0] = [sys.argv[1] + '/wired', sys.argv[1] + '/src'];" + code)
    result = subprocess.run([PYTHON, "-c", script, str(REPO), *map(str, arguments)], capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_a_whole_ipv6_customer_counts_as_one_address():
    code = "from musicdatabase_wired.app import login_address as a; print(*map(a, sys.argv[2:]))"
    assert _in_mdw(code, "2001:db8:1:2::5", "2001:db8:1:2:ffff::1", "2001:db8:1:3::5", "::ffff:192.0.2.7", "192.0.2.7") \
        == "2001:db8:1:2::/64 2001:db8:1:2::/64 2001:db8:1:3::/64 192.0.2.7 192.0.2.7"


# ---- room ----

def test_one_account_cant_fill_the_inbox(server, request_data):
    mdw = server()
    mdw.user("ala")
    mdw.user("ola")
    valid = mdw.data / "inbox/valid"
    valid.mkdir(parents=True)
    (valid / _name(1)).write_bytes(b"x" * (20 * MB - 100))
    mdw.start()
    assert mdw.send(_name(2), request_data) == 507
    assert mdw.send(_name(2, "ola"), request_data) == 201


def test_a_nearly_full_machine_takes_no_requests(server, request_data):
    mdw = server("--min-free-mb", str(10 ** 9))
    mdw.user("ala")
    mdw.start()
    assert mdw.send(_name(1), request_data) == 507
    assert mdw.files("new") == mdw.files("valid") == []


def test_fetched_requests_go_after_30_days_or_when_they_take_too_much(server, tmp_path):
    mdw = server()
    processed = mdw.data / "inbox/processed"
    processed.mkdir(parents=True)
    now = time.time()
    for number, days, size in ((1, 31, 10), (2, 29, 10), (3, 1, 10)):
        (processed / _name(number)).write_bytes(b"x" * size)
        os.utime(processed / _name(number), (now - days * 86400,) * 2)
    valid = mdw.data / "inbox/valid"
    valid.mkdir()
    (valid / _name(4)).write_bytes(b"x")
    os.utime(valid / _name(4), (now - 400 * 86400,) * 2)  # never fetched: stays, however old
    mdw.start()
    deadline = time.monotonic() + 10
    while len(mdw.files("processed")) > 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert mdw.files("processed") == [_name(2), _name(3)] and mdw.files("valid") == [_name(4)]

    code = ("from pathlib import Path; from musicdatabase_wired import request_folders as r;"
            "r.PROCESSED_LIMIT_BYTES = 15; print(r.RequestFolders(Path(sys.argv[2]), Path('none')).clean_up())")
    assert _in_mdw(code, mdw.data / "inbox") == "1"
    assert mdw.files("processed") == [_name(3)]


# ---- a full disk ----

NAMESPACE = ("unshare", "-rm", "sh", "-c")


def _can_mount() -> bool:
    try:
        return subprocess.run([*NAMESPACE, "mount -t tmpfs none /mnt"], capture_output=True, timeout=10).returncode == 0
    except OSError:
        return False


def test_a_full_disk_never_refuses_or_loses_a_request(server, request_data, tmp_path):
    if not _can_mount():
        pytest.skip("no user namespaces here to mount a small disk in")
    mdw = server("--min-free-mb", "0", wrap=(
        *NAMESPACE, 'cp -a "$0/data" "$0/kept" && mount -t tmpfs -o size=4m none "$0/data" '
                    '&& cp -a "$0/kept/." "$0/data/" && exec "$@"', str(tmp_path)))
    mdw.user("ala")
    mdw.start()
    # The small disk is seen only from the server's side
    mdw.data = Path(f"/proc/{mdw.process.pid}/root{mdw.data}")
    filler = mdw.data / "filler"
    answers = {}
    for number, free_kb in enumerate(range(0, 100, 4)):
        filler.unlink(missing_ok=True)
        filler.touch()
        free = os.statvfs(mdw.data).f_bavail * 4096
        with open(filler, "wb") as file:
            file.write(b"x" * max(0, free - free_kb * 1024))
        answers[_name(number)] = mdw.send(_name(number), request_data)
    filler.unlink()
    assert set(answers.values()) == {201, 503, 507}, answers
    assert mdw.files("rejected") == mdw.files("new") == []
    stored = {name for name, status in answers.items() if status == 201}
    assert set(mdw.files("valid")) == stored
    for name in answers:
        assert mdw.send(name, request_data) == (200 if name in stored else 201)
    assert mdw.files("valid") == sorted(answers)


# ---- killed ----

def test_killed_mid_write_it_keeps_what_it_confirmed(server, request_data):
    mdw = server()
    mdw.user("ala")
    confirmed = set()
    number = 0
    for round_ in range(4):
        mdw.start()
        for name in confirmed:
            assert name in mdw.files("valid")

        def upload(name):
            try:
                if mdw.send(name, request_data) in (200, 201):
                    confirmed.add(name)
            except (OSError, http.client.HTTPException):
                pass  # the phone sends it again later
        with ThreadPoolExecutor(8) as pool:
            for _ in range(200):
                pool.submit(upload, _name(number))
                number += 1
            time.sleep(0.15 + round_ * 0.1)
            mdw.kill()
    mdw.start()
    assert confirmed and confirmed <= set(mdw.files("valid"))
    assert mdw.files("new") == []
    for name in mdw.files("valid"):
        conn = sqlite3.connect(mdw.data / "inbox/valid" / name)
        assert conn.execute("SELECT count(*) FROM song_requests").fetchone() == (1,)
        conn.close()
    for name in (_name(each) for each in range(0, number, 40)):
        assert mdw.send(name, request_data) in (200, 201)


# ---- the installation (wired/deploy/) ----

def test_the_bundle_runs_and_has_no_addon_to_switch_on(server, tmp_path, request_data):
    bundle = tmp_path / "bundle.tar.gz"
    subprocess.run([REPO / "wired/deploy/make_bundle.sh", bundle], check=True, capture_output=True, timeout=60)
    subprocess.run(["tar", "-xzf", bundle, "-C", tmp_path], check=True, timeout=60)
    root = tmp_path / "musicdatabase-wired"
    assert not (root / "wired/musicdatabase_wired/addons").exists()
    assert sorted(path.name for path in root.iterdir()) == ["migrations", "src", "wired"]
    assert [path.name for path in (root / "src").iterdir()] == ["musicdatabase_core"]
    assert not (root / "wired/.env").exists()
    mdw = server()
    mdw.program = root / "wired/mdw.py"
    mdw.user("ala")
    mdw.start()
    assert mdw.send(_name(1), request_data) == 201


@pytest.mark.parametrize("script", ["install.sh", "make_bundle.sh"])
def test_the_scripts_parse(script):
    subprocess.run(["bash", "-n", REPO / "wired/deploy" / script], check=True, timeout=10)
