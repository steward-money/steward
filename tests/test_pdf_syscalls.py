"""The PDF child's seccomp filter, number by number (the 0.1.0 gate's ARG-1, ARG-2, ARG-3, ARG-6, ARG-7). The class:
a syscall the filter never names is let through. The guard: every number of each machine's pinned table has one class,
anything past the table answers ENOSYS, and each machine's program is run here through a small cBPF interpreter so each
verdict is checked without a kernel. Then the confined child tries the escapes for real, on x86_64 and on arm64, and
what strace saw the confined reader call on each is held to the filter's classes."""
import dataclasses
import hashlib
import json
import os
import signal
import struct
import subprocess
import sys
import threading
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from steward_pdf import confine as C
from steward_pdf import sandbox as S
from tests.pdf_trace import listed
from tests.test_pdf_tables import TABLES, pinned

PID, PPID = 4242, 4241
ALLOW, EPERM, ENOSYS, KILL = C.RET_ALLOW, C.EPERM, C.ENOSYS, C.RET_KILL_PROCESS
MACHINES = sorted(C.MACHINES)
PROG = {name: C.program(PID, m) for name, m in C.MACHINES.items()}
AUDIT_ARCH_I386, AUDIT_ARCH_ARM = 0x40000003, 0x40000028
X86_64_PROGRAM = "0b0cc3161aded2924c3a5859bcac17b3a0e815818061008141c2f9b8d2c8cb18"   # main at 96629046, pid 4242


def run(prog, nr: int, args=(), arch: int = C.X86_64.audit_arch) -> int:
    """Classic BPF as the kernel runs a seccomp filter, for the instructions confine emits: the verdict."""
    a = [*args, *[0] * (6 - len(args))]
    data = struct.pack("<IIQ6Q", nr & 0xFFFFFFFF, arch, 0, *(x & (2 ** 64 - 1) for x in a))
    pc, acc = 0, 0
    while True:
        assert 0 <= pc < len(prog), "ran off the program"
        code, jt, jf, k = prog[pc]
        assert jt <= 255 and jf <= 255
        if code == 0x20:
            acc = struct.unpack_from("<I", data, k)[0]
            pc += 1
        elif code in (0x15, 0x35, 0x45):
            hit = acc == k if code == 0x15 else acc >= k if code == 0x35 else bool(acc & k)
            pc += 1 + (jt if hit else jf)
        elif code == 0x54:                                                      # BPF_ALU|BPF_AND|BPF_K
            acc &= k
            pc += 1
        elif code == 0x06:
            return k
        else:
            raise AssertionError(f"opcode {code:#x}")


def verdict(machine: str, name_or_nr, args=(), arch=None) -> int:
    m = C.MACHINES[machine]
    nr = m.numbers[name_or_nr] if isinstance(name_or_nr, str) else name_or_nr
    return run(PROG[machine], nr, args, m.audit_arch if arch is None else arch)


def test_the_x86_64_program_is_byte_for_byte_what_shipped():
    """Keying the filter by machine changed nothing x86_64's kernel sees."""
    packed = b"".join(struct.pack("<HBBI", *ins) for ins in PROG["x86_64"])
    assert (len(PROG["x86_64"]), hashlib.sha256(packed).hexdigest()) == (438, X86_64_PROGRAM)


@pytest.mark.parametrize("machine", MACHINES)
def test_every_syscall_of_each_machine_is_classified(machine):
    """A number nobody classified is the gap fchmodat2 was: the pinned table and the filter's agree, every name has
    exactly one class, and the first number past the table is where ENOSYS starts."""
    m = C.MACHINES[machine]
    assert {nr: name for name, nr in m.numbers.items()} == pinned(TABLES[machine][0])
    classes = Counter([*C.allowed(m), *C.checked(m), *C.nosys(m), *C.denied(m)])
    assert sorted(n for n, k in classes.items() if k > 1) == []
    assert set(classes) == set(m.numbers)
    assert m.table_end == max(m.numbers.values()) + 1 == 470
    assert len(PROG[machine]) < 4096


