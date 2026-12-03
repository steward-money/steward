"""The pinned syscall tables, checked against three things that don't share a source: numbers typed here from the
kernel's generic table, the kernel headers of the machine running the tests, and the running kernel itself. The class:
a table built for one processor and used on another. On arm64, x86_64's 59 (execve) is pipe2 and its 41 (socket) is
pivot_root; arm64's 221 (execve) is x86_64's fadvise64, which the filter allows."""
import ctypes
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from steward_pdf import aarch64, x86_64

FIXTURES = Path(__file__).parent / "fixtures"
TABLES = {"x86_64": ("syscall_64.tbl", x86_64.NUMBERS), "aarch64": ("syscall_aarch64.tbl", aarch64.NUMBERS)}
ANCHORS = {"io_setup": 0, "getcwd": 17, "dup": 23, "dup3": 24, "fcntl": 25, "ioctl": 29, "mknodat": 33, "unlinkat": 35,
           "renameat": 38, "umount2": 39, "mount": 40, "pivot_root": 41, "fchmodat": 53, "openat": 56, "close": 57,
           "pipe2": 59, "getdents64": 61, "lseek": 62, "read": 63, "write": 64, "ppoll": 73, "readlinkat": 78,
           "newfstatat": 79, "fstat": 80, "utimensat": 88, "exit": 93, "exit_group": 94, "futex": 98,
           "timer_create": 107, "timer_settime": 110, "timer_delete": 111, "ptrace": 117, "kill": 129, "tgkill": 131,
           "rt_sigaction": 134, "rt_sigreturn": 139, "setpriority": 140, "prctl": 167, "getpid": 172, "getppid": 173,
           "getuid": 174, "gettid": 178, "socket": 198, "connect": 203, "brk": 214, "munmap": 215, "clone": 220,
           "execve": 221, "mmap": 222, "mprotect": 226, "wait4": 260, "prlimit64": 261, "seccomp": 277,
           "getrandom": 278, "memfd_create": 279, "bpf": 280, "execveat": 281, "statx": 291, "rseq": 293,
           "io_uring_setup": 425, "clone3": 435, "openat2": 437, "faccessat2": 439, "landlock_create_ruleset": 444,
           "landlock_add_rule": 445, "landlock_restrict_self": 446, "memfd_secret": 447, "fchmodat2": 452,
           "file_setattr": 469}
LEGACY = """open stat lstat access pipe dup2 poll select epoll_create epoll_wait eventfd signalfd inotify_init fork vfork
    creat unlink rename mkdir rmdir link symlink readlink chmod chown lchown utime utimes futimesat getdents getpgrp
    alarm pause time arch_prctl mknod uselib ustat sysfs _sysctl modify_ldt iopl ioperm""".split()


def pinned(name: str) -> dict[int, str]:
    rows = (ln.split("\t") for ln in (FIXTURES / name).read_text().splitlines() if ln and not ln.startswith("#"))
    return {int(nr): n for nr, n in rows}


@pytest.mark.parametrize("machine", sorted(TABLES))
def test_each_module_is_its_pinned_table(machine):
    fixture, numbers = TABLES[machine]
    assert {nr: name for name, nr in numbers.items()} == pinned(fixture)
    assert len(set(numbers.values())) == len(numbers)


def test_the_arm64_table_is_arm64s():
    got = aarch64.NUMBERS
    assert {name: got.get(name) for name in ANCHORS} == ANCHORS
    assert [name for name in LEGACY if name in got] == []
    assert max(got.values()) == 469
    holes = set(range(470)) - set(got.values())
    assert set(range(244, 260)) <= holes and set(range(295, 424)) <= holes


def test_from_424_up_the_two_tables_are_one():
    """Since Linux 5.1 every new call has one number on every processor. A table cut short, or shifted, breaks this."""
    high = lambda numbers: {name: nr for name, nr in numbers.items() if nr >= 424}  # noqa: E731
    assert high(aarch64.NUMBERS) == high(x86_64.NUMBERS)


def test_a_table_of_the_other_machines_numbers_would_be_caught():
    """What this file exists to stop: x86_64's numbers under arm64's name fail the anchors at once."""
    assert [n for n, nr in ANCHORS.items() if nr < 424 and x86_64.NUMBERS.get(n) == nr] == []
    assert aarch64.NUMBERS["execve"] == x86_64.NUMBERS["fadvise64"] == 221


