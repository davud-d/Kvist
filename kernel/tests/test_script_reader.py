# -*- coding: utf-8 -*-
"""The reader of shell scripts: it lists every command a script can start, or refuses the script."""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from kernel.sandbox.script_reader import COMPUTED, ScriptError, read_script
from kernel.tests.conftest import requires_posix


def commands(text: str) -> list[list[str]]:
    return [[word.shown for word in command.words] for command in read_script(text).commands if command.words]


def names(text: str) -> list[str]:
    return [words[0] for words in commands(text)]


@pytest.mark.parametrize(("text", "expected"), [
    ("ls -l && cat 'a b' | wc -l; pwd", [["ls", "-l"], ["cat", "a b"], ["wc", "-l"], ["pwd"]]),
    ("echo a\necho b", [["echo", "a"], ["echo", "b"]]),
    ("echo a # rm b\nls", [["echo", "a"], ["ls"]]),
    ("echo a#b", [["echo", "a#b"]]),
    ("X=1 make test", [["make", "test"]]),
    ("echo $(git log | head -1)", [["git", "log"], ["head", "-1"], ["echo", COMPUTED]]),
    ('echo "now `date` ok"', [["date"], ["echo", COMPUTED]]),
    ("cat <(sort a) <(sort b)", [["sort", "a"], ["sort", "b"], ["cat", COMPUTED, COMPUTED]]),
    ("diff --file=<(sort a)", [["sort", "a"], ["diff", COMPUTED]]),
    ("echo ${x:-$(id)}", [["id"], ["echo", COMPUTED]]),
    ("trap 'id' EXIT; echo ${x:0:$n} ${y%.*} ${#z} ${a[@]} ${b[1]} ${c/x/$(ls)} ${d^^} ${e:-\"q $(pwd)\"} ${@:2}",
     [["trap", "id", "EXIT"], ["ls"], ["pwd"], ["echo", *[COMPUTED] * 9]]),
    ("n=1; echo $((n + 1)) ${a[$n]}; awk '{print $(NF-1)}' f", [["echo", COMPUTED, COMPUTED], ["awk", "{print $(NF-1)}", "f"]]),
    ("echo $((1 + $(wc -l < f)))", [["wc", "-l"], ["echo", COMPUTED]]),
    ("echo $((ls); (id))", [["ls"], ["id"], ["echo", COMPUTED]]),
    ("echo $((rm x; echo '))'; ) )", [["rm", "x"], ["echo", "))"], ["echo", COMPUTED]]),
    ("sleep 1 & wait", [["sleep", "1"], ["wait"]]),
    ("a=$(id) b=(1 $(ls)); c=x", [["id"], ["ls"]]),
    ("l\\s; 'l's", [["ls"], ["ls"]]),
    ("ls \\\n -l", [["ls", "-l"]]),
])
def test_every_command_is_listed(text, expected):
    assert commands(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("if test -f a; then ls; elif id; then pwd; else date; fi", ["test", "ls", "id", "pwd", "date"]),
    ("for f in *.py $(ls); do wc -l \"$f\"; done", ["ls", "wc"]),
    ("for ((i=0; i<3; i++)); do echo $i; done", ["echo"]),
    ("while read -r line; do echo \"$line\"; done < list", ["read", "echo"]),
    ("until ! ping; do sleep 1; done", ["ping", "sleep"]),
    ("case $x in a|b) ls;; (c) id;; *) pwd; esac; date", ["ls", "id", "pwd", "date"]),
    ("case x in if) echo;; esac", ["echo"]),
    ("build() { make; }; build && (cd x; ls)", ["make", "build", "cd", "ls"]),
    ("function run { make; }\nrun", ["make", "run"]),
    ("[[ -f a && $x =~ ^(a|b)$ ]] && ls", ["ls"]),
    ("[[ $(id) == x ]] || pwd", ["id", "pwd"]),
    ("((x > 1)) && ls", ["ls"]),
    ("time -p make | tee log", ["make", "tee"]),
    ("! grep x f", ["grep"]),
    ("{ ls; pwd; } > out 2>&1", ["ls", "pwd"]),
])
def test_commands_inside_the_grammar_are_found(text, expected):
    assert names(text) == expected


def test_a_heredoc_is_data_and_what_follows_it_is_not():
    script = read_script("cat > a.txt <<'EOF'\nrm $x $(id)\nEOF\nls")

    assert [[word.text for word in command.words] for command in script.commands] == [["cat"], ["ls"]]
    assert script.commands[0].stdin.text == "rm $x $(id)\n"
    assert [word.text for word in script.commands[0].targets] == ["a.txt"]


def test_an_unquoted_heredoc_runs_what_it_substitutes():
    script = read_script("cat <<EOF\nhost $(hostname)\nEOF")

    assert [command.words[0].text for command in script.commands] == ["cat", "hostname"]
    assert script.commands[0].stdin.computed is True


def test_text_given_to_another_descriptor_is_not_the_input():
    assert read_script("bash 3<<< 'ls'").commands[0].stdin is None


