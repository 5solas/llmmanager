from __future__ import annotations

import errno
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from llmmanager.contracts import Task
from llmmanager.errors import LlmManagerError, TaskFileError
from llmmanager.queue import STATES, Queue, QueueError


def fake_loader(path: Path) -> Task:
    """Tiny task format for tests: optional ``id: x`` and ``depends: a b`` lines; ``BAD`` is rejected."""
    text = path.read_text(encoding="utf-8")
    if "BAD" in text:
        raise TaskFileError("%s: missing section Goal; no checks and no criteria" % path)
    if "BOOM" in text:
        raise IndexError("list index out of range")
    task_id = path.stem
    depends: list[str] = []
    for line in text.splitlines():
        if line.startswith("id:"):
            task_id = line[3:].strip()
        if line.startswith("depends:"):
            depends = line[8:].split()
    return Task(id=task_id, title=task_id, goal="do it", depends=depends, path=path)


class QueueTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "queue"
        self.queue = Queue(self.root, fake_loader)

    def put(self, state: str, name: str, text: str = "") -> Path:
        folder = self.root / state
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        with path.open("w", encoding="utf-8", newline="\n") as handle:  # Path.write_text has no newline in 3.9
            handle.write(text)
        return path

    def ready_order(self) -> list[str]:
        return [task.id for task in self.queue.ready_in_order()]

    def file_names(self, tasks: list[Task]) -> list[str]:
        names = []
        for task in tasks:
            self.assertIsNotNone(task.path, task.id)
            assert task.path is not None
            names.append(task.path.name)
        return names


def write_text_python_3_9(self: Path, data: str, encoding: str | None = None, errors: str | None = None) -> int:
    """``Path.write_text`` with the Python 3.9 signature: the ``newline`` parameter came in 3.10."""
    with self.open("w", encoding=encoding, errors=errors) as handle:
        return handle.write(data)


class HelperTest(QueueTestCase):
    def test_put_runs_on_python_3_9_and_keeps_newlines(self) -> None:
        with mock.patch.object(Path, "write_text", write_text_python_3_9):
            path = self.put("ready", "a.md", "id: x\ndepends: y\n")
        self.assertEqual(path.read_bytes(), b"id: x\ndepends: y\n")


class DirsTest(QueueTestCase):
    def test_states_are_the_fixed_names(self) -> None:
        self.assertEqual(STATES, ("draft", "ready", "done", "failed"))

    def test_ensure_dirs_creates_every_state_folder(self) -> None:
        self.assertFalse(self.root.exists())
        self.queue.ensure_dirs()
        for state in ("draft", "ready", "done", "failed"):
            self.assertTrue((self.root / state).is_dir(), state)
        self.queue.ensure_dirs()  # a second call is harmless

    def assert_cannot_create(self, queue: Queue, reason: str = "") -> None:
        with self.assertRaises(QueueError) as caught:
            queue.ensure_dirs()
        message = str(caught.exception)
        self.assertNotIn("\n", message)
        for part in ("cannot create queue folder", str(queue.root), "queue_dir", reason):
            self.assertIn(part, message)
        # Apart from the path the text is English ASCII, whatever language the system reports errors in.
        rest = message.replace(str(queue.root), "")
        self.assertTrue(rest.isascii(), rest)

    def test_ensure_dirs_with_a_file_where_the_queue_folder_should_be_is_a_one_line_error(self) -> None:
        self.root.write_bytes(b"a file where the folder should be")
        self.assert_cannot_create(self.queue)
        self.assertTrue(self.root.is_file())

    def test_ensure_dirs_with_a_file_where_a_state_folder_should_be_is_a_one_line_error(self) -> None:
        self.root.mkdir()
        (self.root / "done").write_bytes(b"a file where the folder should be")
        self.assert_cannot_create(self.queue, str(self.root / "done"))

    def test_ensure_dirs_on_a_drive_that_does_not_exist_is_a_one_line_error(self) -> None:
        missing = FileNotFoundError(errno.ENOENT, "The system cannot find the path specified", "Q:\\")
        with mock.patch.object(Path, "mkdir", side_effect=missing):
            self.assert_cannot_create(self.queue, os.strerror(errno.ENOENT))

    def test_queue_error_is_a_user_error(self) -> None:
        self.assertTrue(issubclass(QueueError, LlmManagerError))

    def test_dir_is_the_state_folder(self) -> None:
        self.assertEqual(self.queue.dir("ready"), self.root / "ready")

    def test_unknown_state_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.queue.dir("running")
        with self.assertRaises(ValueError):
            self.queue.list_tasks("../elsewhere")


