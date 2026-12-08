"""
tests/test_database.py — Database Layer Unit Tests
==================================================
Validates:
- SQLite connection management and PRAGMA foreign_keys = ON.
- Schema creation separated from application routes.
- Transaction context manager commit & rollback behaviour.
- Parameterized query safety against SQL injection.
- Database error handling on invalid queries.
- Absence of fake college records.
- Flask CLI init-db command integration.
"""

import sqlite3
import pytest

from app import create_app
from database.db import get_db, query_db, execute_db, transaction
from database.init_db import init_database, verify_database


@pytest.fixture(scope="module")
def isolated_db_path(tmp_path_factory):
    """Create an isolated temporary SQLite database path so live campus.db is never modified."""
    return tmp_path_factory.mktemp("db_unit") / "test_schema.db"


@pytest.fixture(scope="module")
def app_instance(isolated_db_path):
    """Create Flask application instance bound to the isolated temporary database."""
    app = create_app("development")
    app.config["DATABASE_PATH"] = isolated_db_path
    yield app


@pytest.fixture(scope="module")
def db_connection(isolated_db_path):
    """Initialize isolated schema and return active connection."""
    init_database(db_path=isolated_db_path, drop_existing=True)
    conn = get_db(db_path=isolated_db_path)
    yield conn
    conn.close()


def test_tables_created(db_connection, isolated_db_path):
    """Verify all 10 expected schema tables exist."""
    assert verify_database(db_path=isolated_db_path) is True
    cursor = db_connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
    )
    tables = {row[0] for row in cursor.fetchall()}
    expected = {
        "buildings",
        "floors",
        "rooms",
        "facilities",
        "navigation_nodes",
        "staircases",
        "navigation_edges",
        "administrators",
        "uploaded_maps",
        "navigation_settings",
    }
    assert expected.issubset(tables)


def test_foreign_keys_enforced_every_connection(isolated_db_path):
    """Verify PRAGMA foreign_keys is ON for every new connection."""
    conn = get_db(db_path=isolated_db_path)
    try:
        row = conn.execute("PRAGMA foreign_keys;").fetchone()
        assert row[0] == 1
    finally:
        conn.close()


def test_reusable_connection_in_context(app_instance):
    """Verify get_db() reuses the same connection within an app context."""
    with app_instance.app_context():
        conn1 = get_db()
        conn2 = get_db()
        assert conn1 is conn2


def test_no_fake_college_data(db_connection):
    """Verify no mock/invented college entities exist."""
    tables = ["buildings", "floors", "rooms", "facilities", "navigation_nodes", "navigation_edges"]
    for tbl in tables:
        row = query_db(f"SELECT COUNT(*) AS cnt FROM {tbl}", one=True, db=db_connection)
        assert row["cnt"] == 0, f"Found unexpected records in {tbl}"


def test_navigation_settings_seeded(db_connection):
    """Verify algorithmic parameters are seeded without fake campus data."""
    settings = query_db("SELECT setting_key, setting_value FROM navigation_settings", db=db_connection)
    keys = {s["setting_key"] for s in settings}
    expected_keys = {
        "walking_speed_mps",
        "stair_penalty_seconds",
        "elevator_wait_seconds",
        "k_shortest_paths_count",
        "accessible_only_default",
        "map_coordinate_scale",
    }
    assert expected_keys.issubset(keys)


def test_foreign_key_violation_blocked(db_connection):
    """Verify foreign key constraint blocks orphan records."""
    with pytest.raises(sqlite3.IntegrityError):
        execute_db(
            "INSERT INTO floors (building_id, floor_number, floor_name) VALUES (?, ?, ?)",
            (9999, 1, "Orphan Floor"),
            db=db_connection
        )


def test_parameterized_query_injection_safety(db_connection):
    """Verify parameterized SQL safely handles malicious inputs without injecting."""
    malicious_code = "BLOCK'; DROP TABLE navigation_settings; --"
    b_id, _ = execute_db(
        "INSERT INTO buildings (building_code, building_name) VALUES (?, ?)",
        (malicious_code, "Injection Test Block"),
        db=db_connection
    )
    assert b_id > 0

    row = query_db("SELECT COUNT(*) AS cnt FROM navigation_settings", one=True, db=db_connection)
    assert row["cnt"] > 0

    execute_db("DELETE FROM buildings WHERE id = ?", (b_id,), db=db_connection)