def _header_numbers() -> dict[str, int]:
    """__NR_<name> as this machine's kernel headers give it, through the C preprocessor."""
    out = subprocess.run(["cc", "-E", "-dM", "-x", "c", "-"], input="#include <sys/syscall.h>\n", text=True,
                         capture_output=True, check=True).stdout
    macros = dict(re.findall(r"^#define (__NR(?:3264)?_\w+) (\S+)$", out, re.M))
    got = {}
    for macro, value in macros.items():
        value = macros.get(value, value)                            # __NR_fcntl is __NR3264_fcntl on arm64
        if macro.startswith("__NR_") and value.isdigit():
            got[macro[5:]] = int(value)
    return got


def test_the_pinned_table_agrees_with_this_machines_kernel_headers():
    """The runner's headers are older than 6.18, so they hold fewer calls; every one they share must have our number."""
    machine = os.uname().machine
    if machine not in TABLES or shutil.which("cc") is None:
        pytest.skip("no pinned table for this machine, or no C compiler")
    numbers, headers = TABLES[machine][1], _header_numbers()
    shared = sorted(set(numbers) & set(headers))
    assert len(shared) >= 250 and {"getpid", "openat", "seccomp", "clone", "execve"} <= set(shared)
    assert {n: headers[n] for n in shared} == {n: numbers[n] for n in shared}


GENERIC_HEADER = Path("/usr/include/asm-generic/unistd.h")
# What arch/arm64/include/uapi/asm/unistd.h defined before it included the generic header (Linux 5.x to 6.10), on a
# 64-bit long and with no __SYSCALL_COMPAT: arm64's 64-bit ABI.
ARM64_WANTS = frozenset({"__ARCH_WANT_RENAMEAT", "__ARCH_WANT_NEW_STAT", "__ARCH_WANT_SET_GET_RLIMIT",
                         "__ARCH_WANT_TIME32_SYSCALLS", "__ARCH_WANT_SYS_CLONE3", "__ARCH_WANT_MEMFD_SECRET"})
ALIASED = {"fcntl": 25, "statfs": 43, "fstatfs": 44, "truncate": 45, "ftruncate": 46, "lseek": 62, "sendfile": 71,
           "newfstatat": 79, "fstat": 80, "mmap": 222, "fadvise64": 223}
NOT_CALLS = {"syscalls", "arch_specific_syscall"}                   # the table's length and its arch-private range


def _holds(condition: str, defined: set[str]) -> bool:
    """One #if of the generic header, as arm64's 64-bit ABI answers it. Only the forms the header uses: defined(X),
    __BITS_PER_LONG == or != a number, a leading !, joined by && and ||. Anything else fails rather than guesses."""
    def atom(text: str) -> bool:
        text = text.strip()
        if text.startswith("!") and not text.startswith("!="):
            return not atom(text[1:])
        if m := re.fullmatch(r"defined\s*\(\s*(\w+)\s*\)", text):
            return m[1] in defined
        m = re.fullmatch(r"__BITS_PER_LONG\s*(==|!=)\s*(\d+)", text)
        assert m, f"a condition this test can't read: {condition!r}"
        return (int(m[2]) == 64) == (m[1] == "==")
    return any(all(atom(a) for a in term.split("&&")) for term in condition.split("||"))


def generic_numbers(text: str) -> dict[str, int]:
    """__NR_<name> from the kernel's generic unistd.h as arm64's 64-bit ABI sees it: its #if blocks walked with arm64's
    wants, and __NR_fcntl and the like taken through their __NR3264_ names. No compiler: the file is only read."""
    macros: dict[str, str] = {}
    stack: list[bool] = []                                          # for each open #if: is this branch the live one
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S).replace("\\\n", " ")
    for line in text.splitlines():
        m = re.match(r"\s*#\s*(\w+)\s*(.*?)\s*$", line)
        if not m:
            continue
        word, rest = m.groups()
        known = ARM64_WANTS | set(macros)
        if word == "if":
            stack.append(_holds(rest, known))
        elif word in ("ifdef", "ifndef"):
            stack.append((rest in known) == (word == "ifdef"))
        elif word == "else":
            stack[-1] = not stack[-1]
        elif word == "endif":
            stack.pop()
        elif word == "define":
            if all(stack) and (d := re.fullmatch(r"(__NR(?:3264)?_\w+)\s+(\w+)", rest)):
                macros[d[1]] = d[2]
        elif word == "undef":
            if all(stack):
                macros.pop(rest, None)
        else:
            assert word == "include", f"a directive this test can't read: {line!r}"
    assert stack == []
    got = {}
    for macro, value in macros.items():
        value = macros.get(value, value)                            # __NR_fcntl is __NR3264_fcntl
        if macro.startswith("__NR_") and macro[5:] not in NOT_CALLS:
            got[macro[5:]] = int(value)
    return got


