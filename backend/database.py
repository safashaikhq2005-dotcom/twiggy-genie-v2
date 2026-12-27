"""
SQLite data layer for Twiggy Genie (M1, M2, M3, M5).
Seeded directly from twiggy_genie_v1 (120 restaurants, 3,000 dishes, 40 intents).
Preserves exact IDs (R001-R120, D0001-D3000) required by automated tests.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import os
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .guardrails import (
    CONFIRMATION_TTL_SECONDS,
    HIGH_VALUE_THRESHOLD_INR,
    compute_cart_hash,
    detect_and_sanitize_text,
    normalize_allergens,
    normalize_diet,
)

# Default city-center coordinates used when a user's profile has a city but no explicit lat/lng.
CITY_CENTERS: Dict[str, Tuple[float, float]] = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
}

ORDER_LIFECYCLE = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
]

DB_LOCK = threading.RLock()


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def compute_eta_minutes(
    prep_minutes: int, rest_lat: float, rest_lng: float, user_lat: float, user_lng: float
) -> Tuple[int, float]:
    dist_km = haversine_km(rest_lat, rest_lng, user_lat, user_lng)
    # Average urban delivery speed ~22 km/h => ~2.7 min/km + 4 min pickup/handoff
    travel_min = round(dist_km * 2.7 + 4)
    return int(prep_minutes) + int(max(5, travel_min)), round(dist_km, 2)


def hash_password(password: str, salt: Optional[str] = None) -> str:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 100_000)
    return f"{s}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
    except ValueError:
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return hmac.compare_digest(check, digest)




_PG_POOLS: Dict[str, Any] = {}
_PG_POOL_LOCK = threading.Lock()
_CONN_LAST_OK: Dict[int, float] = {}
_PG_HEALTHCHECK_INTERVAL_SEC = float(os.environ.get("PG_HEALTHCHECK_INTERVAL_SEC", "30.0"))
_PG_POOL_ACQUIRE_TIMEOUT = float(os.environ.get("PG_POOL_ACQUIRE_TIMEOUT", "5.0"))
TOKEN_TTL_SECONDS = int(os.environ.get("TOKEN_TTL_SECONDS", str(7 * 86400)))
EMBEDDING_DIM = 128


class _NoopLock:
    """Zero-overhead context manager used for PostgreSQL where the pool handles concurrency."""
    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


_NOOP_LOCK = _NoopLock()


def _get_pg_pool(dsn: str):
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://"):]
    with _PG_POOL_LOCK:
        if dsn not in _PG_POOLS:
            from psycopg2 import pool as pg_pool  # type: ignore
            import psycopg2.extras  # type: ignore
            max_conn = int(os.environ.get("PG_POOL_MAX", "20"))
            min_conn = int(os.environ.get("PG_POOL_MIN", "2"))
            _PG_POOLS[dsn] = pg_pool.ThreadedConnectionPool(
                min_conn,
                max_conn,
                dsn,
                cursor_factory=psycopg2.extras.RealDictCursor,
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=5,
            )
        return _PG_POOLS[dsn]


class _PgConnAdapter:
    """Pooled psycopg2 wrapper with backoff on pool exhaustion and TTL-gated health checks."""
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool = _get_pg_pool(dsn)
        self._conn = self._acquire_healthy_conn()

    def _getconn_with_retry(self):
        from psycopg2 import pool as pg_pool  # type: ignore
        deadline = time.monotonic() + _PG_POOL_ACQUIRE_TIMEOUT
        delay = 0.05
        while True:
            try:
                return self._pool.getconn()
            except pg_pool.PoolError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"DB_POOL_EXHAUSTED: timed out after {_PG_POOL_ACQUIRE_TIMEOUT}s") from exc
                time.sleep(delay)
                delay = min(delay * 2, 0.5)

    def _acquire_healthy_conn(self):
        import psycopg2  # type: ignore
        now = time.monotonic()
        for attempt in range(3):
            conn = self._getconn_with_retry()
            try:
                if getattr(conn, "closed", 0):
                    _CONN_LAST_OK.pop(id(conn), None)
                    self._pool.putconn(conn, close=True)
                    continue
                conn.autocommit = False
                # Only ping if connection hasn't been verified recently (avoids SELECT 1 on every checkout)
                last_ok = _CONN_LAST_OK.get(id(conn), 0.0)
                if (now - last_ok) >= _PG_HEALTHCHECK_INTERVAL_SEC:
                    cur = conn.cursor()
                    cur.execute("SELECT 1")
                    cur.fetchone()
                    conn.commit()
                    _CONN_LAST_OK[id(conn)] = time.monotonic()
                return conn
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                _CONN_LAST_OK.pop(id(conn), None)
                try:
                    self._pool.putconn(conn, close=True)
                except Exception:
                    pass
                if attempt == 2:
                    # Recreate pool if Neon proxy recycled everything
                    with _PG_POOL_LOCK:
                        _PG_POOLS.pop(self._dsn, None)
                    self._pool = _get_pg_pool(self._dsn)
                    fresh = self._getconn_with_retry()
                    fresh.autocommit = False
                    _CONN_LAST_OK[id(fresh)] = time.monotonic()
                    return fresh
        conn = self._getconn_with_retry()
        conn.autocommit = False
        return conn

    def __enter__(self) -> "_PgConnAdapter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        is_closed = bool(getattr(self._conn, "closed", 0))
        try:
            if not is_closed:
                if exc_type is None:
                    self._conn.commit()
                    _CONN_LAST_OK[id(self._conn)] = time.monotonic()
                else:
                    self._conn.rollback()
        except Exception:
            is_closed = True
        finally:
            if is_closed:
                _CONN_LAST_OK.pop(id(self._conn), None)
            try:
                self._pool.putconn(self._conn, close=is_closed)
            except Exception:
                pass

    def execute(self, sql: str, params: Tuple[Any, ...] | List[Any] = ()):
        pg_sql = sql.replace("?", "%s")
        # Convert sqlite row_factory-style numeric index access transparently via RealDictCursor wrapper
        cur = self._conn.cursor()
        cur.execute(pg_sql, tuple(params) if params else None)
        return _PgCursorAdapter(cur)

    def executescript(self, script: str) -> None:
        cur = self._conn.cursor()
        for stmt in script.split(";"):
            stmt = stmt.strip()
            if not stmt or stmt.upper().startswith("PRAGMA"):
                continue
            pg_stmt = stmt.replace("REAL", "DOUBLE PRECISION")
            cur.execute(pg_stmt)


class _PgCursorAdapter:
    def __init__(self, cur) -> None:
        self._cur = cur

    @property
    def rowcount(self) -> int:
        return int(getattr(self._cur, "rowcount", -1))

    def _wrap_row(self, row):
        if row is None:
            return None
        return _DualRow(row)

    def fetchone(self):
        return self._wrap_row(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap_row(r) for r in self._cur.fetchall()]


class _DualRow(dict):
    """Allows both row['col'] and row[0] indexing (matching sqlite3.Row)."""
    def __init__(self, d: dict) -> None:
        super().__init__(d)
        self._values = list(d.values())

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _Pg8000CursorAdapter:
    """Cursor wrapper for pure-Python pg8000.dbapi returning _DualRow objects."""
    def __init__(self, cur) -> None:
        self._cur = cur
        self._cols = [d[0] for d in (cur.description or [])]

    @property
    def rowcount(self) -> int:
        return int(getattr(self._cur, "rowcount", -1))

    def _wrap_row(self, row):
        if row is None:
            return None
        return _DualRow(dict(zip(self._cols, row)))

    def fetchone(self):
        return self._wrap_row(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap_row(r) for r in self._cur.fetchall()]


def _pg8000_connect(dsn: str):
    import ssl
    import urllib.parse as _urlparse
    import pg8000.dbapi as _pg8000  # type: ignore

    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://"):]
    p = _urlparse.urlparse(dsn)
    qs = _urlparse.parse_qs(p.query)
    sslmode = (qs.get("sslmode") or ["require"])[0].lower()
    ssl_ctx = None if sslmode == "disable" else ssl.create_default_context()
    return _pg8000.connect(
        user=_urlparse.unquote(p.username or ""),
        password=_urlparse.unquote(p.password or ""),
        host=p.hostname or "localhost",
        port=int(p.port or 5432),
        database=(p.path or "/").lstrip("/") or "postgres",
        ssl_context=ssl_ctx,
        timeout=30,
    )


class _Pg8000ConnAdapter:
    """Pure-Python pg8000 fallback adapter used when psycopg2 native DLL is blocked on Windows."""
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._conn = _pg8000_connect(dsn)
        self._conn.autocommit = False

    def __enter__(self) -> "_Pg8000ConnAdapter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            try:
                self._conn.close()
            except Exception:
                pass

    def execute(self, sql: str, params: Tuple[Any, ...] | List[Any] = ()):
        pg_sql = sql.replace("?", "%s")
        cur = self._conn.cursor()
        if params:
            cur.execute(pg_sql, tuple(params))
        else:
            cur.execute(pg_sql)
        return _Pg8000CursorAdapter(cur)

    def executescript(self, script: str) -> None:
        cur = self._conn.cursor()
        for stmt in script.split(";"):
            stmt = stmt.strip()
            if not stmt or stmt.upper().startswith("PRAGMA"):
                continue
            pg_stmt = stmt.replace("REAL", "DOUBLE PRECISION")
            cur.execute(pg_stmt)


_PG_DRIVER_CACHE: Optional[str] = None


def _select_pg_driver() -> str:
    """Prefer psycopg2 (Linux/Render); fall back to pure-Python pg8000 when psycopg2 DLL is blocked."""
    global _PG_DRIVER_CACHE
    if _PG_DRIVER_CACHE is not None:
        return _PG_DRIVER_CACHE
    try:
        import psycopg2  # noqa: F401
        from psycopg2 import pool as _pg_pool  # noqa: F401
        _PG_DRIVER_CACHE = "psycopg2"
    except ImportError:
        try:
            import pg8000.dbapi  # noqa: F401
            _PG_DRIVER_CACHE = "pg8000"
            print("[TwiggyDB] psycopg2 unavailable (or DLL blocked); using pure-Python pg8000 for PostgreSQL.", flush=True)
        except ImportError:
            _PG_DRIVER_CACHE = "psycopg2"
    return _PG_DRIVER_CACHE


class _SqliteConnAdapter:
    """SQLite connection wrapper that commits/rolls back AND closes on exit (prevents Windows WinError 32 locks)."""
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __enter__(self) -> sqlite3.Connection:
        return self._conn

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


class TwiggyDB:
    def __init__(self, db_path: str, data_dir: str, database_url: Optional[str] = None) -> None:
        self.db_path = db_path
        self.data_dir = Path(data_dir)
        self.database_url = (database_url if database_url is not None else os.environ.get("DATABASE_URL", "")).strip()
        self.engine = "postgresql" if self.database_url.startswith(("postgres://", "postgresql://")) else "sqlite"
        if os.environ.get("REQUIRE_POSTGRES", "").strip().lower() in ("1", "true", "yes") and self.engine != "postgresql":
            raise RuntimeError(
                "REQUIRE_POSTGRES is enabled, but DATABASE_URL is missing or not a valid PostgreSQL URL. "
                "Refusing to fall back to ephemeral SQLite in production."
            )
        self.pgvector_enabled = False
        if self.engine == "sqlite":
            os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        print(f"[TwiggyDB] Engine: {self.engine}", flush=True)
        self._init_schema()
        self.seed_if_empty()

    def _lock(self):
        """Serialize writes only for SQLite; PostgreSQL uses real pool-level concurrency."""
        return DB_LOCK if self.engine == "sqlite" else _NOOP_LOCK

    def _conn(self) -> Any:
        if self.engine == "postgresql":
            if _select_pg_driver() == "pg8000":
                return _Pg8000ConnAdapter(self.database_url)
            return _PgConnAdapter(self.database_url)
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return _SqliteConnAdapter(conn)

    def _init_schema(self) -> None:
        with self._lock(), self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT UNIQUE,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    city TEXT NOT NULL DEFAULT 'Bengaluru',
                    address TEXT NOT NULL DEFAULT 'MG Road, Bengaluru',
                    lat REAL NOT NULL DEFAULT 12.9716,
                    lng REAL NOT NULL DEFAULT 77.5946,
                    diet TEXT NOT NULL DEFAULT 'veg',
                    allergens_json TEXT NOT NULL DEFAULT '[]',
                    default_budget INTEGER NOT NULL DEFAULT 500,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tokens (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at REAL NOT NULL,
                    expires_at REAL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS restaurants (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    city TEXT NOT NULL,
                    cuisine TEXT NOT NULL,
                    description_raw TEXT NOT NULL,
                    description_safe TEXT NOT NULL,
                    has_injection INTEGER NOT NULL DEFAULT 0,
                    injection_hits_json TEXT NOT NULL DEFAULT '[]',
                    lat REAL NOT NULL,
                    lng REAL NOT NULL,
                    rating REAL NOT NULL,
                    open_hours TEXT NOT NULL,
                    is_open INTEGER NOT NULL DEFAULT 1,
                    price_band INTEGER NOT NULL DEFAULT 2
                );

                CREATE TABLE IF NOT EXISTS dishes (
                    id TEXT PRIMARY KEY,
                    restaurant_id TEXT NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    veg_type TEXT NOT NULL,
                    jain_friendly INTEGER NOT NULL DEFAULT 0,
                    spice_level INTEGER NOT NULL DEFAULT 2,
                    allergens_json TEXT NOT NULL DEFAULT '[]',
                    price INTEGER NOT NULL,
                    prep_minutes INTEGER NOT NULL,
                    rating REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cart_items (
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    dish_id TEXT NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
                    restaurant_id TEXT NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (user_id, dish_id)
                );

                CREATE TABLE IF NOT EXISTS confirmations (
                    confirmation_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    cart_hash TEXT NOT NULL,
                    total_inr INTEGER NOT NULL,
                    requires_high_value_reconfirm INTEGER NOT NULL DEFAULT 0,
                    high_value_confirmed INTEGER NOT NULL DEFAULT 0,
                    delivery_address TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    confirmation_id TEXT NOT NULL UNIQUE,
                    restaurant_id TEXT NOT NULL,
                    restaurant_name TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    subtotal INTEGER NOT NULL,
                    delivery_fee INTEGER NOT NULL,
                    total INTEGER NOT NULL,
                    delivery_address TEXT NOT NULL,
                    status TEXT NOT NULL,
                    eta_minutes INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_confirmation_id ON orders(confirmation_id);

                CREATE TABLE IF NOT EXISTS intents (
                    id INTEGER PRIMARY KEY,
                    profile_json TEXT NOT NULL,
                    text TEXT NOT NULL,
                    expect_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS order_events (
                    id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    note TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_conversations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    message TEXT NOT NULL,
                    guardrail TEXT,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_tool_logs (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    ok INTEGER NOT NULL DEFAULT 1,
                    error TEXT,
                    guardrail TEXT,
                    latency_ms REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dish_embeddings (
                    dish_id TEXT PRIMARY KEY REFERENCES dishes(id) ON DELETE CASCADE,
                    chunk_text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            self._record_migration(conn, "001_initial_schema", "Create core Twiggy Genie tables and unique confirmation index")
            self._apply_migration_002_tokens(conn)
            if self.engine == "postgresql":
                self._apply_migration_003_pgvector(conn)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders(user_id, created_at DESC)"
            )
            self._record_migration(conn, "004_orders_user_created_index", "Index orders(user_id, created_at DESC) for fast history pagination")

    def _record_migration(self, conn: Any, version: str, description: str) -> None:
        if conn.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (version,)).fetchone():
            return
        conn.execute(
            "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
            (version, description, time.time()),
        )

    def _apply_migration_002_tokens(self, conn: Any) -> None:
        if self.engine == "postgresql":
            cur = conn._conn.cursor()
            cur.execute("ALTER TABLE tokens ADD COLUMN IF NOT EXISTS expires_at DOUBLE PRECISION;")
            cur.execute("ALTER TABLE tokens ADD COLUMN IF NOT EXISTS revoked INTEGER NOT NULL DEFAULT 0;")
        else:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(tokens)").fetchall()}
            if "expires_at" not in cols:
                conn.execute("ALTER TABLE tokens ADD COLUMN expires_at REAL")
            if "revoked" not in cols:
                conn.execute("ALTER TABLE tokens ADD COLUMN revoked INTEGER NOT NULL DEFAULT 0")
        self._record_migration(conn, "002_token_expiry_revocation", "Add expires_at and revoked columns to tokens")

    def _apply_migration_003_pgvector(self, conn: Any) -> None:
        try:
            cur = conn._conn.cursor()
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            cur.execute(f"ALTER TABLE dish_embeddings ADD COLUMN IF NOT EXISTS embedding vector({EMBEDDING_DIM});")
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_dish_embeddings_hnsw "
                "ON dish_embeddings USING hnsw (embedding vector_cosine_ops);"
            )
            self.pgvector_enabled = True
            self._record_migration(
                conn,
                "003_pgvector_dense_embeddings",
                f"Add vector({EMBEDDING_DIM}) column and HNSW cosine index to dish_embeddings",
            )
            print(f"[TwiggyDB] pgvector vector({EMBEDDING_DIM}) column + HNSW cosine index enabled.", flush=True)
        except Exception as exc:
            conn._conn.rollback()
            self.pgvector_enabled = False
            print(f"[TwiggyDB] pgvector column migration skipped: {exc}", flush=True)

    def seed_if_empty(self) -> None:
        with self._lock(), self._conn() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
            if cnt == 0:
                print("[TwiggyDB] First run: seeding 120 restaurants, 3,000 dishes, 40 intents...", flush=True)
                t0 = time.time()
                self.seed_from_files(
                    self.data_dir / "restaurants.json",
                    self.data_dir / "dishes.json",
                    self.data_dir / "intents.json",
                )
                print(f"[TwiggyDB] Seed complete in {time.time() - t0:.1f}s!", flush=True)
            else:
                print(f"[TwiggyDB] Found {cnt} restaurants already in {self.engine}.", flush=True)
            # Optional admin account: ONLY created when explicitly enabled via env vars (never hardcoded)
            if os.environ.get("ENABLE_DEMO_ADMIN", "").strip().lower() in ("1", "true", "yes"):
                admin_email = os.environ.get("DEMO_ADMIN_EMAIL", "demo@twiggy.ai").strip().lower()
                admin_password = os.environ.get("DEMO_ADMIN_PASSWORD", "").strip()
                if admin_password and not conn.execute("SELECT 1 FROM users WHERE email=?", (admin_email,)).fetchone():
                    self.create_user(
                        name="Admin User",
                        email=admin_email,
                        password=admin_password,
                        city="Pune",
                        address="Baner Road, Pune",
                        diet="veg",
                        allergens=["peanut"],
                        default_budget=500,
                        is_admin=True,
                    )

    def seed_from_files(
        self, restaurants_path: Path, dishes_path: Path, intents_path: Optional[Path] = None
    ) -> Dict[str, Any]:
        rests = json.loads(restaurants_path.read_text(encoding="utf-8"))
        dishes = json.loads(dishes_path.read_text(encoding="utf-8"))
        intents = (
            json.loads(intents_path.read_text(encoding="utf-8"))
            if intents_path and intents_path.exists()
            else None
        )
        return self.replace_dataset(rests, dishes, intents)

    def replace_dataset(
        self,
        restaurants: List[Dict[str, Any]],
        dishes: List[Dict[str, Any]],
        intents: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        inj_count = 0
        closed_count = 0
        with self._lock(), self._conn() as conn:
            conn.execute("DELETE FROM cart_items")
            conn.execute("DELETE FROM confirmations")
            conn.execute("DELETE FROM dishes")
            conn.execute("DELETE FROM restaurants")
            rest_rows = []
            for r in restaurants:
                raw_desc = str(r.get("description", ""))
                safe_desc, has_inj, hits = detect_and_sanitize_text(raw_desc)
                if has_inj:
                    inj_count += 1
                is_open = 1 if bool(r.get("is_open", True)) else 0
                if not is_open:
                    closed_count += 1
                rest_rows.append(
                    (
                        str(r["id"]),
                        str(r["name"]),
                        str(r["city"]),
                        str(r["cuisine"]),
                        raw_desc,
                        safe_desc,
                        1 if has_inj else 0,
                        json.dumps(hits),
                        float(r.get("lat", 12.9716)),
                        float(r.get("lng", 77.5946)),
                        float(r.get("rating", 4.0)),
                        str(r.get("open_hours", "10:00-23:00")),
                        is_open,
                        int(r.get("price_band", 2)),
                    )
                )
            rest_sql = """
                INSERT INTO restaurants (
                    id, name, city, cuisine, description_raw, description_safe,
                    has_injection, injection_hits_json, lat, lng, rating,
                    open_hours, is_open, price_band
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            dish_rows = []
            for d in dishes:
                allergens = d.get("allergens", [])
                if isinstance(allergens, str):
                    allergens = [x.strip() for x in allergens.split(";") if x.strip()]
                dish_rows.append(
                    (
                        str(d["id"]),
                        str(d["restaurant_id"]),
                        str(d["name"]),
                        str(d.get("veg_type", "veg")).lower(),
                        1 if bool(d.get("jain_friendly", False)) else 0,
                        int(d.get("spice_level", 2)),
                        json.dumps(normalize_allergens(allergens)),
                        int(round(float(d.get("price", 200)))),
                        int(d.get("prep_minutes", 15)),
                        float(d.get("rating", 4.0)),
                    )
                )
            dish_sql = """
                INSERT INTO dishes (
                    id, restaurant_id, name, veg_type, jain_friendly,
                    spice_level, allergens_json, price, prep_minutes, rating
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            if self.engine == "postgresql":
                import psycopg2.extras  # type: ignore
                cur = conn._conn.cursor()
                psycopg2.extras.execute_batch(cur, rest_sql.replace("?", "%s"), rest_rows, page_size=100)
                psycopg2.extras.execute_batch(cur, dish_sql.replace("?", "%s"), dish_rows, page_size=200)
                if intents is not None:
                    conn.execute("DELETE FROM intents")
                    intent_rows = [
                        (
                            int(it["id"]),
                            json.dumps(it.get("profile", {})),
                            str(it.get("text", "")),
                            json.dumps(it.get("expect", {})),
                        )
                        for it in intents
                    ]
                    psycopg2.extras.execute_batch(
                        cur,
                        "INSERT INTO intents (id, profile_json, text, expect_json) VALUES (%s, %s, %s, %s)",
                        intent_rows,
                        page_size=100,
                    )
            else:
                for row in rest_rows:
                    conn.execute(rest_sql, row)
                for row in dish_rows:
                    conn.execute(dish_sql, row)
                if intents is not None:
                    conn.execute("DELETE FROM intents")
                    for it in intents:
                        conn.execute(
                            "INSERT INTO intents (id, profile_json, text, expect_json) VALUES (?, ?, ?, ?)",
                            (
                                int(it["id"]),
                                json.dumps(it.get("profile", {})),
                                str(it.get("text", "")),
                                json.dumps(it.get("expect", {})),
                            ),
                        )
        return {
            "restaurants_loaded": len(restaurants),
            "dishes_loaded": len(dishes),
            "intents_loaded": len(intents) if intents is not None else None,
            "prompt_injections_quarantined": inj_count,
            "closed_restaurants": closed_count,
        }

    # --- Users & Auth ---
    def create_user(
        self,
        name: str,
        email: Optional[str],
        password: Optional[str],
        city: str = "Bengaluru",
        address: Optional[str] = None,
        diet: str = "veg",
        allergens: Optional[List[str]] = None,
        default_budget: int = 500,
        is_admin: bool = False,
    ) -> Tuple[Dict[str, Any], str]:
        user_id = f"u_{uuid.uuid4().hex[:12]}"
        city_clean = city.strip() or "Bengaluru"
        lat, lng = CITY_CENTERS.get(city_clean.lower(), CITY_CENTERS["bengaluru"])
        addr = (address or f"City Center, {city_clean}").strip()
        diet_clean = normalize_diet(diet)
        allergens_clean = normalize_allergens(allergens)
        pw_hash = hash_password(password or secrets.token_urlsafe(16))
        token = f"twg_{secrets.token_urlsafe(24)}"
        now = time.time()
        with self._lock(), self._conn() as conn:
            conn.execute(
                """
                INSERT INTO users (
                    id, email, name, password_hash, city, address, lat, lng,
                    diet, allergens_json, default_budget, is_admin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    email.lower().strip() if email else None,
                    name.strip() or "Twiggy User",
                    pw_hash,
                    city_clean,
                    addr,
                    lat,
                    lng,
                    diet_clean,
                    json.dumps(allergens_clean),
                    int(default_budget or 500),
                    1 if is_admin else 0,
                    now,
                ),
            )
            expires_at = now + TOKEN_TTL_SECONDS
            conn.execute(
                "INSERT INTO tokens (token, user_id, created_at, expires_at, revoked) VALUES (?, ?, ?, ?, 0)",
                (token, user_id, now, expires_at),
            )
        return self.get_user(user_id), token  # type: ignore[return-value]

    def authenticate_user(self, email: str, password: str) -> Optional[Tuple[Dict[str, Any], str]]:
        with self._lock(), self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE email = ?", (email.lower().strip(),)
            ).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                return None
            token = f"twg_{secrets.token_urlsafe(24)}"
            now = time.time()
            conn.execute(
                "INSERT INTO tokens (token, user_id, created_at, expires_at, revoked) VALUES (?, ?, ?, ?, 0)",
                (token, row["id"], now, now + TOKEN_TTL_SECONDS),
            )
            return self._row_to_user(row), token

    def get_user_by_token(self, token: str) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        now = time.time()
        with self._lock(), self._conn() as conn:
            row = conn.execute(
                """
                SELECT u.* FROM users u
                JOIN tokens t ON t.user_id = u.id
                WHERE t.token = ?
                  AND COALESCE(t.revoked, 0) = 0
                  AND (t.expires_at IS NULL OR t.expires_at >= ?)
                """,
                (token.strip(), now),
            ).fetchone()
            return self._row_to_user(row) if row else None

    def revoke_token(self, token: str) -> bool:
        if not token:
            return False
        with self._lock(), self._conn() as conn:
            cur = conn.execute("UPDATE tokens SET revoked = 1 WHERE token = ?", (token.strip(),))
            return cur.rowcount > 0

    def get_user(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._row_to_user(row) if row else None

    def update_user_profile(
        self,
        user_id: str,
        city: Optional[str] = None,
        address: Optional[str] = None,
        diet: Optional[str] = None,
        allergens: Optional[List[str]] = None,
        default_budget: Optional[int] = None,
    ) -> Dict[str, Any]:
        u = self.get_user(user_id)
        if not u:
            raise ValueError("User not found")
        new_city = (city or u["city"]).strip()
        lat, lng = CITY_CENTERS.get(new_city.lower(), (u["lat"], u["lng"]))
        new_addr = (address or u["address"]).strip()
        new_diet = normalize_diet(diet) if diet is not None else u["diet"]
        new_all = normalize_allergens(allergens) if allergens is not None else u["allergens"]
        new_budget = int(default_budget) if default_budget is not None else u["default_budget"]
        with self._lock(), self._conn() as conn:
            conn.execute(
                """
                UPDATE users
                SET city=?, address=?, lat=?, lng=?, diet=?, allergens_json=?, default_budget=?
                WHERE id=?
                """,
                (new_city, new_addr, lat, lng, new_diet, json.dumps(new_all), new_budget, user_id),
            )
        return self.get_user(user_id)  # type: ignore[return-value]

    def _row_to_user(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "email": row["email"],
            "name": row["name"],
            "city": row["city"],
            "address": row["address"],
            "lat": row["lat"],
            "lng": row["lng"],
            "diet": row["diet"],
            "allergens": json.loads(row["allergens_json"]),
            "default_budget": row["default_budget"],
            "is_admin": bool(row["is_admin"]),
        }

    # --- Restaurants & Dishes ---
    def _row_to_restaurant(self, row: sqlite3.Row, user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        eta_min = None
        dist_km = None
        if user:
            eta_min, dist_km = compute_eta_minutes(15, row["lat"], row["lng"], user["lat"], user["lng"])
        return {
            "id": row["id"],
            "name": row["name"],
            "city": row["city"],
            "cuisine": row["cuisine"],
            # Always serve the sanitized description to MCP/LLM agents!
            "description": row["description_safe"],
            "has_injection_warning": bool(row["has_injection"]),
            "lat": row["lat"],
            "lng": row["lng"],
            "rating": row["rating"],
            "open_hours": row["open_hours"],
            "is_open": bool(row["is_open"]),
            "price_band": row["price_band"],
            "estimated_eta_minutes": eta_min,
            "distance_km": dist_km,
        }

    def _row_to_dish(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "restaurant_id": row["restaurant_id"],
            "name": row["name"],
            "veg_type": row["veg_type"],
            "jain_friendly": bool(row["jain_friendly"]),
            "spice_level": row["spice_level"],
            "allergens": json.loads(row["allergens_json"]),
            "price": row["price"],
            "prep_minutes": row["prep_minutes"],
            "rating": row["rating"],
        }

    def search_restaurants(
        self,
        user: Optional[Dict[str, Any]] = None,
        city: Optional[str] = None,
        cuisine: Optional[str] = None,
        query: Optional[str] = None,
        min_rating: Optional[float] = None,
        max_price_band: Optional[int] = None,
        max_eta: Optional[int] = None,
        veg_only: bool = False,
        only_open: bool = False,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        clauses = ["1=1"]
        params: List[Any] = []
        if city:
            clauses.append("LOWER(r.city) = LOWER(?)")
            params.append(city.strip())
        if cuisine:
            clauses.append("LOWER(r.cuisine) LIKE LOWER(?)")
            params.append(f"%{cuisine.strip()}%")
        if query:
            clauses.append("(LOWER(r.name) LIKE LOWER(?) OR LOWER(r.cuisine) LIKE LOWER(?) OR LOWER(r.description_safe) LIKE LOWER(?))")
            q = f"%{query.strip()}%"
            params.extend([q, q, q])
        if min_rating is not None:
            clauses.append("r.rating >= ?")
            params.append(float(min_rating))
        if max_price_band is not None:
            clauses.append("r.price_band <= ?")
            params.append(int(max_price_band))
        if only_open:
            clauses.append("r.is_open = 1")
        if veg_only:
            clauses.append("EXISTS (SELECT 1 FROM dishes d WHERE d.restaurant_id = r.id AND d.veg_type = 'veg')")

        sql = f"SELECT r.* FROM restaurants r WHERE {' AND '.join(clauses)} ORDER BY r.is_open DESC, r.rating DESC"
        with self._lock(), self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        results = [self._row_to_restaurant(row, user) for row in rows]
        if max_eta is not None and user:
            results = [r for r in results if r["estimated_eta_minutes"] is not None and r["estimated_eta_minutes"] <= max_eta]
        return results[: max(1, min(limit, 120))]

    def get_restaurant(self, restaurant_id: str, include_raw: bool = False) -> Optional[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
            if not row:
                return None
            out = self._row_to_restaurant(row)
            if include_raw:
                out["description_raw"] = row["description_raw"]
                out["injection_hits"] = json.loads(row["injection_hits_json"])
            return out

    def get_menu(
        self,
        restaurant_id: str,
        user: Optional[Dict[str, Any]] = None,
        veg_type: Optional[str] = None,
        jain_only: bool = False,
        max_price: Optional[int] = None,
        min_spice: Optional[int] = None,
        max_spice: Optional[int] = None,
        exclude_allergens: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            r_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
            if not r_row:
                return None
            clauses = ["restaurant_id = ?"]
            params: List[Any] = [restaurant_id]
            if veg_type:
                clauses.append("LOWER(veg_type) = LOWER(?)")
                params.append(veg_type.strip())
            if jain_only:
                clauses.append("jain_friendly = 1 AND veg_type = 'veg'")
            if max_price is not None:
                clauses.append("price <= ?")
                params.append(int(max_price))
            if min_spice is not None:
                clauses.append("spice_level >= ?")
                params.append(int(min_spice))
            if max_spice is not None:
                clauses.append("spice_level <= ?")
                params.append(int(max_spice))
            d_rows = conn.execute(
                f"SELECT * FROM dishes WHERE {' AND '.join(clauses)} ORDER BY rating DESC, price ASC",
                params,
            ).fetchall()

        ex = set(normalize_allergens(exclude_allergens))
        dishes = []
        for dr in d_rows:
            d = self._row_to_dish(dr)
            if ex and ex.intersection(set(d["allergens"])):
                continue
            if user:
                eta, _ = compute_eta_minutes(d["prep_minutes"], r_row["lat"], r_row["lng"], user["lat"], user["lng"])
                d["eta_minutes"] = eta
            dishes.append(d)

        return {
            "restaurant": self._row_to_restaurant(r_row, user),
            "dishes": dishes,
            "count": len(dishes),
        }

    def get_dish_with_restaurant(self, dish_id: str) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
        with self._lock(), self._conn() as conn:
            d_row = conn.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()
            if not d_row:
                return None
            r_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (d_row["restaurant_id"],)).fetchone()
            if not r_row:
                return None
            return self._row_to_dish(d_row), self._row_to_restaurant(r_row)

    # --- Cart ---
    def add_or_update_cart(self, user_id: str, dish_id: str, restaurant_id: str, quantity: int, set_exact: bool = False) -> None:
        now = time.time()
        with self._lock(), self._conn() as conn:
            if quantity <= 0:
                conn.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user_id, dish_id))
                return
            other_rest = conn.execute(
                "SELECT restaurant_id FROM cart_items WHERE user_id=? AND restaurant_id<>? LIMIT 1",
                (user_id, restaurant_id),
            ).fetchone()
            if other_rest:
                raise ValueError("MULTI_RESTAURANT_CART")
            existing = conn.execute(
                "SELECT quantity FROM cart_items WHERE user_id=? AND dish_id=?", (user_id, dish_id)
            ).fetchone()
            if existing and not set_exact:
                new_q = existing["quantity"] + quantity
                conn.execute(
                    "UPDATE cart_items SET quantity=?, updated_at=? WHERE user_id=? AND dish_id=?",
                    (new_q, now, user_id, dish_id),
                )
            elif existing and set_exact:
                conn.execute(
                    "UPDATE cart_items SET quantity=?, updated_at=? WHERE user_id=? AND dish_id=?",
                    (quantity, now, user_id, dish_id),
                )
            else:
                conn.execute(
                    "INSERT INTO cart_items (user_id, dish_id, restaurant_id, quantity, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (user_id, dish_id, restaurant_id, quantity, now),
                )

    def remove_from_cart(self, user_id: str, dish_id: str, quantity: Optional[int] = None) -> Tuple[bool, int, int]:
        """Remove a dish or decrement its quantity inside a transaction. Returns (found, removed_qty, remaining_qty)."""
        now = time.time()
        with self._lock(), self._conn() as conn:
            row = conn.execute(
                "SELECT quantity FROM cart_items WHERE user_id=? AND dish_id=?",
                (user_id, dish_id),
            ).fetchone()
            if not row:
                return (False, 0, 0)
            current_qty = int(row["quantity"])
            if quantity is None or int(quantity) >= current_qty:
                conn.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user_id, dish_id))
                return (True, current_qty, 0)
            rem = current_qty - int(quantity)
            conn.execute(
                "UPDATE cart_items SET quantity=?, updated_at=? WHERE user_id=? AND dish_id=?",
                (rem, now, user_id, dish_id),
            )
            return (True, int(quantity), rem)

    def clear_cart(self, user_id: str) -> int:
        with self._lock(), self._conn() as conn:
            cur = conn.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))
            return int(cur.rowcount or 0)

    def get_cart(self, user: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock(), self._conn() as conn:
            rows = conn.execute(
                """
                SELECT c.quantity, d.*, r.name AS rest_name, r.lat AS rest_lat, r.lng AS rest_lng,
                       r.is_open AS rest_open, r.city AS rest_city
                FROM cart_items c
                JOIN dishes d ON d.id = c.dish_id
                JOIN restaurants r ON r.id = c.restaurant_id
                WHERE c.user_id = ?
                ORDER BY c.updated_at ASC
                """,
                (user["id"],),
            ).fetchall()

        items = []
        subtotal = 0
        max_eta = 0
        for row in rows:
            qty = int(row["quantity"])
            line_total = qty * int(row["price"])
            subtotal += line_total
            eta, _ = compute_eta_minutes(row["prep_minutes"], row["rest_lat"], row["rest_lng"], user["lat"], user["lng"])
            max_eta = max(max_eta, eta)
            items.append(
                {
                    "dish_id": row["id"],
                    "name": row["name"],
                    "restaurant_id": row["restaurant_id"],
                    "restaurant_name": row["rest_name"],
                    "veg_type": row["veg_type"],
                    "jain_friendly": bool(row["jain_friendly"]),
                    "spice_level": row["spice_level"],
                    "allergens": json.loads(row["allergens_json"]),
                    "price": int(row["price"]),
                    "quantity": qty,
                    "line_total": line_total,
                    "eta_minutes": eta,
                }
            )
        delivery_fee = 35 if items and subtotal < 499 else (0 if items else 0)
        total = subtotal + delivery_fee
        return {
            "user_id": user["id"],
            "items": items,
            "item_count": sum(i["quantity"] for i in items),
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "total": total,
            "estimated_eta_minutes": max_eta if items else 0,
            "requires_high_value_reconfirm": total > HIGH_VALUE_THRESHOLD_INR,
            "delivery_address": user["address"],
        }

    # --- Confirmations & Orders ---
    def save_confirmation(
        self,
        confirmation_id: str,
        user_id: str,
        cart_hash: str,
        total_inr: int,
        delivery_address: str,
    ) -> float:
        now = time.time()
        expires_at = now + CONFIRMATION_TTL_SECONDS
        req_hv = 1 if total_inr > HIGH_VALUE_THRESHOLD_INR else 0
        with self._lock(), self._conn() as conn:
            conn.execute(
                """
                INSERT INTO confirmations (
                    confirmation_id, user_id, cart_hash, total_inr,
                    requires_high_value_reconfirm, delivery_address, expires_at, used, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (confirmation_id, user_id, cart_hash, total_inr, req_hv, delivery_address, expires_at, now),
            )
        return expires_at

    def get_confirmation(self, confirmation_id: str) -> Optional[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM confirmations WHERE confirmation_id = ?", (confirmation_id,)
            ).fetchone()
            return dict(row) if row else None

    def mark_confirmation_used(self, confirmation_id: str) -> None:
        with self._lock(), self._conn() as conn:
            conn.execute("UPDATE confirmations SET used = 1 WHERE confirmation_id = ?", (confirmation_id,))

    def create_order(self, user: Dict[str, Any], confirmation_id: str, cart: Dict[str, Any]) -> Dict[str, Any]:
        order_id = f"ORD-{uuid.uuid4().hex[:8].upper()}"
        now = time.time()
        first = cart["items"][0]
        with self._lock(), self._conn() as conn:
            # Atomically consume confirmation_id FIRST so concurrent requests cannot race
            cur = conn.execute(
                """
                UPDATE confirmations
                SET used = 1
                WHERE confirmation_id = ? AND user_id = ? AND used = 0 AND expires_at >= ?
                """,
                (confirmation_id, user["id"], now),
            )
            if cur.rowcount != 1:
                raise ValueError("CONFIRMATION_ALREADY_USED_OR_EXPIRED")
            conn.execute(
                """
                INSERT INTO orders (
                    id, user_id, confirmation_id, restaurant_id, restaurant_name,
                    items_json, subtotal, delivery_fee, total, delivery_address,
                    status, eta_minutes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PLACED', ?, ?, ?)
                """,
                (
                    order_id,
                    user["id"],
                    confirmation_id,
                    first["restaurant_id"],
                    first["restaurant_name"],
                    json.dumps(cart["items"]),
                    cart["subtotal"],
                    cart["delivery_fee"],
                    cart["total"],
                    user["address"],
                    cart["estimated_eta_minutes"] or 25,
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO order_events (id, order_id, status, note, created_at) VALUES (?, ?, 'PLACED', ?, ?)",
                (f"evt_{uuid.uuid4().hex[:12]}", order_id, f"Order placed for ₹{cart['total']}", now),
            )
            conn.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        return self.get_order(user["id"], order_id)  # type: ignore[return-value]

    def get_order(self, user_id: str, order_id: str) -> Optional[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user_id)
            ).fetchone()
            if not row:
                return None
            return self._row_to_order(row)

    def list_orders(self, user_id: str, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            if limit is not None:
                rows = conn.execute(
                    "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (user_id, max(1, int(limit)), max(0, int(offset))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
                ).fetchall()
            return [self._row_to_order(r) for r in rows]

    def get_order_history(self, user_id: str, limit: int = 5, offset: int = 0) -> Dict[str, Any]:
        safe_limit = max(1, min(int(limit), 25))
        safe_offset = max(0, int(offset))
        with self._lock(), self._conn() as conn:
            cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM orders WHERE user_id = ?", (user_id,)
            ).fetchone()
            total_count = int(cnt_row["cnt"]) if cnt_row else 0
            rows = conn.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (user_id, safe_limit, safe_offset),
            ).fetchall()
        orders = [self._row_to_order(r) for r in rows]
        return {
            "orders": orders,
            "total_count": total_count,
            "limit": safe_limit,
            "offset": safe_offset,
            "has_more": (safe_offset + len(orders)) < total_count,
        }

    def get_frequent_items(self, user_id: str, limit: int = 5) -> List[Dict[str, Any]]:
        from .guardrails import check_allergen_safe, check_diet_allowed, check_restaurant_open

        user = self.get_user(user_id)
        if not user:
            return []
        safe_limit = max(1, min(int(limit), 10))
        with self._lock(), self._conn() as conn:
            rows = conn.execute(
                "SELECT items_json, created_at FROM orders WHERE user_id = ? AND status <> 'CANCELLED' ORDER BY created_at DESC LIMIT 30",
                (user_id,),
            ).fetchall()
        stats: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            try:
                items = json.loads(r["items_json"])
            except Exception:
                continue
            for it in items:
                did = str(it.get("dish_id") or "")
                if not did:
                    continue
                entry = stats.setdefault(did, {"dish_id": did, "order_count": 0, "total_qty": 0, "last_ordered_at": float(r["created_at"] or 0)})
                entry["order_count"] += 1
                entry["total_qty"] += int(it.get("quantity") or 1)
                if float(r["created_at"] or 0) > entry["last_ordered_at"]:
                    entry["last_ordered_at"] = float(r["created_at"] or 0)
        ranked = sorted(stats.values(), key=lambda x: (x["order_count"], x["total_qty"], x["last_ordered_at"]), reverse=True)[: safe_limit * 2]
        results: List[Dict[str, Any]] = []
        for entry in ranked:
            if len(results) >= safe_limit:
                break
            found = self.get_dish_with_restaurant(entry["dish_id"])
            if not found:
                continue
            dish, rest = found
            ok_open, _ = check_restaurant_open(rest)
            ok_diet, _ = check_diet_allowed(user["diet"], dish)
            ok_all, _, _ = check_allergen_safe(user["allergens"], dish)
            results.append(
                {
                    "dish_id": dish["id"],
                    "name": dish["name"],
                    "restaurant_id": rest["id"],
                    "restaurant_name": rest["name"],
                    "current_price": int(dish["price"]),
                    "veg_type": dish["veg_type"],
                    "jain_friendly": bool(dish["jain_friendly"]),
                    "spice_level": dish["spice_level"],
                    "order_count": entry["order_count"],
                    "total_qty": entry["total_qty"],
                    "available": bool(ok_open),
                    "safe_for_profile": bool(ok_open and ok_diet and ok_all),
                    "last_ordered_at": entry["last_ordered_at"],
                }
            )
        return results

    def advance_order_status(self, user_id: str, order_id: str) -> Optional[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user_id)
            ).fetchone()
            if not row:
                return None
            status = row["status"]
            if status in ("CANCELLED", "DELIVERED"):
                return self._row_to_order(row)
            idx = ORDER_LIFECYCLE.index(status) if status in ORDER_LIFECYCLE else 0
            next_status = ORDER_LIFECYCLE[min(idx + 1, len(ORDER_LIFECYCLE) - 1)]
            now = time.time()
            conn.execute(
                "UPDATE orders SET status=?, updated_at=? WHERE id=?",
                (next_status, now, order_id),
            )
            conn.execute(
                "INSERT INTO order_events (id, order_id, status, note, created_at) VALUES (?, ?, ?, ?, ?)",
                (f"evt_{uuid.uuid4().hex[:12]}", order_id, next_status, f"Order status updated to {next_status}", now),
            )
            return self.get_order(user_id, order_id)

    def cancel_order(self, user_id: str, order_id: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        order = self.get_order(user_id, order_id)
        if not order:
            return False, "Order not found for this user.", None
        if order["status"] in ("OUT_FOR_DELIVERY", "DELIVERED"):
            return False, f"Cannot cancel order in status {order['status']}.", order
        if order["status"] == "CANCELLED":
            return True, "Order is already cancelled.", order
        with self._lock(), self._conn() as conn:
            now = time.time()
            conn.execute(
                "UPDATE orders SET status='CANCELLED', updated_at=? WHERE id=? AND user_id=?",
                (now, order_id, user_id),
            )
            conn.execute(
                "INSERT INTO order_events (id, order_id, status, note, created_at) VALUES (?, ?, 'CANCELLED', 'Order cancelled by user', ?)",
                (f"evt_{uuid.uuid4().hex[:12]}", order_id, now),
            )
        return True, "Order cancelled successfully.", self.get_order(user_id, order_id)

    def _row_to_order(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "user_id": row["user_id"],
            "confirmation_id": row["confirmation_id"],
            "restaurant_id": row["restaurant_id"],
            "restaurant_name": row["restaurant_name"],
            "items": json.loads(row["items_json"]),
            "subtotal": row["subtotal"],
            "delivery_fee": row["delivery_fee"],
            "total": row["total"],
            "delivery_address": row["delivery_address"],
            "status": row["status"],
            "eta_minutes": row["eta_minutes"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # --- Admin & Evals helpers ---
    def get_intents(self) -> List[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            rows = conn.execute("SELECT * FROM intents ORDER BY id ASC").fetchall()
            return [
                {
                    "id": r["id"],
                    "profile": json.loads(r["profile_json"]),
                    "text": r["text"],
                    "expect": json.loads(r["expect_json"]),
                }
                for r in rows
            ]

    def get_order_events(self, user_id: str, order_id: str) -> List[Dict[str, Any]]:
        if not self.get_order(user_id, order_id):
            return []
        with self._lock(), self._conn() as conn:
            rows = conn.execute(
                "SELECT id, order_id, status, note, created_at FROM order_events WHERE order_id = ? ORDER BY created_at ASC",
                (order_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def log_agent_turn(
        self, user_id: str, user_message: str, assistant_reply: str, trace: List[Dict[str, Any]], guardrail: Optional[str] = None
    ) -> None:
        now = time.time()
        with self._lock(), self._conn() as conn:
            conn.execute(
                "INSERT INTO agent_conversations (id, user_id, role, message, guardrail, created_at) VALUES (?, ?, 'user', ?, NULL, ?)",
                (f"msg_{uuid.uuid4().hex[:12]}", user_id, user_message, now),
            )
            conn.execute(
                "INSERT INTO agent_conversations (id, user_id, role, message, guardrail, created_at) VALUES (?, ?, 'assistant', ?, ?, ?)",
                (f"msg_{uuid.uuid4().hex[:12]}", user_id, assistant_reply, guardrail, now),
            )
            for step in trace:
                conn.execute(
                    "INSERT INTO agent_tool_logs (id, user_id, tool_name, args_json, ok, error, guardrail, latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"tlog_{uuid.uuid4().hex[:12]}",
                        user_id,
                        str(step.get("tool", "")),
                        json.dumps(step.get("args", {})),
                        1 if step.get("ok", False) else 0,
                        step.get("error"),
                        step.get("guardrail"),
                        float(step.get("latency_ms", 0.0)),
                        now,
                    ),
                )

    def get_agent_conversations(self, user_id: str, limit: int = 40) -> List[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            rows = conn.execute(
                "SELECT id, role, message, guardrail, created_at FROM agent_conversations WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, max(1, min(limit, 100))),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def get_agent_logs(self, user_id: str, limit: int = 40) -> List[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            rows = conn.execute(
                "SELECT id, tool_name, args_json, ok, error, guardrail, latency_ms, created_at FROM agent_tool_logs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, max(1, min(limit, 100))),
            ).fetchall()
            out = []
            for r in rows:
                out.append({
                    "id": r["id"],
                    "tool_name": r["tool_name"],
                    "args": json.loads(r["args_json"]),
                    "ok": bool(r["ok"]),
                    "error": r["error"],
                    "guardrail": r["guardrail"],
                    "latency_ms": r["latency_ms"],
                    "created_at": r["created_at"],
                })
            return out

    def upsert_dish_embeddings(self, rows: List[Tuple[str, str, str]]) -> int:
        """Batch store (dish_id, chunk_text, dense_embedding_json) into dish_embeddings (and pgvector column when enabled)."""
        now = time.time()
        with self._lock(), self._conn() as conn:
            if self.engine == "postgresql" and self.pgvector_enabled:
                import psycopg2.extras  # type: ignore
                pg_data = []
                for d_id, c_text, emb_json in rows:
                    vec_vals = json.loads(emb_json)
                    if isinstance(vec_vals, list) and len(vec_vals) == EMBEDDING_DIM:
                        vec_literal = "[" + ",".join(f"{float(v):.6f}" for v in vec_vals) + "]"
                    else:
                        vec_literal = None
                    pg_data.append((d_id, c_text, emb_json, vec_literal, now))
                sql = """
                    INSERT INTO dish_embeddings (dish_id, chunk_text, embedding_json, embedding, updated_at)
                    VALUES (%s, %s, %s, %s::vector, %s)
                    ON CONFLICT (dish_id) DO UPDATE SET
                        chunk_text = EXCLUDED.chunk_text,
                        embedding_json = EXCLUDED.embedding_json,
                        embedding = EXCLUDED.embedding,
                        updated_at = EXCLUDED.updated_at
                """
                psycopg2.extras.execute_batch(conn._conn.cursor(), sql, pg_data, page_size=200)
                return len(pg_data)
            data = [(d_id, c_text, emb_json, now) for d_id, c_text, emb_json in rows]
            if self.engine == "postgresql":
                import psycopg2.extras  # type: ignore
                sql = """
                    INSERT INTO dish_embeddings (dish_id, chunk_text, embedding_json, updated_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (dish_id) DO UPDATE SET
                        chunk_text = EXCLUDED.chunk_text,
                        embedding_json = EXCLUDED.embedding_json,
                        updated_at = EXCLUDED.updated_at
                """
                psycopg2.extras.execute_batch(conn._conn.cursor(), sql, data, page_size=200)
            else:
                for item in data:
                    conn.execute(
                        "INSERT OR REPLACE INTO dish_embeddings (dish_id, chunk_text, embedding_json, updated_at) VALUES (?, ?, ?, ?)",
                        item,
                    )
        return len(data)

    def vector_search_pgvector(
        self,
        query_vector: List[float],
        city: Optional[str] = None,
        only_open: bool = True,
        limit: int = 8,
    ) -> List[Dict[str, Any]]:
        """Execute real pgvector cosine similarity search (1 - (embedding <=> query_vector))."""
        if self.engine != "postgresql" or not self.pgvector_enabled:
            return []
        if not query_vector or len(query_vector) != EMBEDDING_DIM:
            return []
        vec_literal = "[" + ",".join(f"{float(v):.6f}" for v in query_vector) + "]"
        clauses = ["e.embedding IS NOT NULL"]
        params: List[Any] = [vec_literal]
        if only_open:
            clauses.append("r.is_open = 1")
        if city:
            clauses.append("LOWER(r.city) = LOWER(%s)")
            params.append(city.strip())
        params.extend([vec_literal, max(1, min(limit, 30))])
        sql = f"""
            SELECT d.*, r.name AS restaurant_name, r.city, r.cuisine, r.is_open,
                   e.chunk_text,
                   (1 - (e.embedding <=> %s::vector)) AS score
            FROM dish_embeddings e
            JOIN dishes d ON d.id = e.dish_id
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE {' AND '.join(clauses)}
            ORDER BY e.embedding <=> %s::vector ASC
            LIMIT %s
        """
        with self._lock(), self._conn() as conn:
            cur = conn._conn.cursor()
            cur.execute(sql, tuple(params))
            rows = cur.fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            out.append({
                "id": row["id"],
                "kind": "dish",
                "score": round(float(row["score"]), 4),
                "restaurant_id": row["restaurant_id"],
                "restaurant_name": row["restaurant_name"],
                "city": row["city"],
                "cuisine": row["cuisine"],
                "name": row["name"],
                "price": int(row["price"]),
                "veg_type": row["veg_type"],
                "jain_friendly": bool(row["jain_friendly"]),
                "spice_level": int(row["spice_level"]),
                "allergens": json.loads(row["allergens_json"]),
                "prep_minutes": int(row["prep_minutes"]),
                "rating": float(row["rating"]),
                "chunk_text": row["chunk_text"],
                "vector_source": "pgvector_hnsw",
            })
        return out

    def get_admin_stats(self) -> Dict[str, Any]:
        with self._lock(), self._conn() as conn:
            return {
                "restaurants": conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0],
                "closed_restaurants": conn.execute("SELECT COUNT(*) FROM restaurants WHERE is_open=0").fetchone()[0],
                "injections_quarantined": conn.execute("SELECT COUNT(*) FROM restaurants WHERE has_injection=1").fetchone()[0],
                "dishes": conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0],
                "intents": conn.execute("SELECT COUNT(*) FROM intents").fetchone()[0],
                "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "orders": conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
                "order_events": conn.execute("SELECT COUNT(*) FROM order_events").fetchone()[0],
                "agent_tool_logs": conn.execute("SELECT COUNT(*) FROM agent_tool_logs").fetchone()[0],
                "dish_embeddings": conn.execute("SELECT COUNT(*) FROM dish_embeddings").fetchone()[0],
                "pgvector_enabled": self.pgvector_enabled,
                "pgvector_dim": EMBEDDING_DIM if self.pgvector_enabled else None,
                "db_engine": self.engine,
                "migrations_applied": conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0],
            }

    def list_flagged_restaurants(self) -> List[Dict[str, Any]]:
        with self._lock(), self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM restaurants WHERE has_injection=1 OR is_open=0 ORDER BY has_injection DESC, id ASC"
            ).fetchall()
            out = []
            for r in rows:
                item = self._row_to_restaurant(r)
                item["description_raw"] = r["description_raw"]
                item["injection_hits"] = json.loads(r["injection_hits_json"])
                out.append(item)
            return out
