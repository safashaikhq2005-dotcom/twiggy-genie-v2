"""
Live Neon PostgreSQL connectivity & dataset verification script.
Reads DATABASE_URL from .env (never prints credentials).
"""
import os
from pathlib import Path
from dotenv import load_dotenv
import psycopg2

load_dotenv(Path(__file__).resolve().parent / ".env")

EXPECTED = {
    "restaurants": 120,
    "dishes": 3000,
    "intents": 40,
    "dish_embeddings": 3000,
}

EXTRA_TABLES = [
    "users",
    "tokens",
    "orders",
    "order_events",
    "agent_conversations",
    "agent_tool_logs",
]

try:
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise ValueError("DATABASE_URL is missing in .env")

    conn = psycopg2.connect(dsn, connect_timeout=10)
    cur = conn.cursor()

    cur.execute("SELECT current_database(), current_user, version();")
    print("DATABASE CONNECTED SUCCESSFULLY")
    print(cur.fetchone())

    cur.execute("SELECT extname FROM pg_extension WHERE extname = 'vector';")
    pgv = cur.fetchone()
    print(f"PGVECTOR ENABLED: {bool(pgv)}")

    print("\n--- Table Counts ---")
    for table, expected_count in EXPECTED.items():
        cur.execute(f"SELECT COUNT(*) FROM {table};")
        actual = cur.fetchone()[0]
        status = "OK" if actual == expected_count else f"MISMATCH (expected {expected_count})"
        print(f"{table}: {actual} [{status}]")

    for table in EXTRA_TABLES:
        cur.execute(f"SELECT COUNT(*) FROM {table};")
        print(f"{table}: {cur.fetchone()[0]}")

    cur.close()
    conn.close()

except Exception as e:
    print("DATABASE CONNECTION FAILED")
    print(type(e).__name__, str(e))
