"""What the manager asks the gateway of its own project, through `exec`: the only module that hands the engine a GW_*
command (a test scans for any other).

Each is a fixed ExecCmd whose RUNS_IN is "gateway", run in the container labelled as this window's gateway and no
other. Its answers are untrusted: one line of JSON, or a BadAnswer that says nothing of what the gateway printed. Input
goes only to a command in TAKES_INPUT (set-key, given the Claude key), on its standard input, and that command's
output is never read: the exit code alone comes back. Nothing here logs."""
from steward_manager.engine import RUNS_IN, TAKES_INPUT, Container, Engine, EngineError, ExecCmd
from steward_manager.steward_exec import BadAnswer, find_service, one_line

TIMEOUT_S = 30


class NoGateway(Exception):
    """The gateway of the manager's own project isn't running, so nothing was asked."""


def find_gateway(engine: Engine) -> Container | None:
    """The gateway's container in the project the manager made, when it is running."""
    c = find_service(engine, "gateway")
    return c if c is not None and c.state == "running" else None


def _gateway_command(cmd: object, *, takes_input: bool) -> ExecCmd:
    if not isinstance(cmd, ExecCmd) or RUNS_IN[cmd] != "gateway" or (cmd in TAKES_INPUT) is not takes_input:
        raise TypeError("only a gateway command is run in the gateway" + (", and input goes only to set-key"
                                                                          if takes_input else ""))
    return cmd


def _running(engine: Engine) -> Container:
    c = find_gateway(engine)
    if c is None:
        raise NoGateway()
    return c


def ask(engine: Engine, cmd: ExecCmd, *, timeout_s: float = TIMEOUT_S) -> tuple[int, object]:
    """Run `cmd` in the gateway: its exit code and the one line of JSON it printed. TypeError for a command that isn't
    the gateway's or that takes input; NoGateway when it isn't running; BadAnswer when Docker refused or the output
    isn't one line of JSON."""
    _gateway_command(cmd, takes_input=False)
    c = _running(engine)
    try:
        r = engine.exec(c.id, cmd, timeout_s=timeout_s)
    except EngineError:
        raise BadAnswer("Docker couldn't ask the gateway") from None
    try:
        return r.code, one_line(r.stdout)
    except BadAnswer:
        raise BadAnswer("The gateway's answer couldn't be used") from None


def give(engine: Engine, cmd: ExecCmd, data: bytes) -> int:
    """Run `cmd`, one that takes input, in the gateway with `data` on its standard input and nowhere else: its exit
    code. What it printed is dropped unread. TypeError for any other command or input that isn't bytes; NoGateway when
    it isn't running; BadAnswer when Docker refused."""
    _gateway_command(cmd, takes_input=True)
    if not isinstance(data, bytes):
        raise TypeError("input is bytes")
    c = _running(engine)
    try:
        return engine.exec_stdin(c.id, cmd, data).code
    except EngineError:
        raise BadAnswer("Docker couldn't give the gateway its input") from None