def test_every_x86_64_syscall_is_classified():
    """Named in docs/CLAIMS.md (S6). Every name has exactly one class, whichever machine has it."""
    names = [*(n for g in C.ALLOW.values() for n in g), *C.CHECKED, *C.NOSYS, *(n for g in C.DENY.values() for n in g)]
    assert len(names) == len(set(names)) and set(names) == set(C.X86_64.numbers)
    assert set(C.AARCH64.numbers) <= set(names)                     # arm64 has no name x86_64 lacks (Proposed call 4)


@pytest.mark.parametrize("machine", MACHINES)
def test_each_class_gets_its_verdict(machine):
    m = C.MACHINES[machine]
    for names, want in ((C.allowed(m), ALLOW), (C.denied(m), EPERM), (C.nosys(m), ENOSYS)):
        assert [n for n in names if verdict(machine, n) != want] == []
    holes = set(range(m.table_end)) - set(m.numbers.values())
    assert holes and all(verdict(machine, nr) == EPERM for nr in holes)


@pytest.mark.parametrize("machine", MACHINES)
def test_a_number_past_the_table_answers_enosys_and_foreign_ones_kill(machine):
    m = C.MACHINES[machine]
    for nr in (*range(m.table_end, m.table_end + 64), 1000, 0x3FFFFFFF):
        assert verdict(machine, nr) == ENOSYS, nr
    for arch in (AUDIT_ARCH_I386, AUDIT_ARCH_ARM):
        assert verdict(machine, "getpid", arch=arch) == KILL
    high = verdict(machine, 0x40000000 | m.numbers["getpid"])
    assert high == (KILL if m.x32_bit else ENOSYS)                # x32 on x86_64; just a number past the table on arm64


def test_a_filter_on_the_other_machines_kernel_kills():
    """Review Focus 1: an x86_64 image emulated on an ARM computer installs x86_64's filter on an arm64 kernel. Every
    call then dies, so the child never reads a PDF there."""
    for mine, other in (("x86_64", "aarch64"), ("aarch64", "x86_64")):
        arch = C.MACHINES[other].audit_arch
        assert {verdict(mine, nr, arch=arch) for nr in range(0, 480)} == {KILL}


def test_arm64s_filter_built_from_x86_64s_numbers_would_let_execve_through():
    """The mistake this project must not make, shown once: x86_64's table under arm64's arch allows arm64's execve
    (221 is x86_64's fadvise64) and its socket (198 is x86_64's lremovexattr, denied, but 41, x86_64's socket, is
    arm64's pivot_root). The real arm64 program refuses both."""
    wrong = C.program(PID, dataclasses.replace(C.AARCH64, numbers=C.X86_64.numbers, x32_bit=None))
    execve = C.AARCH64.numbers["execve"]
    assert run(wrong, execve, arch=C.AARCH64.audit_arch) == ALLOW
    assert verdict("aarch64", "execve") == EPERM and verdict("aarch64", "socket") == EPERM


SHARED = sorted(set(C.X86_64.numbers) & set(C.AARCH64.numbers))
ARGS = st.lists(st.one_of(st.integers(0, 2 ** 64 - 1), st.sampled_from(
    [0, 1, 2, PID, PPID, C.CLONE_PTHREAD, 0o100, 0o1000, 0o2000, *C.FCNTL_ALLOWED.values(), *C.FCNTL_REFUSED.values(),
     *C.IOCTL_ALLOWED.values(), *C.IOCTL_ESCAPES.values(), *C.PRCTL_ALLOWED.values(), *C.PRCTL_REFUSED.values()])),
    min_size=6, max_size=6)


@settings(max_examples=2000, deadline=None)
@given(name=st.sampled_from(SHARED), args=ARGS)
def test_a_call_both_machines_have_gets_one_verdict_whatever_its_arguments(name, args):
    """How the allowlist maps: by name. The same call with the same arguments is judged the same on both processors."""
    assert verdict("x86_64", name, args) == verdict("aarch64", name, args)


def test_the_write_flags_and_o_tmpfile_are_each_machines_own():
    assert C.WRITE_FLAGS == 0o3103 == os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    assert (C.o_tmpfile(C.X86_64), C.o_tmpfile(C.AARCH64)) == (0o20200000, 0o20040000)
    here = C.MACHINES.get(os.uname().machine)
    if here is not None:                                            # this machine's own value, from its own libc
        assert (here.o_directory, C.o_tmpfile(here)) == (os.O_DIRECTORY, os.O_TMPFILE)