class ListTasksTest(QueueTestCase):
    def test_missing_folder_lists_nothing(self) -> None:
        self.assertEqual(self.queue.list_tasks("ready"), [])
        self.assertEqual(self.queue.errors, [])
        self.assertFalse(self.root.exists())  # listing does not create folders

    def test_markdown_files_sorted_by_file_name(self) -> None:
        self.put("ready", "b.md")
        self.put("ready", "10-x.md")
        self.put("ready", "2-y.md")
        self.put("ready", "notes.txt")
        (self.root / "ready" / "folder.md").mkdir()
        tasks = self.queue.list_tasks("ready")
        self.assertEqual([task.id for task in tasks], ["10-x", "2-y", "b"])
        self.assertEqual(tasks[0].path, self.root / "ready" / "10-x.md")

    def test_each_state_has_its_own_folder(self) -> None:
        self.put("draft", "d.md")
        self.put("ready", "r.md")
        self.assertEqual([task.id for task in self.queue.list_tasks("draft")], ["d"])
        self.assertEqual([task.id for task in self.queue.list_tasks("ready")], ["r"])

    def test_path_is_set_when_the_loader_leaves_it_empty(self) -> None:
        path = self.put("ready", "a.md")
        queue = Queue(self.root, lambda p: Task(id="a", title="a", goal="g"))
        self.assertEqual(queue.list_tasks("ready")[0].path, path)

    def test_rejected_file_is_recorded_and_the_rest_still_listed(self) -> None:
        self.put("ready", "a.md")
        bad = self.put("ready", "b.md", "BAD")
        self.put("ready", "c.md")
        tasks = self.queue.list_tasks("ready")
        self.assertEqual([task.id for task in tasks], ["a", "c"])
        self.assertEqual(len(self.queue.errors), 1)
        path, message = self.queue.errors[0]
        self.assertEqual(path, bad)
        self.assertIn("b.md", message)
        self.assertIn("missing section Goal", message)
        self.assertIn("no checks and no criteria", message)

    def test_every_rejected_file_is_recorded(self) -> None:
        first = self.put("ready", "a.md", "BAD")
        second = self.put("ready", "b.md", "BAD")
        self.assertEqual(self.queue.list_tasks("ready"), [])
        self.assertEqual([path for path, _ in self.queue.errors], [first, second])

    def test_unreadable_file_does_not_stop_the_listing(self) -> None:
        folder = self.root / "ready"
        folder.mkdir(parents=True)
        binary = folder / "a.md"
        binary.write_bytes(b"\xff\xfe\x00bad bytes")
        crash = self.put("ready", "b.md", "BOOM")
        self.put("ready", "c.md")
        tasks = self.queue.list_tasks("ready")
        self.assertEqual([task.id for task in tasks], ["c"])
        self.assertEqual([path for path, _ in self.queue.errors], [binary, crash])
        for _, message in self.queue.errors:
            self.assertTrue(message)

    def test_errors_are_reset_on_each_call(self) -> None:
        self.put("ready", "a.md", "BAD")
        self.put("draft", "d.md")
        self.queue.list_tasks("ready")
        self.assertEqual(len(self.queue.errors), 1)
        self.queue.list_tasks("draft")
        self.assertEqual(self.queue.errors, [])


