# -*- coding: utf-8 -*-
"""A file the change journal cannot keep is deleted only on the person's own words and own yes."""
from __future__ import annotations

import pytest

from kernel.sandbox.approvals import DenyApprovalGate
from kernel.sandbox.auto_approval import AutoApprovalGate
from kernel.sandbox.delete_intent import asks_to_delete
from kernel.sandbox.executor import ExecutorError, SafeExecutor


@pytest.mark.parametrize("text", [
    "удали dump.rdb", "сотри этот файл", "снеси базу, она не нужна", "Удалите старый бэкап",
    "delete the old backup", "please remove cache.db", "just nuke it", "get rid of the .pyc files",
    "clear out the uploads folder", "wipe the scratch db",
    "удали всё, что не нужно", "удали файлы, которые не нужны", "delete build, keep src",
    "dump.rdb файлын өчүр", "эски файлдарды өчүрүп сал", "бул файлды жок кыл",
])
def test_a_request_to_delete_is_recognised(text):
    assert asks_to_delete(text)


@pytest.mark.parametrize("text", [
    "не удаляй dump.rdb", "удали build, но не удаляй src", "нельзя стирать логи", "не надо ничего сносить",
    "don't delete the backup", "do not remove it", "delete build but never delete src", "no need to remove anything",
    "don’t delete it", "archive them instead of deleting", "tidy up without deleting anything", "удалять пока не надо",
    "почисти без удаления файлов",
    "файлды өчүрбө", "эч нерсени өчүрбөгүлө", "бул файлды жок кылба", "аны өчүрүү болбойт",
])
def test_any_negation_means_no(text):
    assert not asks_to_delete(text)


@pytest.mark.parametrize("text", [
    "", None, "почини тест", "fix the flaky test", "подключись к удалённому серверу", "check the удалённый repo",
    "wip: inline cache helper", "what does this file do?", "тестти оңдо",
])
def test_no_request_without_the_words(text):
    assert not asks_to_delete(text)


class PersonGate:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[str] = []

    def confirm(self, title, body, question, timeout=None):
        self.asked.append(body)
        return self.answer

    def confirm_command(self, command, reason, timeout=None):
        raise AssertionError("no command expected")


def _binary(tmp_path, gate, request: str):
    (tmp_path / "dump.rdb").write_bytes(b"REDIS\xff\xfe\x00binary")
    executor = SafeExecutor(tmp_path, approvals=gate)
    executor.person_request = request
    return executor


def test_binary_file_goes_on_request_and_the_persons_yes(tmp_path):
    gate = PersonGate(True)
    executor = _binary(tmp_path, gate, "удали dump.rdb")
    result = executor._delete_file("dump.rdb")
    assert result.ok and result.data["restorable"] is False
    assert not (tmp_path / "dump.rdb").exists()
    assert gate.asked and "/revert will not bring it back" in gate.asked[0]


def test_without_a_request_nobody_is_even_asked(tmp_path):
    gate = PersonGate(True)
    executor = _binary(tmp_path, gate, "почини редис")
    with pytest.raises(ExecutorError, match="person's own message asks for a deletion"):
        executor._delete_file("dump.rdb")
    assert gate.asked == [] and (tmp_path / "dump.rdb").exists()


def test_a_persons_no_keeps_the_file(tmp_path):
    executor = _binary(tmp_path, PersonGate(False), "delete dump.rdb")
    with pytest.raises(ExecutorError, match="needs the person's own yes"):
        executor._delete_file("dump.rdb")
    assert (tmp_path / "dump.rdb").exists()


def test_a_gate_without_a_person_cannot_allow_it(tmp_path):
    executor = _binary(tmp_path, DenyApprovalGate(), "delete dump.rdb")
    with pytest.raises(ExecutorError):
        executor._delete_file("dump.rdb")
    assert (tmp_path / "dump.rdb").exists()


def test_auto_mode_classifier_is_skipped_for_it(tmp_path):
    class NeverAsked:
        request = staticmethod(lambda: "")

        def classify(self, questions):
            raise AssertionError("the classifier must not answer this")

        def reset(self):
            pass

    person = PersonGate(False)
    gate = AutoApprovalGate(person)
    gate.set_classifier(NeverAsked())
    executor = _binary(tmp_path, gate, "удали dump.rdb")
    with pytest.raises(ExecutorError):
        executor._delete_file("dump.rdb")
    assert person.asked, "the person, not the classifier, was asked"
    assert (tmp_path / "dump.rdb").exists()
