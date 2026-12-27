"""在仓库根目录运行 PYTHONPATH=. uv run --directory backend --locked python tests/benchmark_file_library.py。"""
import sqlite3
from contextlib import closing
from statistics import median
from time import perf_counter
from uuid import UUID

from test_task_files import TaskFileTests


def populate(test, groups):
    directory = test.db.with_name(test.db.name + ".files")
    directory.mkdir(exist_ok=True)
    with closing(sqlite3.connect(test.db)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        for group in range(groups):
            sequence = group + 1
            db.execute("""INSERT INTO tasks (sequence, owner_id, id, title, "group", priority, due, done, version)
                          VALUES (?, 1, ?, ?, '算法组', '中', '2027-01-09', 0, 1)""",
                       (sequence, UUID(int=sequence).hex, f"底盘联调 {group}"))
            db.execute("INSERT INTO task_assignments VALUES (?, 2)", (sequence,))
            entry = UUID(int=1000000 + sequence).hex
            db.execute("""INSERT INTO task_entries
                          (id, task_sequence, author_id, assignee_id, kind, text, created_at, filename, disk_id)
                          VALUES (?, ?, 2, 2, 'comment', '联调记录', ?, ?, ?)""",
                       (entry, sequence, 1700000000 + group * 10, f"数据{group}.zip", UUID(int=group * 10 + 1).hex))
            for position in range(10):
                index = group * 10 + position
                key = UUID(int=index + 1).hex
                (directory / key).write_bytes(bytes(1 + index % 512))
                if position:
                    comment = position > 5
                    db.execute("""INSERT INTO task_files
                                  (id, uploader_id, created_at, task_sequence, entry_id, position, filename, content)
                                  VALUES (?, ?, ?, ?, ?, ?, ?, X'')""",
                               (key, 2 if comment else 1, 1700000000 + index, sequence,
                                entry if comment else None, (position - 1) % 5, f"记录{index}.txt"))
        db.commit()


def run():
    groups = 1000
    rounds = 15
    test = TaskFileTests()
    test.setUp()
    try:
        populate(test, groups)
        count = groups * 10
        total = sum(1 + i % 512 for i in range(count))
        cases = {
            "最新": {}, "大小": {"order": "size"}, "搜索": {"q": "数据 ZIP 底盘"},
            "连续翻页": {}, "更换搜索词": {}, "我的": {"view": "mine"}, "回收站": {"view": "trash"},
            "交替用户": {},
        }
        for label, params in cases.items():
            samples = []
            for turn in range(rounds + 1):
                if label == "连续翻页":
                    params = {"offset": (turn + 20) * 40}
                if label == "更换搜索词":
                    params = {"q": f"记录{turn + 40} 底盘"}
                actor = test.member if label == "交替用户" and turn % 2 == 0 else test.owner
                start = perf_counter()
                page = test.library(actor, **params)
                samples.append((perf_counter() - start) * 1000)
                if label == "连续翻页":
                    assert page["items"][0]["filename"] == f"记录{count - 1 - params['offset']}.txt"
                if label == "更换搜索词":
                    assert all(item["filename"].startswith(f"记录{turn + 40}") for item in page["items"])
                expected = {"搜索": groups, "我的": count // 2, "回收站": 0,
                            "更换搜索词": 99 + int(turn % 10 != 0)}.get(label, count)
                assert page["count"] == expected
                assert len(page["items"]) == min(expected, 40)
                if expected == count:
                    assert page["bytes"] == total
                if label == "大小":
                    assert page["items"][0]["size"] == min(count, 512)
                if label == "搜索":
                    assert all(item["legacy"] for item in page["items"])
                if label == "交替用户":
                    assert bool(page["items"][0]["reason"]) == (actor == test.owner)
            print(f"{label}  首次 {samples[0]:.2f} ms  后续 {rounds} 次中位数 {median(samples[1:]):.2f} ms", flush=True)
    finally:
        test.doCleanups()


if __name__ == "__main__":
    run()
