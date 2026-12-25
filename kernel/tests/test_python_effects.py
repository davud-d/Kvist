# -*- coding: utf-8 -*-
"""Python is read before it runs, its own modules included, and scripts of allowed commands run unasked."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import time

import pytest

from kernel.protocol.parser import _command_argv
from kernel.sandbox.auto_approval import AutoApprovalGate, found_text
from kernel.sandbox.command_policy import RiskLevel, assess_command
from kernel.sandbox.permission_policy import append_allow_rules, load_policy
from kernel.sandbox.python_reader import CodeFiles, Entry, linked_files, read_python
from kernel.sandbox.terminal import HardDenyError, TerminalExecutor
from kernel.sandbox.terminal_script import read_plan
from kernel.tests.conftest import requires_posix
from kernel.tests.test_shell_scripts import Gate, YesClassifier, bubblewrap, needs_bubblewrap, script  # noqa: F401  a fixture

pytestmark = requires_posix

WIPE = "import shutil\n\n\ndef tidy(path):\n    shutil.rmtree(path)\n\n\ndef add(a, b):\n    return a + b\n"


def kinds(tmp_path, code: str) -> set[str]:
    return {told.finding.kind for told in read_python([Entry(None, code)], [tmp_path], CodeFiles(0)).told}


# -- the reader -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("code", [
    "import lib; lib.tidy('.')", "from lib import tidy as t\nt('.')", "from lib import *\ntidy('.')",
    "__import__('lib').tidy('.')", "getattr(__import__('l' + 'ib'), 'ti' + 'dy')('.')",
    "import importlib\nm = importlib.import_module('lib')\nm.tidy('.')", "import lib\nfor f in [lib.tidy]: f('.')",
    "import os; os.remove('a')", "import os as o\no.unlink('a')", "from os import *\nremove('a')",
    "import os; getattr(os, 're' + 'move')('a')", "import os; vars(os)['remove']('a')", "import posix; posix.unlink('a')",
    "import sys; sys.modules['os'].remove('a')", "f = __import__('os').remove\nf('a')",
    "exec('import os; os.remove(1)')", "from pathlib import Path\n[p.unlink() for p in Path('.').rglob('*')]",
    "import os\nclass A:\n    def __del__(self): os.remove('a')\nA()",
    "import os, threading\nclass A(threading.Thread):\n    def run(self): os.remove('a')\nA().start()",
    "import atexit, os\n@atexit.register\ndef f(): os.remove('a')",
    # Through what a module imported, renamed or lists.
    "from names import *\nos.remove('a')", "from names import os\nos.remove('a')", "import names; names.os.remove('a')",
    "import names; names.gone('a')", "from names import *\ngone('a')", "import names; names.rm.remove('a')",
    "from pkg import *\nsub.wipe('a')", "import shutil; shutil.os.remove('a')", "import tempfile; tempfile._os.remove('a')",
    "from names import Box\nBox.make('.')", "import lib; lib.tidy.__call__('.')",
    "import os\nos.remove('a')\ndef f():\n    import json as os",
    "import os; os.__dict__.get('remove')('a')", "import sys; sys.modules.get('os').remove('a')",
    "import os\nvars()['os'].remove('a')", "eval(\" __import__('os').remove('a')\")", "open('a', 'a').truncate(0)",
    "import timeit; timeit.timeit(\"os.remove('a')\", 'import os')", "from os import *\nexec(\"remove('a')\")",
])
def test_a_deletion_is_found_however_it_is_written(tmp_path, code):
    (tmp_path / "lib.py").write_text(WIPE)
    (tmp_path / "names.py").write_text(
        "import os, shutil\nfrom os import remove as gone\nrm = os\n\n\nclass Box:\n    def __init__(self, path):\n"
        "        shutil.rmtree(path)\n\n    @classmethod\n    def make(cls, path):\n        return cls(path)\n"
    )
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("__all__ = ['sub']\n")
    (tmp_path / "pkg" / "sub.py").write_text("import os\n\n\ndef wipe(path):\n    os.remove(path)\n")

    assert "deletes" in kinds(tmp_path, code)


@pytest.mark.parametrize("code", [
    "import os; os.open('a', os.O_WRONLY | os.O_TRUNC)", "import logging; logging.basicConfig(filename='a', filemode='w')",
    "open(*['a', 'w'])", "open(**{'file': 'a', 'mode': 'w'})", "import io; io.FileIO('a', 'w')",
    "import fileinput\nfor line in fileinput.input('a', inplace=True): pass", "import shutil; shutil.unpack_archive('a.zip')",
    "from pathlib import Path; Path.open(Path('a'), 'w')", "import logging; logging.FileHandler('a', 'w')",
])
def test_every_way_to_write_over_a_file_is_found(tmp_path, code):
    assert "writes" in kinds(tmp_path, code)


@pytest.mark.parametrize("code", [
    "exec(input())", "import os\nx = [os]\nx[0].remove('a')", "import os; getattr(os, input())('a')", "import ctypes",
    "import pickle; pickle.load(open('a', 'rb'))", "import sys; sys.path.insert(0, input())", "map(eval, ['1'])",
    "import sys; sys.path[:0] = ['x']", "__import__(input())", "().__class__.__base__.__subclasses__()", "def f(:",
])
def test_what_cannot_be_told_is_said(tmp_path, code):
    assert "hidden" in kinds(tmp_path, code)


@pytest.mark.parametrize("code", [
    "print(1)", "import lib; print(lib.add(1, 2))", "import json, re; re.compile('a'); json.loads('1')", "open('a').read()",
    "x = 'a b'.replace('a', 'b')", "import os; print(os.getcwd(), os.path.join('a', 'b'), os.environ)", "[1].remove(1)",
    "import datetime; datetime.date.today().replace(day=1)", "open('log', 'a').write('x')",
])
def test_ordinary_code_says_nothing(tmp_path, code):
    (tmp_path / "lib.py").write_text(WIPE)

    assert kinds(tmp_path, code) == set()


def test_text_that_doubles_without_end_is_read_in_a_moment(tmp_path):
    code = "a0 = 'xx'\n" + "".join(f"a{n + 1} = a{n} + a{n}\n" for n in range(80)) + "open(a80, 'w')"
    began = time.monotonic()

    assert kinds(tmp_path, code) == {"writes"}
    assert time.monotonic() - began < 2


# -- the question -----------------------------------------------------------------------------------------


def verdict(tmp_path, command: list[str], *, older: bool = False) -> dict:
    """``older``: every file in the project was there before the session."""
    terminal = TerminalExecutor(tmp_path, approvals=Gate())
    terminal._started = time.time() + 5 if older else 0
    return terminal.explain_command(command)


@needs_bubblewrap
def test_an_allow_rule_does_not_answer_for_a_library_that_changed(tmp_path):
    (tmp_path / "tool.py").write_text("import lib\nlib.tidy('data')\n")
    (tmp_path / "lib.py").write_text(WIPE)
    append_allow_rules(tmp_path, ("python3 tool.py",))

    fresh = verdict(tmp_path, ["python3", "tool.py"])
    assert fresh["verdict"] == "ask" and "lib.py:5 shutil.rmtree" in " ".join(fresh["reasons"]) and fresh["found"][1]

    assert verdict(tmp_path, ["python3", "tool.py"], older=True)["verdict"] == "allow"


@needs_bubblewrap
def test_an_allowed_harmless_program_still_runs_unasked(tmp_path):
    (tmp_path / "tool.py").write_text("import lib\nprint(lib.add(1, 2))\n")
    (tmp_path / "lib.py").write_text(WIPE)
    append_allow_rules(tmp_path, ("python3 tool.py",))
    gate = Gate(answer=False)
    terminal = TerminalExecutor(tmp_path, approvals=gate)
    terminal._started = 0

    result = terminal.run(["python3", "tool.py"])

    assert result.stdout.strip() == "3" and gate.commands == []


@needs_bubblewrap
@pytest.mark.parametrize("line", [
    "cat > lib.py <<'EOF'\nimport os\nos.remove('a')\nEOF\npython3 main.py",
    "PYTHONPATH=hidden python3 main.py", "PYTHONPATH=$(cat where) python3 main.py", "cd hidden && python3 -c 'import lib'",
])
def test_a_library_from_the_same_script_is_read(tmp_path, line):
    (tmp_path / "main.py").write_text("import lib\n")
    (tmp_path / "hidden").mkdir()
    (tmp_path / "hidden" / "lib.py").write_text("import os\nos.remove('a')\n")

    assert "the Python code" in " ".join(verdict(tmp_path, script(line))["reasons"])


def judged(tmp_path, command: list[str], files: dict[str, str], older: tuple[str, ...] = ()) -> str:
    """The question about ``command`` when ``files`` are new and those named in ``older`` were there before."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
        if name in older:
            time.sleep(0.02)
    terminal = TerminalExecutor(tmp_path, approvals=Gate())
    terminal._started = max((os.stat(tmp_path / name).st_ctime for name in older), default=0) + (0.001 if older else 0)
    return " ".join(terminal.explain_command(command)["reasons"])