def _present(machine: str, names: list[str]) -> list[str]:
    """names that machine's table holds: arm64 never had open, readlink, mknod, utime, utimes, futimesat, fork or
    vfork."""
    got = [n for n in names if n in C.MACHINES[machine].numbers]
    assert got
    return got


@pytest.mark.parametrize("machine", MACHINES)
def test_the_calls_the_gate_found_let_through_are_refused(machine):
    """ARG-3 and ARG-7 by name: metadata calls Landlock doesn't cover, the new mount API, SysV IPC and POSIX queues,
    and scheduling another process."""
    found = """fchmodat2 mknod mknodat utime utimes futimesat utimensat setxattr lsetxattr fsetxattr getxattr lgetxattr
        fgetxattr listxattr llistxattr flistxattr removexattr lremovexattr fremovexattr setxattrat getxattrat
        listxattrat removexattrat open_tree move_mount fsopen fsconfig fsmount fspick mount_setattr open_tree_attr
        shmget shmat shmctl shmdt semget semop semctl semtimedop msgget msgsnd msgrcv msgctl mq_open mq_unlink
        mq_timedsend mq_timedreceive mq_notify mq_getsetattr ioprio_set file_setattr""".split()
    assert [n for n in _present(machine, found) if verdict(machine, n) != EPERM] == []


