"""
database/__init__.py — Database Package Interface
=================================================
Exposes core database functions, helpers, transactions, and initialization tools.
"""

from database.db import (
    get_db,
    close_db,
    init_app,
    transaction,
    query_db,
    execute_db,
    execute_many,
)
from database.init_db import init_database, verify_database

__all__ = [
    "get_db",
    "close_db",
    "init_app",
    "transaction",
    "query_db",
    "execute_db",
    "execute_many",
    "init_database",
    "verify_database",
]