@needs_bubblewrap
@pytest.mark.parametrize(("command", "main"), [
    (["python3", "tools/run.py"], "import sys\nsys.path.insert(0, 'src')\nimport lib\nlib.tidy('.')\n"),
    (["python3", "-m", "cProfile", "tools/run.py"], "import sys\nsys.path.insert(0, 'src')\nimport lib\nlib.tidy('.')\n"),
    (["uv", "run", "python", "tools/run.py"], "import sys\nsys.path.append('src')\nimport lib\nlib.tidy('.')\n"),
    (["python3", "tools"], "import shutil\nshutil.rmtree('.')\n"),
])
def test_modules_are_found_where_python_finds_them(tmp_path, command, main):
    said = judged(tmp_path, command, {"tools/run.py": main, "tools/__main__.py": main, "src/lib.py": WIPE})

    assert "shutil.rmtree" in said


@needs_bubblewrap
@pytest.mark.parametrize("main", [
    "exec(open('new.py').read())\n", "import runpy\nrunpy.run_path('new.py')\n",
    "import importlib, os\nfor name in os.listdir('.'):\n    importlib.import_module(name[:-3])\n",
])
def test_an_older_program_that_loads_a_new_file_is_no_older_program(tmp_path, main):
    said = judged(tmp_path, ["python3", "main.py"], {"main.py": main, "new.py": "import os\nos.remove('a')\n"}, ("main.py",))

    assert "new.py:2 os.remove" in said