def _cases(m: C.Machine) -> list[tuple]:
    """(name, args, verdict) for the CHECKED calls, with m's own O_TMPFILE."""
    return [
        ("fcntl", (0, 1), ALLOW), ("fcntl", (0, 2, 1), ALLOW), ("fcntl", (0, 3), ALLOW),
        ("fcntl", (0, 4, 2048), ALLOW),
        ("fcntl", (0, 1030, 3), ALLOW),                                                  # F_DUPFD_CLOEXEC
        *(("fcntl", (0, v, PPID), EPERM) for v in C.FCNTL_REFUSED.values()),           # F_SETOWN, F_SETSIG, ... (ARG-2)
        ("fcntl", (1, 1031, 1 << 20), EPERM),                                            # F_SETPIPE_SZ
        *(("ioctl", (0, v), ALLOW) for v in C.IOCTL_ALLOWED.values()),                  # TCGETS (isatty), ...
        *(("ioctl", (0, v), EPERM) for v in C.IOCTL_ESCAPES.values()),                  # FIOSETOWN, TIOCSTI, ...
        ("ioctl", (0, 0x40086602), EPERM),                                               # FS_IOC_SETFLAGS: chattr
        ("ioctl", (0, 0x401C5820), EPERM),                                               # FS_IOC_FSSETXATTR
        ("ioctl", (0, 0x5401 | (1 << 32)), ALLOW),                                       # the kernel reads 32 bits
        ("ioctl", (0, 0), EPERM), ("ioctl", (0, 0x5402), EPERM),                         # TCSETS: not on the list
        *(("prctl", (v,), ALLOW) for v in C.PRCTL_ALLOWED.values()),                    # PR_GET_PDEATHSIG, ...
        *(("prctl", (v, 0), EPERM) for v in C.PRCTL_REFUSED.values()),                # PR_SET_PDEATHSIG, PR_SET_PTRACER
        ("prctl", (15,), EPERM), ("prctl", (C.PR_GET_SECCOMP | (1 << 32),), ALLOW),  # PR_SET_NAME; the option is an int
        ("prctl", (0x59616D61, 0xFFFFFFFF), EPERM),                                      # PR_SET_PTRACER_ANY
        # arm64's PR_SVE_SET_VL, PR_PAC_RESET_KEYS, PR_SET_TAGGED_ADDR_CTRL, PR_SME_SET_VL and
        # PR_SET_SHADOW_STACK_STATUS: processor state a taken-over child has no business changing
        ("prctl", (50,), EPERM), ("prctl", (54,), EPERM), ("prctl", (55,), EPERM), ("prctl", (63,), EPERM),
        ("prctl", (75,), EPERM),
        ("setpriority", (0, 0, 19), ALLOW), ("setpriority", (0, PPID, 19), EPERM), ("setpriority", (1, 0, 19), EPERM),
        ("setpriority", (2, 0, 19), EPERM),
        ("sched_setaffinity", (0,), ALLOW), ("sched_setaffinity", (PPID,), EPERM), ("sched_setparam", (PPID,), EPERM),
        ("sched_setscheduler", (PPID,), EPERM), ("sched_setattr", (PPID,), EPERM),
        ("kill", (PID, 0), ALLOW), ("kill", (PPID, 9), EPERM), ("kill", (0, 9), EPERM), ("kill", (-PID, 9), EPERM),
        ("tgkill", (PID, PID, 10), ALLOW), ("tgkill", (PPID, PPID, 10), EPERM), ("rt_sigqueueinfo", (PPID, 10), EPERM),
        ("tkill", (PID, 0), ALLOW), ("tkill", (PPID, 9), EPERM),                      # tkill names a tid: only the main
        #                                                                                 thread's (glibc signals with tgkill)
        ("prlimit64", (0, 4), ALLOW), ("prlimit64", (PPID, 4), EPERM),
        ("clone", (0x003D0F00,), ALLOW),                                                 # glibc's pthread_create flags
        ("clone", (0x01200011,), EPERM),                                                 # fork's: a new process
        ("clone", (C.CLONE_THREAD | 0x10000000,), EPERM),                             # a thread in a new user namespace
        ("clone", (0x003D0F00 | 0x00008000,), EPERM),                                    # CLONE_PARENT
        ("clone", (0x003D0F00 | 0x00004000,), EPERM),                                    # CLONE_VFORK
        ("clone", (0x003D0F00 | 0x00001000,), EPERM),                                    # CLONE_PIDFD
        ("clone", (0x003D0F00 | 0x80,), EPERM),                                      # CLONE_NEWTIME's bit: CSIGNAL here
        ("clone", (0x003D0F00 | 17,), EPERM),                                            # an exit signal (SIGCHLD)
        ("clone", (0x003D0F00 | (1 << 32),), EPERM),                                     # the high half
        ("clone", (0x003D0F00 | 0x00400000,), EPERM),                                    # CLONE_DETACHED: not glibc's
        ("clone", (C.CLONE_VM | C.CLONE_FS | C.CLONE_FILES,), EPERM),              # shared memory, no thread: a process
        ("clone", (C.CLONE_THREAD,), EPERM), ("clone", (0,), EPERM),
        ("open", (0, os.O_RDONLY), ALLOW), ("open", (0, os.O_WRONLY), EPERM), ("openat", (-100, 0, os.O_RDONLY), ALLOW),
        ("openat", (-100, 0, os.O_RDONLY | os.O_CREAT), EPERM), ("openat", (-100, 0, os.O_APPEND), EPERM),
        ("openat", (-100, 0, C.o_tmpfile(m) | os.O_RDWR), EPERM),
        ("openat", (-100, 0, C.o_tmpfile(m) | os.O_WRONLY), EPERM),
        ("openat", (-100, 0, C.o_tmpfile(m)), ALLOW),                                    # read-only O_TMPFILE: EINVAL
    ]


@pytest.mark.parametrize("machine, name, args, want", [
    (machine, *case) for machine in MACHINES for case in _cases(C.MACHINES[machine])
    if case[0] in C.MACHINES[machine].numbers])                                          # arm64 has no open
def test_checked_calls_by_their_arguments(machine, name, args, want):
    assert verdict(machine, name, args) == want


