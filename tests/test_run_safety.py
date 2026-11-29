"""Guards that keep a run from hanging.

A phase of an agent run timed out because a command never returned. The suite is
meant to be hermetic and fast, so two invariants are pinned here:

* pytest enforces a per-test timeout, so one blocked call fails the run instead
  of hanging it forever;
* every outbound connection is bounded, so an unreachable database raises
  instead of stalling until the OS gives up.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from app.core.config import settings
from app.db.pool import Database

ROOT = Path(__file__).resolve().parents[1]


def test_pytest_enforces_a_per_test_timeout() -> None:
    config = (ROOT / "pytest.ini").read_text(encoding="utf-8")
    assert "timeout" in config, (
        "pytest.ini must set a timeout so a hanging test fails instead of "
        "blocking the whole run"
    )


def test_pytest_timeout_is_a_declared_dependency() -> None:
    requirements = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "pytest-timeout" in requirements


def test_database_connect_timeout_is_configured() -> None:
    assert settings.db_connect_timeout > 0
    assert settings.db_connect_timeout <= 60


def test_pool_creation_passes_the_connect_timeout() -> None:
    """The pool must actually use the setting, not just declare it."""
    source = Path(Database.connect.__code__.co_filename).read_text(encoding="utf-8")
    assert "timeout=settings.db_connect_timeout" in source
    assert "command_timeout=settings.db_command_timeout" in source


def _asyncpg_connect_calls(source: str) -> list[ast.Call]:
    """Every ``asyncpg.connect(...)`` call in a module, found structurally.

    A substring check cannot tell a connect timeout from a statement timeout, and
    that is exactly how an unbounded ``apply_sql.py`` slipped through: the guard
    matched ``timeout=settings.db_connect_timeout`` and never noticed the missing
    ``command_timeout``. Walking the AST makes the check see the real call.
    """
    tree = ast.parse(source)
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "connect"
            and isinstance(func.value, ast.Name)
            and func.value.id == "asyncpg"
        ):
            calls.append(node)
    return calls


def test_every_direct_asyncpg_connect_is_bounded() -> None:
    """A direct connect must set both the connect and the statement timeout.

    ``timeout`` only bounds establishing the connection. Without
    ``command_timeout`` a single stuck statement - a ``create index`` over
    pgvector, an ``alter table`` waiting on a lock - runs until the automation
    itself is killed. That is what timed out this repository's runs.
    """
    checked = 0
    for folder in ("app", "scripts"):
        for path in (ROOT / folder).rglob("*.py"):
            calls = _asyncpg_connect_calls(path.read_text(encoding="utf-8"))
            for call in calls:
                checked += 1
                kwargs = {kw.arg for kw in call.keywords}
                assert "timeout" in kwargs, f"{path}: asyncpg.connect without a connect timeout"
                assert "command_timeout" in kwargs, (
                    f"{path}: asyncpg.connect without command_timeout - a stuck "
                    f"statement would hang the run"
                )
    assert checked > 0, "expected to find at least one direct asyncpg.connect call"


def test_docs_do_not_teach_a_blocking_command() -> None:
    """The README must not hand an agent a command that never returns.

    Runs timed out because a command blocked until the automation deadline. The
    usual culprit is a server started in the foreground, or a log tailed with
    ``-f``. The docs are what an agent follows, so they must stay safe.
    """
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "uvicorn app.main:app" in readme, "the run section should still document the server"
    for line in readme.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        assert "logs -f" not in stripped, f"README teaches a blocking log tail: {stripped}"
        if "uvicorn app.main:app" in stripped:
            assert stripped.startswith("nohup") or "&" in stripped or stripped.startswith("pkill"), (
                f"README starts the server in the foreground: {stripped}"
            )


def test_makefile_warns_about_foreground_servers() -> None:
    """Every ``make`` target that starts the server in the foreground must warn.

    An automation run was killed because it called such a target and blocked
    until the deadline: the server never exits, so the command never returns.
    Targets that background the server (``make serve``/``make deploy``) are
    safe; the rest must carry a "never return" warning on the target line so an
    agent reading ``make help`` or the Makefile is warned off.
    """
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    targets: list[tuple[str, list[str]]] = []
    for line in makefile.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace():  # recipe line for the current target
            if targets:
                targets[-1][1].append(line.strip())
        elif ":" in line and "=" not in line.split(":", 1)[0]:  # target definition
            targets.append((line, []))

    def starts_server_in_foreground(header: str, recipe: list[str]) -> bool:
        for line in [header, *recipe]:
            if "uvicorn app.main:app" not in line:
                continue
            if line.startswith("nohup") or "&" in line or "scripts/" in line:
                continue
            return True
        return False

    foreground = [
        header for header, recipe in targets if starts_server_in_foreground(header, recipe)
    ]
    assert foreground, "expected the Makefile to still document the server"
    for header in foreground:
        assert "never return" in header, (
            "a Makefile target starts the server in the foreground without a "
            "'never return' warning on its line: " + header
        )


#: External commands a deploy script runs that can block forever on a bad network
#: or a stuck daemon. ``timeout`` around each one turns a hang into a fast failure.
BLOCKING_COMMANDS = ("apt-get", "psql", "createdb", "pg_ctlcluster", "docker")


def _shell_scripts() -> list[Path]:
    return sorted((ROOT / "scripts").glob("*.sh"))


def _command_words(line: str) -> list[str]:
    """The words of a shell line, with wrappers removed so the real command leads.

    Leading keywords (``if``, ``!``, ``then``), ``VAR=value`` assignments and a
    ``sudo [-n] [-u user]`` prefix are stripped, so ``if ! sudo -n -u postgres
    psql ...`` yields ``["psql", ...]`` and the check sees the command that runs.
    """
    text = line.strip()
    # Leading control operators and keywords, e.g. ``|| sudo ... createdb`` or
    # ``if ! run sudo ... ; then``.
    for keyword in ("if ", "then ", "do ", "while ", "! ", "||", "&&", ";"):
        while text.startswith(keyword):
            text = text[len(keyword):].lstrip()
    words = text.split()
    while words and "=" in words[0] and not words[0].startswith(("-", "/")):
        words = words[1:]
    if words and words[0] == "sudo":
        words = words[1:]
        while words and words[0].startswith("-"):
            option = words[0]
            words = words[1:]
            if option == "-u" and words:  # ``-u user`` takes a value
                words = words[1:]
    return words


def _is_bounded(segment: str) -> bool:
    """True when the segment runs its command through the ``timeout`` helpers.

    ``run``/``run_long``/``timeout`` are matched as whole words, so they count
    whether they lead the command (``run sudo ...``), follow an assignment
    (``PGPASSWORD=x run psql ...``) or sit inside a command substitution
    (``$(run docker port ...)``).
    """
    return re.search(r"(?<![\w-])(run|run_long|timeout)(?![\w-])", segment) is not None


def test_deploy_scripts_bound_every_blocking_command() -> None:
    """A deploy script must not run an unbounded external command.

    An automation run timed out while a deploy script sat in a step that never
    returned. ``apt-get``, ``psql`` or ``docker`` can each block on a network that
    never answers or a lock that never clears, so every call must go through the
    ``run``/``run_long`` helpers, which wrap it in ``timeout``. A command the
    script backgrounds with ``&`` (``dockerd``) is exempt: it returns at once.
    """
    scripts = _shell_scripts()
    assert scripts, "expected deploy scripts under scripts/"
    for path in scripts:
        source = path.read_text(encoding="utf-8")
        assert "run() { timeout" in source, f"{path}: no bounded-command helper"
        for number, line in enumerate(source.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.endswith("&"):
                continue
            words = _command_words(stripped)
            if not words or words[0] not in BLOCKING_COMMANDS:
                continue
            if _is_bounded(stripped):
                continue
            raise AssertionError(
                f"{path}:{number}: unbounded '{words[0]}' call would hang a run: {stripped}"
            )


def test_deploy_scripts_declare_a_timeout_bound() -> None:
    """The bound must be a named, overridable value, not a magic number inline."""
    for path in _shell_scripts():
        source = path.read_text(encoding="utf-8")
        assert "CMD_TIMEOUT=" in source, f"{path}: no short-command timeout declared"
        assert "LONG_TIMEOUT=" in source, f"{path}: no long-command timeout declared"


def test_deploy_timeout_can_kill_a_stopped_process() -> None:
    """A bare ``timeout`` cannot end a stopped process, so it needs ``-k``.

    ``timeout`` sends SIGTERM. A process in state T (stopped) does not act on it:
    the signal stays queued until the process is continued, which never happens.
    An ``apt-get`` stopped mid-install therefore keeps the dpkg lock for ever and
    every later ``apt-get`` waits on it until the automation deadline kills the
    run. ``--kill-after`` follows the TERM with SIGKILL, which cannot be deferred.
    """
    for path in _shell_scripts():
        source = path.read_text(encoding="utf-8")
        for line in source.splitlines():
            stripped = line.strip()
            if not stripped.startswith(("run()", "run_long()")):
                continue
            assert "timeout -k" in stripped or "--kill-after" in stripped, (
                f"{path}: '{stripped}' cannot kill a stopped process; "
                "add --kill-after so SIGKILL follows the timeout"
            )


def test_deploy_installs_packages_noninteractively() -> None:
    """An interactive debconf prompt blocks forever with no stdin.

    ``apt-get install`` without ``DEBIAN_FRONTEND=noninteractive`` may open a
    debconf dialog on stdin. An automation has no terminal, so the prompt is
    never answered and the command hangs until the run is killed — the same
    symptom as the dpkg-lock stall, from a different cause.
    """
    source = (ROOT / "scripts" / "deploy_native.sh").read_text(encoding="utf-8")
    for line in source.splitlines():
        stripped = line.strip()
        if "apt-get install" not in stripped and "apt-get update" not in stripped:
            continue
        assert "DEBIAN_FRONTEND=noninteractive" in stripped, (
            f"'{stripped}' can open an interactive prompt and hang the run"
        )


def test_ready_loops_are_bounded_by_wall_clock() -> None:
    """A readiness loop must not multiply a per-command timeout.

    ``timeout 120 cmd`` inside ``for _ in $(seq 1 30)`` allows 30 x 120s = one
    hour: the per-command bound does not bound the loop, so the wait can outlive
    the automation deadline and reproduce "command timed out or was killed".
    Every readiness wait must go through ``wait_until``, which compares against a
    wall-clock deadline before each attempt.
    """
    for path in _shell_scripts():
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for number, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not (stripped.startswith("for ") and "seq 1" in stripped):
                continue
            # A plain retry loop is only acceptable if its body has no bounded
            # command (which is where the multiplication comes from).
            body = []
            for follow in lines[number:]:
                if follow.strip().startswith("done"):
                    break
                body.append(follow)
            unbounded = not any(
                _is_bounded(item) or item.strip().startswith("curl") for item in body
            )
            assert unbounded, (
                f"{path}:{number}: retry loop wraps a bounded command, so the wait "
                f"is rounds x timeout; use wait_until (READY_TIMEOUT) instead"
            )


def test_wait_helper_bounds_against_a_deadline() -> None:
    """``wait_until`` must derive a deadline, not count iterations."""
    for path in _shell_scripts():
        source = path.read_text(encoding="utf-8")
        assert "wait_until()" in source, f"{path}: no wall-clock wait helper"
        assert "READY_TIMEOUT=" in source, f"{path}: the wait bound must be named"
        assert "$(( $(date +%s) + READY_TIMEOUT ))" in source, (
            f"{path}: wait_until must compute a deadline from the clock"
        )


def test_suite_does_not_read_credentials_from_a_dotenv() -> None:
    """A deployed .env must not change what the tests see.

    ``make deploy`` writes a generated OWNER_PASSWORD and JWT_SECRET into .env.
    The suite asserts against fixed credentials, so without pinning them a run
    that deploys and then tests fails every login assertion with 401 — which
    reads as a broken auth layer rather than an environment leak.
    """
    source = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    for name in ("OWNER_PASSWORD", "OWNER_USERNAME", "JWT_SECRET"):
        assert f'os.environ["{name}"]' in source, (
            f"conftest must pin {name}; a deployed .env would otherwise leak in"
        )


def test_deploy_never_reports_a_credential_it_did_not_verify() -> None:
    """A deploy must not print an owner password that the platform rejects.

    The owner row is seeded once. A redeploy that regenerates ``.env`` therefore
    holds a password the database does not know, and printing it sends the
    operator after a credential that cannot log in. The script has to try the
    login first and, on failure, point at the reset tool instead.
    """
    source = (ROOT / "scripts" / "deploy_native.sh").read_text(encoding="utf-8")
    assert "auth/login" in source, (
        "deploy_native.sh must verify the owner credential before reporting it"
    )
    assert "reset_owner_password.py" in source, (
        "deploy_native.sh must tell the operator how to recover a stale owner password"
    )
    reset_tool = ROOT / "scripts" / "reset_owner_password.py"
    assert reset_tool.is_file(), f"missing {reset_tool}"


def test_deploy_heredoc_never_executes_a_comment() -> None:
    """The generated `.env` must not run commands hidden in its own comments.

    ``cat > .env <<EOF`` is an *unquoted* heredoc, so the shell still expands
    ``$(...)`` and backticks in it. A comment that named
    ``validate_production_settings`` in backticks therefore executed it as a
    command: the deploy printed "command not found" and, because the text was
    consumed, wrote a truncated comment into the operator's `.env`. Any
    backtick inside that heredoc is a latent command injection in a file that
    holds the JWT and owner secrets, so it must never appear.
    """
    source = (ROOT / "scripts" / "deploy_native.sh").read_text(encoding="utf-8")
    assert "cat > .env <<EOF" in source, "the .env heredoc moved; revisit this guard"
    body = source.split("cat > .env <<EOF", 1)[1].split("\nEOF", 1)[0]
    for number, line in enumerate(body.splitlines(), start=1):
        assert "`" not in line, (
            "backticks inside the .env heredoc run as a command and are eaten from "
            f"the file (line {number} of the heredoc): {line.strip()}"
        )
