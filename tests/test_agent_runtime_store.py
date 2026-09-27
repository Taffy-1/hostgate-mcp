from __future__ import annotations

import sqlite3

import pytest

from agent_runtime import (
    AgentRuntimeStore,
    AgentRuntimeValidationError,
    ClarificationPolicy,
    IdempotencyConflictError,
    InvalidTransitionError,
    SCHEMA_VERSION,
    SchemaVersionError,
    StaleStateError,
    TaskBudget,
    TaskNotFoundError,
    TaskStatus,
)
from agent_runtime.enums import EventType
from agent_runtime.schema import REQUIRED_TABLES


def _store(tmp_path) -> AgentRuntimeStore:
    return AgentRuntimeStore(tmp_path / "agent-runtime.db")


def _count_rows(path, table: str) -> int:
    with sqlite3.connect(path) as db:
        row = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    assert row is not None
    return int(row[0])


def test_store_initializes_versioned_full_schema(tmp_path):
    store = _store(tmp_path)
    assert store.schema_version == SCHEMA_VERSION

    with sqlite3.connect(store.database_path) as db:
        tables = {
            str(row[0])
            for row in db.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table'
                  AND name NOT LIKE 'sqlite_%'
                """
            ).fetchall()
        }
        version_row = db.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()

    assert REQUIRED_TABLES <= tables
    assert version_row is not None
    assert int(version_row[0]) == SCHEMA_VERSION


def test_store_rejects_unversioned_nonempty_database(tmp_path):
    path = tmp_path / "agent-runtime.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE unexpected(id INTEGER PRIMARY KEY)")
        db.commit()

    with pytest.raises(SchemaVersionError):
        AgentRuntimeStore(path)


def test_store_rejects_future_schema_version(tmp_path):
    path = tmp_path / "agent-runtime.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO schema_meta(key, value) VALUES ('schema_version', '999')"
        )
        db.commit()

    with pytest.raises(SchemaVersionError, match="newer schema"):
        AgentRuntimeStore(path)


def test_create_task_persists_draft_state_budget_and_event(tmp_path):
    store = _store(tmp_path)
    budget = TaskBudget(
        max_steps=8,
        max_retries_per_step=2,
        max_replans=1,
        max_tool_calls=50,
        max_execution_time_seconds=900,
    )

    result = store.create_task(
        objective="Implement transactional task state.",
        operation_id="op-create-1",
        clarification_policy=ClarificationPolicy.STRICT,
        budget=budget,
    )

    assert result.replayed is False
    assert result.task.status is TaskStatus.DRAFT
    assert result.task.state_version == 1
    assert result.task.clarification_policy is ClarificationPolicy.STRICT
    assert result.task.budget == budget

    reloaded = store.get_task(result.task.task_id)
    assert reloaded == result.task

    events = store.list_events(result.task.task_id)
    assert len(events) == 1
    assert events[0].sequence == 1
    assert events[0].event_type is EventType.TASK_CREATED


@pytest.mark.parametrize(
    "criterion",
    (
        "Task reaches terminal completion",
        "任务达到终态",
    ),
)
def test_create_task_rejects_self_referential_terminal_completion_criterion(
    tmp_path,
    criterion,
):
    store = _store(tmp_path)

    with pytest.raises(
        AgentRuntimeValidationError,
        match="self-referential terminal-state",
    ):
        store.create_task(
            objective="Validate the completion contract.",
            operation_id=f"reject-terminal-{criterion}",
            completion_criteria=(criterion,),
        )


def test_create_task_same_operation_replays_without_duplicate_rows(tmp_path):
    store = _store(tmp_path)

    first = store.create_task(
        objective="Build a state machine.",
        operation_id="op-create-idempotent",
    )
    second = store.create_task(
        objective="Build a state machine.",
        operation_id="op-create-idempotent",
    )

    assert first.replayed is False
    assert second.replayed is True
    assert second.task == first.task
    assert _count_rows(store.database_path, "tasks") == 1
    assert _count_rows(store.database_path, "events") == 1
    assert _count_rows(store.database_path, "operations") == 1


def test_create_task_operation_id_conflict_is_rejected(tmp_path):
    store = _store(tmp_path)
    store.create_task(
        objective="First objective.",
        operation_id="op-create-conflict",
    )

    with pytest.raises(IdempotencyConflictError):
        store.create_task(
            objective="Different objective.",
            operation_id="op-create-conflict",
        )

    assert _count_rows(store.database_path, "tasks") == 1


def test_transition_task_increments_version_and_event_sequence(tmp_path):
    store = _store(tmp_path)
    created = store.create_task(
        objective="Transition me.",
        operation_id="op-create-transition",
    )

    transitioned = store.transition_task(
        task_id=created.task.task_id,
        target_status=TaskStatus.PLANNING,
        expected_state_version=1,
        operation_id="op-transition-1",
        summary="Start planning.",
    )

    assert transitioned.replayed is False
    assert transitioned.task.status is TaskStatus.PLANNING
    assert transitioned.task.state_version == 2
    assert transitioned.task.status_summary == "Start planning."

    events = store.list_events(created.task.task_id)
    assert [event.sequence for event in events] == [1, 2]
    assert events[1].event_type is EventType.TASK_STATE_CHANGED
    assert events[1].metadata == {
        "from_status": "DRAFT",
        "state_version": 2,
        "to_status": "PLANNING",
    }


def test_transition_replay_returns_original_snapshot_without_second_event(tmp_path):
    store = _store(tmp_path)
    created = store.create_task(
        objective="Replay transitions.",
        operation_id="op-create-replay",
    )

    planning = store.transition_task(
        task_id=created.task.task_id,
        target_status=TaskStatus.PLANNING,
        expected_state_version=1,
        operation_id="op-to-planning",
    )
    ready = store.transition_task(
        task_id=created.task.task_id,
        target_status=TaskStatus.READY,
        expected_state_version=2,
        operation_id="op-to-ready",
    )
    replay = store.transition_task(
        task_id=created.task.task_id,
        target_status=TaskStatus.PLANNING,
        expected_state_version=1,
        operation_id="op-to-planning",
    )

    assert planning.task.state_version == 2
    assert ready.task.state_version == 3
    assert replay.replayed is True
    assert replay.task == planning.task
    assert store.get_task(created.task.task_id) == ready.task
    assert len(store.list_events(created.task.task_id)) == 3


def test_transition_rejects_stale_state_without_partial_write(tmp_path):
    store = _store(tmp_path)
    created = store.create_task(
        objective="Reject stale writes.",
        operation_id="op-create-stale",
    )

    with pytest.raises(StaleStateError) as exc_info:
        store.transition_task(
            task_id=created.task.task_id,
            target_status=TaskStatus.PLANNING,
            expected_state_version=2,
            operation_id="op-stale-transition",
        )

    assert exc_info.value.actual_state_version == 1
    assert store.get_task(created.task.task_id).state_version == 1
    assert len(store.list_events(created.task.task_id)) == 1
    assert _count_rows(store.database_path, "operations") == 1


def test_transition_rejects_illegal_jump_without_partial_write(tmp_path):
    store = _store(tmp_path)
    created = store.create_task(
        objective="Do not skip planning.",
        operation_id="op-create-illegal",
    )

    with pytest.raises(InvalidTransitionError):
        store.transition_task(
            task_id=created.task.task_id,
            target_status=TaskStatus.RUNNING,
            expected_state_version=1,
            operation_id="op-illegal-transition",
        )

    current = store.get_task(created.task.task_id)
    assert current.status is TaskStatus.DRAFT
    assert current.state_version == 1
    assert len(store.list_events(created.task.task_id)) == 1
    assert _count_rows(store.database_path, "operations") == 1


def test_transition_operation_id_conflict_is_rejected(tmp_path):
    store = _store(tmp_path)
    created = store.create_task(
        objective="Conflict transition keys.",
        operation_id="op-create-transition-conflict",
    )
    store.transition_task(
        task_id=created.task.task_id,
        target_status=TaskStatus.PLANNING,
        expected_state_version=1,
        operation_id="op-transition-conflict",
    )

    with pytest.raises(IdempotencyConflictError):
        store.transition_task(
            task_id=created.task.task_id,
            target_status=TaskStatus.CANCELLED,
            expected_state_version=2,
            operation_id="op-transition-conflict",
        )

    current = store.get_task(created.task.task_id)
    assert current.status is TaskStatus.PLANNING
    assert current.state_version == 2


def test_transaction_rolls_back_state_when_event_insert_fails(
    tmp_path,
    monkeypatch,
):
    store = _store(tmp_path)
    created = store.create_task(
        objective="Rollback state and event together.",
        operation_id="op-create-rollback",
    )

    def fail_event(*_args, **_kwargs):
        raise RuntimeError("synthetic event failure")

    monkeypatch.setattr(store, "_insert_event", fail_event)

    with pytest.raises(RuntimeError, match="synthetic event failure"):
        store.transition_task(
            task_id=created.task.task_id,
            target_status=TaskStatus.PLANNING,
            expected_state_version=1,
            operation_id="op-transition-rollback",
        )

    current = store.get_task(created.task.task_id)
    assert current.status is TaskStatus.DRAFT
    assert current.state_version == 1
    assert _count_rows(store.database_path, "events") == 1
    assert _count_rows(store.database_path, "operations") == 1


def test_store_reloads_task_after_new_instance(tmp_path):
    path = tmp_path / "agent-runtime.db"
    first_store = AgentRuntimeStore(path)
    created = first_store.create_task(
        objective="Survive process restart.",
        operation_id="op-create-restart",
    )

    second_store = AgentRuntimeStore(path)
    assert second_store.get_task(created.task.task_id) == created.task
    assert second_store.schema_version == SCHEMA_VERSION


def test_get_unknown_task_is_explicit(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(TaskNotFoundError, match="Task not found"):
        store.get_task("task_missing")


def test_concurrent_same_state_version_allows_only_one_writer(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    path = tmp_path / "agent-runtime.db"
    creator = AgentRuntimeStore(path)
    created = creator.create_task(
        objective="Serialize concurrent state writers.",
        operation_id="op-create-concurrent",
    )

    stores = [AgentRuntimeStore(path), AgentRuntimeStore(path)]
    barrier = threading.Barrier(2)

    def worker(store, operation_id, target):
        barrier.wait(timeout=5)
        try:
            result = store.transition_task(
                task_id=created.task.task_id,
                target_status=target,
                expected_state_version=1,
                operation_id=operation_id,
            )
            return ("ok", result.task.status)
        except StaleStateError as exc:
            return ("stale", exc.actual_state_version)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                worker,
                stores[0],
                "op-concurrent-planning",
                TaskStatus.PLANNING,
            ),
            pool.submit(
                worker,
                stores[1],
                "op-concurrent-cancel",
                TaskStatus.CANCELLED,
            ),
        ]
        outcomes = [future.result(timeout=10) for future in futures]

    assert [item[0] for item in outcomes].count("ok") == 1
    assert [item[0] for item in outcomes].count("stale") == 1
    assert creator.get_task(created.task.task_id).state_version == 2
    assert len(creator.list_events(created.task.task_id)) == 2
    assert _count_rows(path, "operations") == 2


def test_concurrent_same_operation_id_executes_once_and_replays_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    path = tmp_path / "agent-runtime.db"
    creator = AgentRuntimeStore(path)
    created = creator.create_task(
        objective="Replay duplicate concurrent requests.",
        operation_id="op-create-concurrent-replay",
    )

    stores = [AgentRuntimeStore(path), AgentRuntimeStore(path)]
    barrier = threading.Barrier(2)

    def worker(store):
        barrier.wait(timeout=5)
        return store.transition_task(
            task_id=created.task.task_id,
            target_status=TaskStatus.PLANNING,
            expected_state_version=1,
            operation_id="op-concurrent-same-key",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, store) for store in stores]
        results = [future.result(timeout=10) for future in futures]

    assert sorted(result.replayed for result in results) == [False, True]
    assert all(result.task.state_version == 2 for result in results)
    assert all(result.task.status is TaskStatus.PLANNING for result in results)
    assert creator.get_task(created.task.task_id).state_version == 2
    assert len(creator.list_events(created.task.task_id)) == 2
    assert _count_rows(path, "operations") == 2


def test_schema_v1_is_migrated_to_v2(tmp_path):
    path = tmp_path / "agent-runtime-v1.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1')"
        )
        db.execute("CREATE TABLE tasks(task_id TEXT PRIMARY KEY)")
        for table in (
            "plan_revisions",
            "steps",
            "assumptions",
            "evidence",
            "events",
            "operations",
            "workspaces",
        ):
            db.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY)")
        db.commit()

    store = AgentRuntimeStore(path)
    assert store.schema_version == SCHEMA_VERSION == 2

    with sqlite3.connect(path) as db:
        tables = {
            str(row[0])
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        task_columns = {
            str(row[1])
            for row in db.execute("PRAGMA table_info(tasks)").fetchall()
        }
        version = db.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()

    assert "clarifications" in tables
    assert "completion_criteria_json" in task_columns
    assert version is not None and int(version[0]) == 2