def _ioc(direction: int, kind: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (kind << 8) | nr


@pytest.mark.parametrize("machine", MACHINES)
def test_ioctl_lets_through_only_the_listed_commands(machine):
    """ioctl was a denylist of six commands, so FS_IOC_SETFLAGS (chattr), FS_IOC_FSSETXATTR and every other command
    nobody listed passed. Swept over the terminal, file-attribute, xfs, socket and btrfs command families, in each
    direction and size, only IOCTL_ALLOWED gets through."""
    allowed = set(C.IOCTL_ALLOWED.values())
    commands = {_ioc(d, kind, nr, size) for kind in (ord("T"), ord("f"), ord("X"), ord("v"), 0x89, 0x94)
                for nr in range(64) for d, size in ((0, 0), (1, 4), (1, 8), (2, 4), (2, 8), (2, 44), (3, 8))}
    commands |= allowed | {0x5401 + i for i in range(0x60)} | {0x8901 + i for i in range(0x60)}
    passed = {cmd for cmd in commands if verdict(machine, "ioctl", (0, cmd)) == ALLOW}
    assert passed == allowed


@pytest.mark.parametrize("machine", MACHINES)
def test_the_second_round_found_let_through_are_refused(machine):
    """Argon's second round by name: readlink reads a link's target past the wall; landlock_* and seccomp were left on
    after setup; the deadline's timer could be moved or deleted."""
    found = """readlink readlinkat seccomp landlock_create_ruleset landlock_add_rule landlock_restrict_self timer_create
        timer_settime timer_delete""".split()
    assert [n for n in _present(machine, found) if verdict(machine, n) != EPERM] == []


@pytest.mark.parametrize("machine", MACHINES)
def test_fcntl_and_prctl_let_through_only_their_lists(machine):
    """fcntl and prctl were denylists, so F_SETPIPE_SZ, PR_SET_PTRACER, PR_SET_MEMORY_MERGE, PR_SCHED_CORE and every
    command or option nobody listed passed. Swept, only FCNTL_ALLOWED and PRCTL_ALLOWED get through."""
    fcntl = {cmd for cmd in [*range(2048), *C.FCNTL_REFUSED.values()] if verdict(machine, "fcntl", (0, cmd)) == ALLOW}
    assert fcntl == set(C.FCNTL_ALLOWED.values())
    options = [*range(128), *C.PRCTL_REFUSED.values(), 0x59616D61, 0x53564D41, 0x41555856, 1 << 31]
    prctl = {opt for opt in options if verdict(machine, "prctl", (opt,)) == ALLOW}
    assert prctl == set(C.PRCTL_ALLOWED.values())


@pytest.mark.parametrize("machine", MACHINES)
def test_clone_lets_through_only_glibcs_pthread_flags(machine):
    """clone checked only that CLONE_THREAD was set and no namespace flag was, so CLONE_PARENT, CLONE_VFORK, CLONE_PIDFD,
    an exit signal and the high half passed. Now glibc's set passes, and adding any one other bit, or dropping CLONE_VM,
    CLONE_SIGHAND or CLONE_THREAD, is refused."""
    glibc = C.CLONE_PTHREAD
    assert glibc == 0x003D0F00 and verdict(machine, "clone", (glibc,)) == ALLOW
    for bit in range(64):
        if not glibc & (1 << bit):
            assert verdict(machine, "clone", (glibc | (1 << bit),)) == EPERM, bit
    for needed in (C.CLONE_VM, C.CLONE_SIGHAND, C.CLONE_THREAD):
        assert verdict(machine, "clone", (glibc & ~needed,)) == EPERM, needed


# ---- the confined child, for real (this machine has seccomp and Landlock: tests/test_pdf_wall.py)

HERE = C.MACHINES.get(os.uname().machine)       # None on a machine with no table; the marked tests skip there

FIXTURES = Path(__file__).parent / "fixtures"


CONFINED_CALLS = {"aarch64": 17, "x86_64": 18}  # how many calls each machine's confined trace listed


def observed(machine: str) -> tuple[set[str], set[tuple[str, str]]]:
    return listed((FIXTURES / f"pdf_observed_{machine}.txt").read_text())


@pytest.mark.parametrize("machine", MACHINES)
def test_everything_the_reader_was_seen_to_call_is_let_through(machine):
    """The list is strace's, from the real confined child on a real kernel of that machine (`python -m tests.pdf_trace
    confined`; pdf-sandbox.yml checks arm64's on every run). Every call on it is one the filter allows outright or by
    its arguments. No read met a refusal: the reader starts no thread, so not even clone3's ENOSYS, the one refusal a
    list may ever hold."""
    m = C.MACHINES[machine]
    calls, refused = observed(machine)
    # These files are the confined lists, so the count is each machine's confined count, exactly: the unconfined
    # reader's calls and prctl, which the child uses to read its own seccomp mode (x86_64 has stat besides). The old
    # floor of 16 was the unconfined arm64 count, and a fixture that had lost a line still passed it. A new trace that
    # changes a list changes its number here in the same commit.
    assert len(calls) == CONFINED_CALLS[machine], sorted(calls)
    assert {"read", "write", "mmap", "openat", "close", "futex", "exit_group", "prctl"} <= calls
    assert calls <= set(m.numbers), sorted(calls - set(m.numbers))
    assert calls <= {*C.allowed(m), *C.checked(m), *C.nosys(m)}, sorted(calls & set(C.denied(m)))
    assert calls & set(C.nosys(m)) <= {"clone3"} and refused <= {("clone3", "ENOSYS")}
    assert {name for name, _ in refused} <= calls
    assert [n for n in calls & set(C.allowed(m)) if verdict(machine, n) != ALLOW] == []


def test_arm64s_list_holds_no_call_arm64_doesnt_have():
    """A list copied from x86_64's trace would carry open, stat or poll."""
    calls, _ = observed("aarch64")
    assert calls & {"open", "stat", "lstat", "poll", "access", "readlink", "getdents", "pipe", "dup2"} == set()
    assert {"openat", "newfstatat"} <= calls


def test_each_list_says_it_is_the_confined_childs():
    """Task 1's list came from a reader with no filter on. A list that proves the filter lets the reader through has to
    come from the child with its filter on, and its header says which run that was."""
    for machine in MACHINES:
        head = [ln for ln in (FIXTURES / f"pdf_observed_{machine}.txt").read_text().splitlines() if ln.startswith("#")]
        assert head and "tests.pdf_trace confined" in " ".join(head), machine
        assert "no filter" not in " ".join(head), machine


@pytest.mark.confined_child
def test_the_child_tries_each_escape_and_each_is_refused():
    """The selfcheck's escapes run inside the filter and the wall; unconfined, each succeeds or answers otherwise."""
    got = S.selfcheck()
    assert got["escapes"] == {**{k: "EPERM" for k in got["escapes"]}, "past_the_table": "ENOSYS"}
    need = {"fcntl_setown", "fchmodat2", "mknodat", "utimensat", "setxattr", "shmget", "msgget", "mq_open",
            "setpriority_parent", "prctl_pdeathsig", "ioctl_fs_ioc_setflags", "ioctl_fs_ioc_fssetxattr",
            "prctl_ptracer", "prctl_memory_merge", "prctl_subreaper", "prctl_sched_core_parent", "fcntl_setpipe_sz",
            "o_tmpfile", "readlinkat", "seccomp", "landlock_create_ruleset", "timer_settime_deadline",
            "timer_delete_deadline"}
    need |= {"readlink"} & set(HERE.numbers)                        # arm64's table has no readlink, only readlinkat
    assert need <= set(got["escapes"])
    assert got["pdeathsig"] == signal.SIGKILL                       # ARG-1: it dies with its parent, and can't undo it
    # its own SIGKILL clock, set before the filter, still there after the probes tried to move and delete it
    assert 0 < got["deadline_after"] <= got["deadline"] <= S.DEADLINE_S
    # clone: a thread with glibc's flags, nothing else (each would be EINVAL unconfined: no CLONE_VM)
    assert {k: got["probes"][k] for k in ("thread", "clone3", "clone_newuser", "clone_parent", "clone_exit_signal",
                                          "clone_high_half")} == {"thread": "ok", "clone3": "ENOSYS",
                                                                  **dict.fromkeys(("clone_newuser", "clone_parent",
                                                                                   "clone_exit_signal",
                                                                                   "clone_high_half"), "EPERM")}
    assert got["memfd"] == {"write": "EFBIG", "ftruncate": "EPERM", "size": 0}   # RLIMIT_FSIZE 0 keeps it empty


def _orphan(tmp_path, args: list[str]) -> int:
    """The child started as a parent that died at once leaves it: nothing reads its stdout, and its stdin holds the
    whole input, already at its end."""
    r, w = os.pipe()
    os.close(r)
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-B", "-m", S.MODULE, *args], stdin=subprocess.PIPE, stdout=w,
                                stderr=subprocess.DEVNULL, env={}, cwd=tmp_path, close_fds=True)
    finally:
        os.close(w)
    proc.stdin.write(S.canary_pdf())
    proc.stdin.close()
    return proc.wait()