def test_transaction_commit_on_success(db_connection):
    """Verify transaction context manager commits multiple statements atomically."""
    with transaction(db=db_connection) as conn:
        b_id, _ = execute_db(
            "INSERT INTO buildings (building_code, building_name) VALUES (?, ?)",
            ("TX_PASS", "Atomic Building"),
            commit=False,
            db=conn
        )
        execute_db(
            "INSERT INTO floors (building_id, floor_number, floor_name) VALUES (?, ?, ?)",
            (b_id, 0, "Ground Floor"),
            commit=False,
            db=conn
        )

    saved_floor = query_db("SELECT * FROM floors WHERE building_id = ?", (b_id,), one=True, db=db_connection)
    assert saved_floor is not None
    assert saved_floor["floor_name"] == "Ground Floor"

    execute_db("DELETE FROM buildings WHERE id = ?", (b_id,), db=db_connection)


def test_transaction_rollback_on_error(db_connection):
    """Verify transaction rolls back all statements if an exception occurs."""
    b_id = None
    try:
        with transaction(db=db_connection) as conn:
            b_id, _ = execute_db(
                "INSERT INTO buildings (building_code, building_name) VALUES (?, ?)",
                ("TX_FAIL", "Rollback Building"),
                commit=False,
                db=conn
            )
            execute_db(
                "INSERT INTO floors (building_id, floor_number, floor_name) VALUES (?, ?, ?)",
                (9999, 1, "Invalid Floor"),
                commit=False,
                db=conn
            )
    except sqlite3.IntegrityError:
        pass

    row = query_db("SELECT * FROM buildings WHERE building_code = 'TX_FAIL'", one=True, db=db_connection)
    assert row is None


def test_edge_constraints(db_connection):
    """Verify navigation edge constraints: start != end and distance > 0."""
    b_id, _ = execute_db(
        "INSERT INTO buildings (building_code, building_name) VALUES (?, ?)",
        ("TEST_EDGE", "Edge Constraint Block"),
        db=db_connection
    )
    f_id, _ = execute_db(
        "INSERT INTO floors (building_id, floor_number, floor_name) VALUES (?, ?, ?)",
        (b_id, 0, "Ground Floor"),
        db=db_connection
    )
    n1_id, _ = execute_db(
        "INSERT INTO navigation_nodes (floor_id, node_type, x_coord, y_coord) VALUES (?, ?, ?, ?)",
        (f_id, "corridor_waypoint", 10.0, 20.0),
        db=db_connection
    )
    n2_id, _ = execute_db(
        "INSERT INTO navigation_nodes (floor_id, node_type, x_coord, y_coord) VALUES (?, ?, ?, ?)",
        (f_id, "corridor_intersection", 30.0, 40.0),
        db=db_connection
    )

    with pytest.raises(sqlite3.IntegrityError):
        execute_db(
            "INSERT INTO navigation_edges (start_node_id, end_node_id, distance_metres) VALUES (?, ?, ?)",
            (n1_id, n1_id, 5.0),
            db=db_connection
        )

    with pytest.raises(sqlite3.IntegrityError):
        execute_db(
            "INSERT INTO navigation_edges (start_node_id, end_node_id, distance_metres) VALUES (?, ?, ?)",
            (n1_id, n2_id, -1.0),
            db=db_connection
        )

    execute_db("DELETE FROM buildings WHERE id = ?", (b_id,), db=db_connection)


def test_flask_cli_init_db(app_instance, monkeypatch, isolated_db_path):
    """Verify 'flask init-db' CLI command executes against COLLEGE_NAV_DATABASE_PATH and reports success."""
    monkeypatch.setenv("COLLEGE_NAV_DATABASE_PATH", str(isolated_db_path))
    runner = app_instance.test_cli_runner()
    result = runner.invoke(args=["init-db"])
    assert result.exit_code == 0
    assert "Database initialized successfully" in result.output