class ReadyInOrderTest(QueueTestCase):
    def test_without_dependencies_is_file_name_order(self) -> None:
        for name in ("c.md", "a.md", "b.md"):
            self.put("ready", name)
        self.assertEqual(self.ready_order(), ["a", "b", "c"])

    def test_empty_queue(self) -> None:
        self.assertEqual(self.queue.ready_in_order(), [])

    def test_task_comes_after_its_ready_dependency(self) -> None:
        self.put("ready", "a.md", "depends: c")
        self.put("ready", "b.md")
        self.put("ready", "c.md")
        self.assertEqual(self.ready_order(), ["b", "c", "a"])

    def test_dependency_chain(self) -> None:
        self.put("ready", "a.md", "depends: b")
        self.put("ready", "b.md", "depends: c")
        self.put("ready", "c.md")
        self.put("ready", "d.md", "depends: a")
        self.assertEqual(self.ready_order(), ["c", "b", "a", "d"])

    def test_several_dependencies(self) -> None:
        self.put("ready", "a.md", "depends: c d")
        self.put("ready", "b.md")
        self.put("ready", "c.md")
        self.put("ready", "d.md")
        self.assertEqual(self.ready_order(), ["b", "c", "d", "a"])

    def test_dependencies_use_ids_not_file_names(self) -> None:
        self.put("ready", "1.md", "id: second\ndepends: first")
        self.put("ready", "2.md", "id: first")
        self.assertEqual(self.ready_order(), ["first", "second"])

    def test_dependency_outside_ready_does_not_change_the_order(self) -> None:
        self.put("done", "z.md")
        self.put("ready", "a.md", "depends: z")
        self.put("ready", "b.md", "depends: nowhere")
        self.put("ready", "c.md")
        self.assertEqual(self.ready_order(), ["a", "b", "c"])

    def test_cycle_does_not_raise_and_keeps_file_name_order(self) -> None:
        self.put("ready", "a.md", "depends: b")
        self.put("ready", "b.md", "depends: a")
        self.assertEqual(self.ready_order(), ["a", "b"])

    def test_cycle_next_to_other_tasks(self) -> None:
        self.put("ready", "a.md", "depends: c")
        self.put("ready", "b.md", "depends: e")
        self.put("ready", "c.md", "depends: a")
        self.put("ready", "d.md", "depends: a")
        self.put("ready", "e.md")
        # e and b can be ordered; a and c form the cycle; d waits on the cycle.
        self.assertEqual(self.ready_order(), ["e", "b", "a", "c", "d"])

    def test_task_depending_on_itself(self) -> None:
        self.put("ready", "a.md", "depends: a")
        self.put("ready", "b.md")
        self.assertEqual(self.ready_order(), ["b", "a"])

    def test_second_file_with_the_same_id_is_rejected_and_stays_in_ready(self) -> None:
        self.put("ready", "a.md", "id: same")
        second = self.put("ready", "b.md", "id: same")
        self.put("ready", "c.md", "depends: same")
        tasks = self.queue.ready_in_order()
        self.assertEqual(self.file_names(tasks), ["a.md", "c.md"])
        self.assertEqual([path for path, _ in self.queue.errors], [second])
        message = self.queue.errors[0][1]
        self.assertNotIn("\n", message)
        self.assertTrue(message.isascii(), message)
        for part in ("duplicate", "'same'", "a.md"):
            self.assertIn(part, message)
        self.assertTrue(second.is_file())

    def test_every_later_file_with_the_same_id_is_rejected(self) -> None:
        self.put("ready", "1.md", "id: same")
        second = self.put("ready", "2.md", "id: same\ndepends: other")
        self.put("ready", "3.md", "id: other")
        third = self.put("ready", "4.md", "id: same")
        self.assertEqual(self.ready_order(), ["same", "other"])
        self.assertEqual([path for path, _ in self.queue.errors], [second, third])
        for _, message in self.queue.errors:
            self.assertIn("1.md", message)

    def test_file_name_is_also_an_id_another_file_can_repeat(self) -> None:
        self.put("ready", "a.md")
        second = self.put("ready", "b.md", "id: a")
        self.assertEqual(self.file_names(self.queue.ready_in_order()), ["a.md"])
        self.assertEqual([path for path, _ in self.queue.errors], [second])

    def test_duplicate_of_a_rejected_file_is_kept(self) -> None:
        bad = self.put("ready", "a.md", "id: same\nBAD")
        self.put("ready", "b.md", "id: same")
        self.assertEqual(self.file_names(self.queue.ready_in_order()), ["b.md"])
        self.assertEqual([path for path, _ in self.queue.errors], [bad])

    def test_rejected_files_are_recorded_in_file_name_order(self) -> None:
        self.put("ready", "a.md", "id: same")
        duplicate = self.put("ready", "b.md", "id: same")
        bad = self.put("ready", "c.md", "BAD")
        self.assertEqual(self.ready_order(), ["same"])
        self.assertEqual([path for path, _ in self.queue.errors], [duplicate, bad])

    def test_duplicate_errors_are_reset_on_each_call(self) -> None:
        self.put("ready", "a.md", "id: same")
        duplicate = self.put("ready", "b.md", "id: same")
        self.queue.ready_in_order()
        self.assertEqual(len(self.queue.errors), 1)
        duplicate.unlink()
        self.assertEqual(self.ready_order(), ["same"])
        self.assertEqual(self.queue.errors, [])

    def test_same_id_in_another_state_is_not_a_duplicate(self) -> None:
        self.put("failed", "a.md")
        self.put("failed", "a-2.md", "id: a")
        self.put("ready", "a.md")
        self.assertEqual(self.ready_order(), ["a"])
        self.assertEqual(self.queue.errors, [])
        self.assertEqual(len(self.queue.list_tasks("failed")), 2)
        self.assertEqual(self.queue.errors, [])

    def test_invalid_file_is_recorded_and_the_queue_keeps_going(self) -> None:
        self.put("ready", "a.md", "depends: c")
        bad = self.put("ready", "b.md", "BAD")
        self.put("ready", "c.md")
        self.assertEqual(self.ready_order(), ["c", "a"])
        self.assertEqual([path for path, _ in self.queue.errors], [bad])

    def test_drafts_are_never_returned(self) -> None:
        self.put("draft", "a.md")
        self.put("failed", "b.md")
        self.put("done", "c.md")
        self.assertEqual(self.ready_order(), [])