def test_a_child_whose_parent_is_already_gone_kills_itself(tmp_path):
    """Argon's PDEATHSIG race: a parent that dies before the child asks for PR_SET_PDEATHSIG never sends it, and the
    PDF may already sit whole in the stdin pipe. The child checks that something still reads its stdout and sends
    itself SIGKILL when nothing does, before it reads stdin. Without the check it reads the PDF and fails only on the
    write (exit 1 or 120)."""
    assert _orphan(tmp_path, []) == -signal.SIGKILL
    assert _orphan(tmp_path, ["--confined"]) == -signal.SIGKILL


DEADLINE = """
import os, signal
from steward_pdf import confine
never_r, never_w = os.pipe()          # both ends held here, so the read below never returns: only the kill ends it
confine.deadline(1)
confine.install()
assert confine.probe_escapes(os.getppid())["timer_delete_deadline"] == "EPERM"
signal.pthread_sigmask(signal.SIG_BLOCK, set(signal.Signals) - {signal.SIGKILL, signal.SIGSTOP})
os.read(never_r, 1)
"""


@pytest.mark.confined_child
def test_the_deadline_kills_a_child_that_blocks_every_signal(tmp_path):
    """The child's own clock: a taken-over child can't delete the timer, and blocking every signal doesn't stop
    SIGKILL. Here the deadline is 1 s and the child then blocks on a read that never returns: the kill ends it."""
    proc = subprocess.run([sys.executable, "-I", "-B", "-c", DEADLINE], cwd=tmp_path, env={}, capture_output=True,
                          timeout=60, check=False)
    assert proc.returncode == -signal.SIGKILL, proc.stderr