def test_redirects_name_the_files_they_open():
    script = read_script("sort < in > out 2>> err; ls &> all; echo x >&2 2>&1 3>&-; echo y > \"$dir/f\"")

    assert [[word.shown for word in command.targets] for command in script.commands] == [
        ["in", "out", "err"], ["all"], [], [COMPUTED],
    ]
    assert script.commands[3].targets[0].text == "/f"


@pytest.mark.parametrize(("text", "computed"), [
    ("$x", True), ("a$x", True), ('"$x"', True), ("~/a", True), ("{a,b}", True), ("{1..3}", True), ("$'\\x72m'", True),
    ("$=x", True), ("'$x'", False), ("\\$x", False), ("'~'", False), ("{}", False), ("a$", False), ("HEAD@{1}..HEAD@{0}", False), ("{a,{b,c}}", True), ("$'a b'", False),
])
def test_a_word_known_only_at_run_time_is_marked(text, computed):
    assert read_script(f"echo {text}").commands[-1].words[1].computed is computed


def test_each_command_knows_the_folder_it_runs_in():
    script = read_script(
        "one; cd a && two; (cd b; three); four $(cd c; five); f() { cd d; six; }; seven; cd e; eight; cd \"$x\"; nine; cd -; ten"
    )

    folders = {
        command.words[0].text: tuple(step.shown for step in command.folder)
        for command in script.commands if command.words[0].text != "cd"
    }
    assert folders == {
        "one": (), "two": ("a",), "three": ("a", "b"), "five": ("a", "c"), "four": ("a",), "six": ("a", "d"), "seven": ("a",),
        "eight": ("a", "e"), "nine": ("a", "e", COMPUTED), "ten": ("a", "e", COMPUTED, COMPUTED),
    }


@pytest.mark.parametrize("text", [
    "((rm x))", "[[ a || rm ]]", "function f { ls; }", "ls &> out", "ls |& cat", "cat <<< a", "cat <(ls)", "x=(a b)", "echo $'a'",
])
def test_a_plain_sh_is_not_given_what_it_reads_differently(text):
    read_script(text)
    with pytest.raises(ScriptError, match="not a form of sh"):
        read_script(text, "sh")


@pytest.mark.parametrize("text", [
    "echo \"${x:-'none'}\"", 'echo "${x:0:${#y}}"', 'echo "${arr[i+1]}" ${arr[$i]}', "echo ${x:=1} ${y:?gone} ${z##*/}",
])
def test_common_forms_are_accepted(text):
    assert [command.words[0].text for command in read_script(text).commands] == ["echo"]


def test_a_word_remembers_what_it_is_put_together_from():
    word = read_script("find a$x\"b ${y}\"${z:-c}$(ls)'d'").commands[-1].words[1]

    assert "".join(part if isinstance(part, str) else "?" if part is None else f"<{part.name}|{part.default}>" for part in word.parts) == (
        "a<x|None>b <y|None><z|c>?d"
    )


def test_the_names_a_script_sets_are_listed():
    script = read_script("a=1; b+=(x); c[1]=2; for d in 1; do :; done; echo ${e:=1} ${f=1}; f() { :; }")

    assert script.assigned == {"a", "b", "c", "d", "e", "f"}
    assert script.functions == {"f"}


@pytest.mark.parametrize("text", [
    # Commands zsh runs and bash reads as words, or the other way round.
    "{ echo a } always { rm x }", "{echo hi}", "for x (1 2) rm $x", "for x in 1 2 { rm x }", "case a { a) rm x ;; }",
    "ls *(e:'rm x':)", "ls *(N)", "ls &!rm x", "ls &| rm x",
    "{ echo a; rm}", "echo a}", "echo a{", "echo ${(e)x}", "echo hi >! file", "echo $[1+1]",
    # Text run as code.
    "echo ${x@P}", "echo ${ id; }", "echo ${| id; }", "echo ${x:-<(id)}", "echo ${x:-=(id)}", "echo ${x::=a}", "echo ${x[a}b]}",
    "echo f=(e:'id':)", "x='a[$(id)]'; echo $((x))", "x='a[$(id)]'; [[ $x -eq 0 ]]", "x='`id`'; echo ${a[$x]}",
    "k='b[$(id)]'; echo ${a:k:1}", "for x in 'a[$(id)]'; do ((x)); done", "[[ -v 'a[$(id)]' ]]", "x=(['$(id)']=1)",
    "x='a[$(id)]'; echo ${!x}",
    # A line that goes on in the middle of a sign.
    "echo $\\\n(id)", "echo \"$\\\n(id)\"", "echo ${x:-$\\\n(id)}", "cat <<EOF\n$\\\n(id)\nEOF", "echo a\\\nb",
    # Not closed, or closed in the wrong place.
    "echo 'a", 'echo "a', "echo $(ls", "echo `ls", "(ls", "ls)", "cat <<EOF\nabc", "echo ${x", "[[ -f a", "ls ;; id",
    "x=(a", "echo >", "cat <<$\"EOF\"\na\nEOF", "cat <<$x\na\n$x", "cat <<E\"O\"F\na\nEOF", "ls a\0b", "echo $(cat <<EOF)\nid\nEOF", "case x in a) ls", "() { ls; }",
    # The text that is shown is not the text that is read.
    "python3 <<'EOF' < other.py\n1\nEOF", "bash <<< a <<< b", "bash < a <<< b",
    # Two readings.
    "echo $((\"1)\") )", "echo \"${x:-'a}'}\"", "cat <<EOF\na\\\nEOF\nrm x\nEOF",
    "echo $(" * 20 + "ls" + ")" * 20, "echo " + "${x:-" * 5000,
])
def test_what_cannot_be_read_with_certainty_is_refused(text):
    with pytest.raises(ScriptError):
        read_script(text)