class DependenciesTest(QueueTestCase):
    def test_done_ids(self) -> None:
        self.assertEqual(self.queue.done_ids(), set())
        self.put("done", "a.md")
        self.put("done", "b.md", "id: custom")
        self.put("ready", "c.md")
        self.put("failed", "d.md")
        self.assertEqual(self.queue.done_ids(), {"a", "custom"})

    def test_done_ids_keeps_the_errors_of_the_last_listing(self) -> None:
        bad = self.put("ready", "a.md", "BAD")
        self.put("done", "b.md")
        self.put("done", "c.md", "BAD")
        self.queue.ready_in_order()
        self.assertEqual(self.queue.done_ids(), {"b"})
        self.assertEqual([path for path, _ in self.queue.errors], [bad])

    def test_unmet_dependencies(self) -> None:
        task = Task(id="t", title="t", goal="g", depends=["a", "b", "c"])
        self.assertEqual(self.queue.unmet_dependencies(task, {"b"}), ["a", "c"])
        self.assertEqual(self.queue.unmet_dependencies(task, {"a", "b", "c", "x"}), [])
        self.assertEqual(self.queue.unmet_dependencies(Task(id="u", title="u", goal="g"), set()), [])


class MoveTest(QueueTestCase):
    def test_move_puts_the_file_in_the_state_folder(self) -> None:
        source = self.put("ready", "a.md", "content")
        task = self.queue.list_tasks("ready")[0]
        moved = self.queue.move(task, "done")
        self.assertEqual(moved, self.root / "done" / "a.md")
        self.assertEqual(task.path, moved)
        self.assertFalse(source.exists())
        self.assertEqual(moved.read_text(encoding="utf-8"), "content")
        self.assertEqual(self.queue.done_ids(), {"a"})
        self.assertEqual(self.queue.list_tasks("ready"), [])

    def test_move_creates_a_missing_state_folder(self) -> None:
        self.put("ready", "a.md")
        task = self.queue.list_tasks("ready")[0]
        self.assertFalse((self.root / "failed").exists())
        self.assertTrue(self.queue.move(task, "failed").is_file())

    def test_name_collision_gets_a_numbered_suffix(self) -> None:
        self.put("failed", "a.md", "first")
        self.put("ready", "a.md", "second")
        task = self.queue.list_tasks("ready")[0]
        moved = self.queue.move(task, "failed")
        self.assertEqual(moved, self.root / "failed" / "a-2.md")
        self.assertEqual(task.path, moved)
        self.assertEqual((self.root / "failed" / "a.md").read_text(encoding="utf-8"), "first")
        self.assertEqual(moved.read_text(encoding="utf-8"), "second")

        self.put("ready", "a.md", "third")
        task = self.queue.list_tasks("ready")[0]
        moved = self.queue.move(task, "failed")
        self.assertEqual(moved, self.root / "failed" / "a-3.md")
        self.assertEqual(moved.read_text(encoding="utf-8"), "third")

    def test_collision_suffix_goes_before_the_last_suffix(self) -> None:
        self.put("done", "v1.2-fix.md")
        self.put("ready", "v1.2-fix.md")
        task = self.queue.list_tasks("ready")[0]
        self.assertEqual(self.queue.move(task, "done").name, "v1.2-fix-2.md")

    def test_move_to_the_folder_it_is_in_changes_nothing(self) -> None:
        source = self.put("ready", "a.md")
        task = self.queue.list_tasks("ready")[0]
        self.assertEqual(self.queue.move(task, "ready"), source)
        self.assertEqual([p.name for p in (self.root / "ready").iterdir()], ["a.md"])

    def test_move_refuses_an_unknown_state_and_a_task_without_a_file(self) -> None:
        source = self.put("ready", "a.md")
        task = self.queue.list_tasks("ready")[0]
        with self.assertRaises(ValueError):
            self.queue.move(task, "archive")
        self.assertTrue(source.exists())
        with self.assertRaises(ValueError):
            self.queue.move(Task(id="x", title="x", goal="g"), "done")

    def assert_one_line_naming(self, message: str, *parts: str) -> None:
        self.assertNotIn("\n", message)
        for part in parts:
            self.assertIn(part, message)

    def test_move_of_a_file_that_is_gone_is_a_one_line_error(self) -> None:
        source = self.put("ready", "a.md")
        task = self.queue.list_tasks("ready")[0]
        source.unlink()  # the user or the agent removed it while the task was running
        with self.assertRaises(LlmManagerError) as caught:
            self.queue.move(task, "done")
        message = str(caught.exception)
        self.assert_one_line_naming(message, str(source), str(self.root / "done"), os.strerror(errno.ENOENT))
        # Apart from the paths the text is English ASCII, whatever language the system reports errors in.
        rest = message.replace(str(source), "").replace(str(self.root / "done"), "")
        self.assertTrue(rest.isascii(), rest)
        self.assertEqual(task.path, source)
        self.assertEqual(list((self.root / "done").glob("*")), [])

    def test_move_of_a_file_the_system_will_not_release_is_a_one_line_error(self) -> None:
        source = self.put("ready", "a.md", "content")
        task = self.queue.list_tasks("ready")[0]
        locked = PermissionError(13, "Permission denied", str(source))
        with mock.patch.object(Path, "rename", side_effect=locked):
            with self.assertRaises(LlmManagerError) as caught:
                self.queue.move(task, "failed")
        self.assert_one_line_naming(str(caught.exception), str(source), "Permission denied")
        self.assertEqual(task.path, source)
        self.assertEqual(source.read_text(encoding="utf-8"), "content")

    def test_move_into_a_state_folder_that_cannot_be_created_is_a_one_line_error(self) -> None:
        source = self.put("ready", "a.md")
        task = self.queue.list_tasks("ready")[0]
        (self.root / "done").write_bytes(b"a file where the folder should be")
        with self.assertRaises(LlmManagerError) as caught:
            self.queue.move(task, "done")
        self.assert_one_line_naming(str(caught.exception), str(source))
        self.assertEqual(task.path, source)
        self.assertTrue(source.exists())


class DefaultLoaderTest(QueueTestCase):
    def test_default_loader_is_taskfile_load_task_imported_on_first_use(self) -> None:
        path = self.put("ready", "a.md")
        seen: list[Path] = []

        def load_task(p: Path) -> Task:
            seen.append(p)
            return Task(id="from-taskfile", title="t", goal="g", path=p)

        fake_module = types.ModuleType("llmmanager.taskfile")
        fake_module.__dict__["load_task"] = load_task

        # While the module cannot be imported, everything that does not load a file still works.
        with mock.patch.dict(sys.modules, {"llmmanager.taskfile": None}):
            queue = Queue(self.root)
            queue.ensure_dirs()
            self.assertEqual(queue.list_tasks("draft"), [])

        with mock.patch.dict(sys.modules, {"llmmanager.taskfile": fake_module}):
            self.assertEqual([task.id for task in queue.list_tasks("ready")], ["from-taskfile"])
        self.assertEqual(seen, [path])


if __name__ == "__main__":
    unittest.main()