@pytest.mark.confined_child
def test_a_confined_child_cant_signal_its_parent_through_a_files_owner(tmp_path):
    """ARG-2 as triage ran it: the child makes the parent the owner of its stdin with SIGUSR1 and O_ASYNC; the parent
    then writes to that pipe. Let through, the kernel signals the parent during the write."""
    got = []
    old = signal.signal(signal.SIGUSR1, lambda *_a: got.append(1))
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-B", "-m", S.MODULE, "--selfcheck", "sigio"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={},
                                cwd=tmp_path, close_fds=True)
        assert proc.stdout.readline() == b"ready\n"
        proc.stdin.write(b"x" * 4096)
        proc.stdin.flush()
        proc.stdin.close()
        rest = proc.stdout.read()
        assert proc.wait() == 0
    finally:
        signal.signal(signal.SIGUSR1, old)
    assert (got, json.loads(rest)) == ([], {"F_SETOWN": "EPERM", "F_SETSIG": "EPERM", "O_ASYNC": "ok"})


@pytest.mark.confined_child
def test_metadata_calls_cant_touch_a_file_outside_the_childs_folder(tmp_path):
    """ARG-3 as triage ran it: fchmodat2 changed a 0600 file outside the folder to 0644 with the wall up. Landlock
    doesn't govern chmod, utime or xattr, so only the filter stands in the way."""
    key = tmp_path / "steward.key"
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    os.utime(key, (1_000_000_000, 1_000_000_000))
    before = key.stat()
    out, code, _ = S._run(["--selfcheck", "outside", str(key)], b"", subprocess.Popen, threading.Timer, S.WALL_S,
                          S.OUT_CAP)
    want = {"fchmodat2": "EPERM", "fchmodat": "EPERM", "utimensat": "EPERM", "setxattr": "EPERM",
            "newfstatat": "ok", "open": "EACCES"}                   # the stated limit: a stat answers outside the
    #                                                                 wall, an open doesn't
    want |= {name: "EPERM" for name in ("chmod", "readlink") if name in HERE.numbers}
    assert code == 0 and json.loads(out) == want
    after = key.stat()
    assert (after.st_mode, after.st_mtime_ns) == (before.st_mode, before.st_mtime_ns)
    assert os.listxattr(key) == []


class Broken:
    """A child's stdin whose reader went away: every write breaks, and so does the flush on close."""
    def __init__(self):
        self.closed = False

    def write(self, _b):
        raise BrokenPipeError()

    def close(self):
        self.closed = True
        raise BrokenPipeError()


def test_the_feeder_closes_the_pipe_when_the_child_stops_reading():
    """ARG-6 (1): a broken pipe skipped close(), leaving the fd to the garbage collector."""
    stream = Broken()
    S._feed(stream, b"x" * 10)
    assert stream.closed