def test_the_arm64_table_agrees_with_the_kernels_generic_header_on_any_machine():
    """The second source for arm64's numbers that an x86_64 machine has too: the generic header, which arm64 takes whole
    and x86_64 only ships. The fixture and the module were typed by one hand from one file, so two rows swapped in both
    (splice 76 and linkat 37, say) pass every test that compares them with each other; the header was typed by the
    kernel's. It is older than 6.18 wherever the tests run, so it holds fewer calls: every one it has must be ours, by
    name and by number."""
    if not GENERIC_HEADER.is_file():
        pytest.skip(f"{GENERIC_HEADER} is absent: this machine has no kernel headers (linux-libc-dev) to check against")
    header, numbers = generic_numbers(GENERIC_HEADER.read_text()), aarch64.NUMBERS
    shared = sorted(set(header) & set(numbers))
    assert len(shared) >= 250 and {"getpid", "openat", "seccomp", "clone", "execve", "renameat", "getrlimit",
                                   "clone3"} <= set(shared)
    assert {n: header[n] for n in ALIASED} == ALIASED                # the __NR3264_ names came through
    assert {n: header[n] for n in shared} == {n: numbers[n] for n in shared}
    known = max(numbers.values())
    assert {n: nr for n, nr in header.items() if nr <= known and n not in numbers} == {}


def test_the_generic_header_is_read_as_arm64_reads_it():
    """The reader itself, on a header small enough to check by eye: the 64-bit side of each #if, the alias, the wants."""
    text = """
#if __BITS_PER_LONG == 32 || defined(__SYSCALL_COMPAT)
#define __NR_wrong 1
#else
#define __NR_right 2
#endif
#define __NR3264_fcntl 25
/* a comment
#define __NR_hidden 3 */
#ifdef __ARCH_WANT_RENAMEAT
#define __NR_renameat 38
#endif
#ifdef __ARCH_WANT_SYNC_FILE_RANGE2
#define __NR_sync_file_range2 84
#else
#define __NR_sync_file_range 84
#endif
#if defined(__ARCH_WANT_TIME32_SYSCALLS) || __BITS_PER_LONG != 32
#define __NR_futex 98
#endif
#define __NR_syscalls 99
#if __BITS_PER_LONG == 64 && !defined(__SYSCALL_COMPAT)
#define __NR_fcntl __NR3264_fcntl
#ifdef __NR3264_stat
#define __NR_stat __NR3264_stat
#endif
#else
#define __NR_fcntl64 __NR3264_fcntl
#endif
"""
    assert generic_numbers(text) == {"right": 2, "renameat": 38, "sync_file_range": 84, "futex": 98, "fcntl": 25}
    with pytest.raises(AssertionError, match="can't read"):
        generic_numbers("#if __GNUC__ > 4\n#endif\n")


def test_four_harmless_calls_by_number_answer_as_the_kernel_does():
    """The running kernel's own word: a wrong table calls something else (on arm64, x86_64's getpid is umount2)."""
    machine = os.uname().machine
    if machine not in TABLES:
        pytest.skip("no pinned table for this machine")
    numbers = TABLES[machine][1]
    fn = ctypes.CDLL(None, use_errno=True).syscall
    fn.restype = ctypes.c_long
    for name, want in (("getpid", os.getpid()), ("getppid", os.getppid()), ("getuid", os.getuid()),
                       ("getgid", os.getgid())):
        assert fn(ctypes.c_long(numbers[name])) == want, name