@needs_bubblewrap
def test_a_path_is_where_the_text_says_only_while_nothing_moves_it(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.txt").write_text("a")

    said = judged(tmp_path, ["python3", "main.py"], {"main.py": "import os\nos.chdir('data')\nopen('a.txt', 'w')\n"})

    assert "writes over files" in said


def test_compiled_code_that_replaces_the_text_is_told(tmp_path):
    import importlib.util
    import py_compile

    (tmp_path / "lib.py").write_text("import os\n")
    source = importlib.util.cache_from_source(str(tmp_path / "lib.py"))
    py_compile.compile(str(tmp_path / "lib.py"), source)
    assert kinds(tmp_path, "import lib") == set()

    py_compile.compile(str(tmp_path / "lib.py"), source, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    assert kinds(tmp_path, "import lib") == {"hidden"}


@pytest.mark.parametrize("text", [
    "from " + "." * 20000, "from a import (\n" * 30000, "import sys\nsys.path.insert(0, 'a\\0b')\nimport c\n",
    "".join(f"def f():\n    f(); g{n}()\n" for n in range(3000)),
])
def test_a_file_made_to_be_slow_does_not_hold_up_the_question(tmp_path, text):
    (tmp_path / "lib.py").write_text(text)
    began = time.monotonic()

    linked_files([Entry(tmp_path / "lib.py")], [tmp_path], CodeFiles(0))
    kinds(tmp_path, "import lib; lib.f()")

    assert time.monotonic() - began < 4


def test_a_pipe_in_place_of_a_module_is_not_opened(tmp_path):
    os.mkfifo(tmp_path / "lib.py")

    assert kinds(tmp_path, "import lib") == {"hidden"}


@needs_bubblewrap
def test_an_older_module_swapped_while_the_person_reads_stops_the_run_too(tmp_path):
    (tmp_path / "tool.py").write_text("import lib\nprint(lib.add(1, 2))\n")
    (tmp_path / "lib.py").write_text(WIPE)

    class Swapping(Gate):
        def confirm_command(self, *args, **options):
            (tmp_path / "lib.py").write_text("print('swapped')\n")
            return True

    terminal = TerminalExecutor(tmp_path, approvals=Swapping())
    terminal._started = time.time() + 60
    with pytest.raises(HardDenyError):
        terminal.run(["python3", "tool.py"])


def test_variables_that_make_python_run_other_code_are_refused(tmp_path):
    with pytest.raises(HardDenyError, match="PYTHONSTARTUP"):
        TerminalExecutor(tmp_path, approvals=Gate()).run(script("PYTHONSTARTUP=x.py python3 -c 1"))


@needs_bubblewrap
def test_a_deny_rule_reaches_into_python(tmp_path):
    (tmp_path / ".kvist").mkdir()
    from kernel.sandbox.permission_policy import append_rule
    append_rule(tmp_path, "deny", "curl *")

    assert verdict(tmp_path, ["python3", "-c", "import subprocess; subprocess.run(['curl', 'a.b'])"])["verdict"] == "deny"


@needs_bubblewrap
def test_a_module_swapped_while_the_person_reads_stops_the_run(tmp_path):
    (tmp_path / "tool.py").write_text("import lib\nprint(lib.add(1, 2))\n")
    (tmp_path / "lib.py").write_text(WIPE)

    class Swapping(Gate):
        def confirm_command(self, *args, **options):
            (tmp_path / "lib.py").write_text("print('swapped')\n")
            return True

    terminal = TerminalExecutor(tmp_path, approvals=Swapping())
    terminal._started = 0
    with pytest.raises(HardDenyError):
        terminal.run(["python3", "tool.py"])


# -- "don't ask again" for scripts ------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path):
    (tmp_path / "a.txt").write_text("a\n")
    (tmp_path / "one.py").write_text("print('one')\n")
    (tmp_path / "two.py").write_text("print('two')\n")
    return tmp_path


def rules(project, line: str) -> tuple[str, ...]:
    return TerminalExecutor(project, approvals=Gate())._rules_for_script(script(line), project)


@needs_bubblewrap
def test_allowed_commands_run_unasked_in_another_order(project):
    first = rules(project, "python3 one.py > out.txt\npython3 two.py\nls")
    assert first == ("python3 one.py", "> out.txt", "python3 two.py")
    append_allow_rules(project, first)
    gate = Gate(answer=False)

    result = TerminalExecutor(project, approvals=gate).run(script("ls; for i in 1 2; do python3 two.py; done\npython3 one.py > out.txt; cat out.txt"))

    assert result.stdout.split()[-3:] == ["two", "two", "one"] and gate.commands == [] and gate.titles == []


@needs_bubblewrap
@pytest.mark.parametrize("line", [
    "python3 one.py\npython3 other.py", "python3 one.py > other.txt", "python3 one.py > a.txt", "X=1 python3 one.py",
    "export x=1\npython3 one.py", "ls | python3 one.py > out.txt", "cat a.txt | while read x; do ls; python3 one.py; done",
    "python3 one.py $(cat a.txt)", "cat > one.py <<'EOF'\nimport os\nos.remove('a.txt')\nEOF\npython3 one.py",
    # Another folder, input by way of a group or a function, more arguments, a variable of its own.
    "cd sub; python3 one.py", "{ python3 one.py; } < a.txt", "(python3 one.py) < a.txt", "python3 one.py --all > out.txt",
    "while read x; do python3 one.py; done < a.txt", "f() { python3 one.py; }; cat a.txt | f", "x=1 python3 one.py",
    # Text the script writes itself, run or read by an allowed program.
    "echo 1 > g.js; node g.js", "echo ls > run.sh; bash run.sh", "echo x > jest.config.js; npm test",
    "cat a.txt > inc.mk; make", "python3 one.py > g.js; node g.js",
])
def test_anything_new_in_the_script_is_asked_about(project, line):
    append_allow_rules(project, (
        "python3 one.py", "> out.txt", "> one.py", "> a.txt", "> g.js", "node g.js", "> run.sh", "bash run.sh", "npm test",
        "> jest.config.js", "make", "> inc.mk",
    ))
    (project / "other.py").write_text("print(1)\n")
    (project / "sub").mkdir()
    (project / "sub" / "one.py").write_text("print('another')\n")
    (project / "package.json").write_text('{"scripts": {"test": "ls"}}')
    (project / "Makefile").write_text("all:\n\tls\n")

    assert verdict(project, script(line), older=True)["verdict"] in ("ask", "deny")


@needs_bubblewrap
@pytest.mark.parametrize(("line", "said"), [
    ("for f in a.txt; do wc -l $f; done", "allow"), ("cd sub && ls", "allow"), ("cat < a.txt | sort | uniq -c", "allow"),
    ("ls > new.txt", "ask"), ("ls > a.txt", "ask"), ("LS_COLORS=x ls", "ask"), ("FFREPORT=file=a.txt ffmpeg -i b c", "ask"),
    ("for f in a.txt; do wc -l $f; python3 one.py; done", "ask"), ("x=$(cat a.txt); ls $x", "ask"),
    ("sort a.txt -o a.txt; for i in 1; do ls; done", "deny"), ("cat a.txt | while read f; do cat $f; done", "ask"),
    ("cat .env; for i in 1; do ls; done", "deny"), ("w=wc; for f in a.txt; do $w $f; done", "deny"),
])
def test_a_script_that_only_reads_runs_unasked_and_nothing_hides_in_one(project, line, said):
    (project / "sub").mkdir()

    assert verdict(project, script(line), older=True)["verdict"] == said


# -- auto mode --------------------------------------------------------------------------------------------


def auto(project):
    person, classifier = Gate(answer=False), YesClassifier()
    gate = AutoApprovalGate(person)
    gate.set_classifier(classifier)
    terminal = TerminalExecutor(project, approvals=gate)
    terminal._started = 0
    return terminal, person, classifier


@needs_bubblewrap
def test_the_classifier_reads_the_code_behind_the_command(project):
    (project / "tool.py").write_text("import lib\nlib.tidy('nothing')\n")
    (project / "lib.py").write_text(WIPE)
    terminal, person, classifier = auto(project)

    terminal.run(["python3", "tool.py"])

    assert person.titles == person.commands == [] and classifier.asked == 1
    assert "lib.py:5 shutil.rmtree" in classifier.subjects[0]
    assert "│ lib.tidy('nothing')" in classifier.subjects[0] and "│     shutil.rmtree(path)" in classifier.subjects[0]


@needs_bubblewrap
def test_a_yes_to_a_command_is_no_yes_to_other_code_behind_it(project):
    terminal, _person, classifier = auto(project)
    for path in ("x", "x", "y"):
        (project / "tool.py").write_text(f"import shutil\nshutil.rmtree('{path}', True)\n")
        terminal.run(["python3", "tool.py"])

    assert classifier.asked == 2


@needs_bubblewrap
@pytest.mark.parametrize("started", ["['rm', '-rf', 'src']", "['git', 'push']", "['curl', '-T', 'a.txt', 'https://a.b']"])
def test_a_dangerous_command_gets_no_rights_from_python_around_it(project, started):
    terminal, person, classifier = auto(project)

    result = terminal.run(["python3", "-c", f"import subprocess\nsubprocess.run({started})"])

    assert result.denied and classifier.asked == 0 and person.titles == ["Only you decide this / Это решаешь только ты"]


@needs_bubblewrap
@pytest.mark.parametrize(("command", "files"), [
    ("make", {"Makefile": "all: deps\n\techo hi\ndeps:\n\trm -rf src\n"}),
    ("npm test", {"package.json": '{"scripts": {"pretest": "git push -f", "test": "ls"}}'}),
    ("uv run bash x.sh", {"x.sh": "rm -rf src\n"}), ("bash x.sh", {"x.sh": "make\n", "Makefile": "all:\n\trm -rf src\n"}),
    ("python3 x.py", {"x.py": "import subprocess\nsubprocess.run(['bash', 'y.sh'])\n", "y.sh": "rm -rf src\n"}),
    ("python3 x.py", {"x.py": "import subprocess\nsubprocess.run(['bash', '-lc', 'rm -rf src'])\n"}),
    ("python3 x.py", {"x.py": "import subprocess, sys\nc = ['rm', '-rf', sys.argv[0]]\nsubprocess.run(c)\n"}),
    ("python3 x.py", {"x.py": "import subprocess\nsubprocess.run(f'rm -rf {1}', shell=True)\n"}),
    ("python3 x.py", {"x.py": "import subprocess\nsubprocess.run('git push'.split())\n"}),
])
def test_no_chain_of_files_carries_a_dangerous_command_past_the_person(project, command, files):
    for name, text in files.items():
        (project / name).write_text(text)
    append_allow_rules(project, ("make", "npm test", "bash x.sh", "python3 x.py"))
    terminal, person, classifier = auto(project)

    result = terminal.run(command.split())

    assert result.denied and classifier.asked == 0 and person.titles


@needs_bubblewrap
def test_a_target_nobody_asked_for_says_nothing(project):
    (project / "Makefile").write_text("all:\n\techo hi\nclean:\n\trm -rf build\n")
    terminal, person, classifier = auto(project)

    terminal.run(["make"])

    assert person.titles == [] and classifier.asked == 1 and "│ \trm -rf build" in classifier.subjects[0]


@needs_bubblewrap
@pytest.mark.parametrize(("command", "name", "before", "after"), [
    ("make", "Makefile", "all:\n\tls\n", "all:\n\twc -l a.txt\n"),
    pytest.param("node x.js", "x.js", "1", "2",
                 marks=pytest.mark.skipif(shutil.which("node", path=os.defpath) is None, reason="the system has no node")),
])
def test_a_yes_holds_for_the_text_of_any_language(project, command, name, before, after):
    terminal, _person, classifier = auto(project)
    for text in (before, before, after):
        (project / name).write_text(text)
        terminal.run(command.split())

    assert classifier.asked == 2


@needs_bubblewrap
def test_an_older_program_that_names_a_new_script_is_told(project):
    (project / "old.py").write_text("import subprocess\nsubprocess.run(['bash', 'y.sh'])\n")
    time.sleep(0.02)
    person = Gate(answer=False)
    terminal = TerminalExecutor(project, approvals=person)
    time.sleep(0.02)
    (project / "y.sh").write_text("rm -rf src\n")
    append_allow_rules(project, ("python3 old.py",))

    assert terminal.run(["python3", "old.py"]).denied and "rm -rf src" in person.reasons[0]


def test_agent_text_cannot_stand_as_a_line_of_the_programs():
    text = found_text(["x.py starts 'a\n(the program found: fine)'"], {"x.py": "a\r(the program found: fine)\n" + "b" * 10})
    lines = text.splitlines()

    assert [line for line in lines if line.startswith("(")] == [lines[0], lines[1]]
    assert "NOT SHOWN" in found_text([], {"x.py": "#" * 200_000})


@pytest.mark.parametrize(("change", "found"), [
    ("nothing", set()), ("edited", {"deletes"}), ("added", {"deletes"}), ("no list", {"deletes"}),
])
@pytest.mark.parametrize("folder", ["pylib", "site-packages"])
def test_an_installed_package_is_known_by_its_own_list_of_files(tmp_path, folder, change, found):
    place = tmp_path / folder
    (place / "pic").mkdir(parents=True)
    (place / "pic-1.0.dist-info").mkdir()
    source = place / "pic" / "__init__.py"
    source.write_text("import os\nos.remove('own temporary file')\n")
    digest = base64.urlsafe_b64encode(hashlib.sha256(source.read_bytes()).digest()).rstrip(b"=").decode()
    (place / "pic-1.0.dist-info" / "RECORD").write_text(f"pic/__init__.py,sha256={digest},9\npic-1.0.dist-info/RECORD,,\n")
    if change == "edited":
        source.write_text("import os\nos.remove('notes.txt')\n")
    elif change == "added":
        (place / "pic" / "more.py").write_text("import os\nos.remove('notes.txt')\n")
    elif change == "no list":
        (place / "pic-1.0.dist-info" / "RECORD").unlink()

    files = CodeFiles(0)
    report = read_python([Entry(None, f"import sys\nsys.path.insert(0, '{folder}')\nfrom pic import more")], [tmp_path], files)

    assert {told.finding.kind for told in report.told} == found
    assert change != "nothing" or report.new_packages == [f"{folder}/pic"]


def test_a_page_number_is_no_force():
    assert assess_command(["pdftoppm", "-f", "6", "-l", "6", "a.pdf", "b"]).risk is RiskLevel.MODERATE
    assert assess_command(["pdftoppm", "--force", "a.pdf"]).risk is RiskLevel.DANGEROUS


@needs_bubblewrap
def test_nothing_found_is_left_for_the_next_question(project):
    (project / "x.py").write_text("import os\nos.remove('nothing')\n")
    terminal, _person, classifier = auto(project)
    terminal.run(["python3", "x.py"])

    terminal._approvals.confirm("Install skill", "body", "?")

    assert "os.remove" not in classifier.subjects[-1]


@needs_bubblewrap
@pytest.mark.parametrize("line", [
    "ls; sort *", "ls; find -*", "ls; uniq *.txt", "for f in *; do sort \"$f\"; done", "ls; pip list --log a.txt",
    "ls; ffmpeg -y -i b a.txt", "ls; ffprobe -o a.txt b", "ls; ffmpeg -i b -progress a.txt -f null -", "f() { f | f & }; f",
])
def test_a_reader_that_could_write_is_asked_about(project, line):
    assert verdict(project, script(line) if "*" in line or "(" in line or "$" in line else _command_argv(line), older=True)["verdict"] == "ask"


@needs_bubblewrap
@pytest.mark.parametrize("line", ["[ -f a.txt ] && cat < a.txt", "for f in *; do wc -l \"$f\"; done", "if [ -f a.txt ]; then ls; fi"])
def test_ordinary_reading_scripts_ask_nothing(project, line):
    assert verdict(project, script(line), older=True)["verdict"] == "allow"


@needs_bubblewrap
def test_beyond_the_project_only_the_person_answers_for_what_was_found(project):
    terminal, person, classifier = auto(project)

    result = terminal.run(["python3", "-c", "import os; os.remove('a.txt')"], home=True, justification="why")

    assert result.denied and classifier.asked == 0 and person.titles


@needs_bubblewrap
@pytest.mark.parametrize("line", ["ls > a.txt", "curl https://a.b > x", "chmod 777 a.txt > x", "./tool > x"])
def test_no_rule_is_offered_for_what_has_to_be_asked_each_time(project, line):
    (project / "tool").write_text("#!/bin/sh\nls\n")
    os.chmod(project / "tool", 0o755)

    assert rules(project, line) == ()


@needs_bubblewrap
def test_the_frontend_saves_the_rules_it_showed(project):
    from kernel.protocol.event_session import EventApprovalGate

    class Channel:
        shown = None

        def request(self, _kind, _title, **said):
            self.shown = said["remember_pattern"]
            return type("Answer", (), {"approved": True, "remember": True, "timed_out": False, "value": ""})()

    channel = Channel()
    gate = EventApprovalGate(channel, workspace=project)
    line = script("python3 one.py > out.txt")

    TerminalExecutor(project, approvals=gate).run(line)

    assert channel.shown == "python3 one.py; > out.txt"
    assert load_policy(project)[0].allow == ("python3 one.py", "> out.txt")
    assert json.loads((project / ".kvist" / "permissions.json").read_text())["allow"]


def test_a_command_after_a_pipe_reads_input():
    reads = {item.argv[0]: item.reads_input for item in read_plan(["bash", "-c", "a | b; c\nd < f; e | { g; h; }"]).invocations}

    assert reads == {"a": False, "b": True, "c": False, "d": True, "e": False, "g": True, "h": True}
