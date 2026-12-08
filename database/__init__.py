"""
database/__init__.py — Database Package Interface
=================================================
Exposes core database functions, helpers, transactions, exceptions, and initialization tools.
"""

from database.db import (
    CompatRow,
    DatabaseError,
    DatabaseIntegrityError,
    PostgresCompatConnection,
    close_db,
    execute_db,
    execute_many,
    get_db,
    init_app,
    is_postgres_connection,
    list_tables,
    query_db,
    transaction,
    translate_sql_for_postgres,
)
from database.init_db import init_database, verify_database

__all__ = [
    "CompatRow",
    "DatabaseError",
    "DatabaseIntegrityError",
    "PostgresCompatConnection",
    "close_db",
    "execute_db",
    "execute_many",
    "get_db",
    "init_app",
    "init_database",
    "is_postgres_connection",
    "list_tables",
    "query_db",
    "transaction",
    "translate_sql_for_postgres",
    "verify_database",
]