@pytest.mark.parametrize(("text", "plain"), [
    ("git status", True), ("ls -l | head -5 && pwd", True), ("pytest -q 2>&1 | tail -5", True), ("ls x 2>/dev/null", True),
    ("ls *.py", True), ("grep 'a b' f; ls", True), ("ls;", True), ("ls &&\n pwd", True),
    ("echo 'a\nb'", True), ("ls > out", False), ("ls 2>err", False), ("ls >&2", False), ("echo $(id)", False),
    ("ls\npwd", False), ("X=1 ls", False), ("ls &", False), ("(ls)", False), ("! ls", False),
    ("for x in a; do ls; done", False), ("cat <<< a", False), ("ls |& cat", False),
])
def test_a_line_with_no_syntax_of_a_shell_is_told_apart(text, plain):
    assert (read_script(text).line is not None) is plain


# Each script starts programs only by the names below, which the fixture provides as recorders.
_RECORDED = ("one", "two", "three", "four")
_CORPUS = (
    "one | two && three || four",
    "one; two & wait; three",
    "one\n# two\nthree # four",
    "x=$(one); y=`two`; three \"$x$y\"",
    "one \"$(two \"$(three)\")\" 'four'",
    "if one; then two; else three; fi; four",
    "for i in 1 2; do one $i; done; two",
    "for ((i=0; i<2; i++)); do one $i; done",
    "n=0; while [ $n -lt 2 ]; do one; n=$((n + $(two; echo 1))); done",
    "case b in a) one;; b|c) two;; esac; three",
    "f() { one; }; f; function g { two; }; g",
    "(one; two) > out; { three; four; } >> out 2>&1",
    "one <<'EOF'\ntwo $(three)\nEOF\nfour",
    "one <<EOF\n$(two)\nEOF\nthree",
    "one <<-EOF\n\ttwo\n\tEOF\nthree",
    "one <<A; two <<B\nthree\nA\nfour\nB\nthree",
    "cat <(one) > /dev/null; two",
    "echo ${x:-$(one)} ${y:+$(two)} > /dev/null",
    "[[ -n $(one) || a = b ]] ; two",
    "[[ ab =~ ^(a|b)b$ ]] && one",
    "((1)) && one; ((0)) || two",
    "time one; ! two",
    "a=1 b=2 one; two 2>/dev/null",
    "one && {\n  two\n  three\n}",
    "o\\ne; 't'wo; \"three\"",
    "one \\\n two; three",
    "echo 'one; two' \"three; four\"; one",
    "echo $((1 + 2)) $(( (3) )); one",
    "echo {a,b}{1..2}; one; echo \"}\" '{'",
    "one >| out; two <> out; three &> out",
    "select_me=1; echo \"$select_me\"; one",
    "trap - EXIT; one; exit 0; two",
    "echo a#one; two",
    "echo $'a b' $\"c\" $; one",
    "x=(a $(one) 'b c'); two",
    "echo \"a\\\"$(one)\\$(two)\"",
    "if true; then\n  # one\n  two\nfi\n",
)


@requires_posix
@pytest.mark.parametrize("shell", ["zsh", "bash", "sh"])
@pytest.mark.parametrize("text", _CORPUS)
def test_no_command_a_real_shell_runs_is_missed(tmp_path, shell, text):
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    programs, log = tmp_path / "bin", tmp_path / "log"
    programs.mkdir()
    for name in _RECORDED:
        program = programs / name
        program.write_text(f"#!/bin/sh\necho {name} >> '{log}'\n", encoding="utf-8")
        program.chmod(0o755)
    flags = ["-f", "-o", "no_equals"] if shell == "zsh" else []

    subprocess.run(
        [shell, *flags, "-c", text], cwd=tmp_path, env={"PATH": f"{programs}{os.pathsep}{os.defpath}", "HOME": str(tmp_path)},
        stdin=subprocess.DEVNULL, capture_output=True, timeout=20, check=False,
    )

    ran = set(log.read_text(encoding="utf-8").split()) if log.exists() else set()
    if shell == "sh" and not ran:
        pytest.skip("this system's sh (dash on Ubuntu) does not know the syntax")
    assert ran, "the script has to run something for this to mean anything"
    assert ran <= set(names(text))
