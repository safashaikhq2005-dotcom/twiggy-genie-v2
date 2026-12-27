"""
Unified Cache & Session Store (`backend/cache.py`) for Twiggy Genie.

Supports:
- **Redis** automatically when `REDIS_URL` is set and the `redis` package is reachable
  (persists `/api/group` sessions across server restarts and shares cache across workers).
- **Thread-safe in-memory TTL cache fallback** when `REDIS_URL` is unset or unreachable
  (so local development and isolated SQLite tests work with zero extra setup).
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, Optional, Tuple


class TwiggyCache:
    def __init__(self, redis_url: Optional[str] = None) -> None:
        self._lock = threading.Lock()
        self._mem: Dict[str, Tuple[float, str]] = {}
        self._redis = None
        self.backend = "memory_ttl"

        url = (redis_url if redis_url is not None else os.environ.get("REDIS_URL", "")).strip()
        if url:
            try:
                import redis  # type: ignore

                client = redis.Redis.from_url(
                    url,
                    decode_responses=True,
                    socket_connect_timeout=3,
                    socket_timeout=3,
                )
                client.ping()
                self._redis = client
                self.backend = "redis"
            except Exception as exc:
                print(f"[TwiggyCache] Redis unavailable ({type(exc).__name__}); using memory TTL cache.")
                self._redis = None
                self.backend = "memory_ttl"

    def get_json(self, key: str) -> Optional[Any]:
        if self._redis is not None:
            try:
                raw = self._redis.get(key)
                return json.loads(raw) if raw is not None else None
            except Exception:
                pass
        now = time.time()
        with self._lock:
            entry = self._mem.get(key)
            if not entry:
                return None
            exp, raw = entry
            if exp and exp < now:
                self._mem.pop(key, None)
                return None
            return json.loads(raw)

    def set_json(self, key: str, value: Any, ttl_seconds: int = 120) -> bool:
        raw = json.dumps(value, ensure_ascii=False, default=str)
        if self._redis is not None:
            try:
                self._redis.setex(key, int(ttl_seconds), raw)
                return True
            except Exception:
                pass
        exp = time.time() + int(ttl_seconds) if ttl_seconds > 0 else 0.0
        with self._lock:
            self._mem[key] = (exp, raw)
        return True

    def delete(self, key: str) -> None:
        if self._redis is not None:
            try:
                self._redis.delete(key)
            except Exception:
                pass
        with self._lock:
            self._mem.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        removed = 0
        if self._redis is not None:
            try:
                cursor = 0
                while True:
                    cursor, keys = self._redis.scan(cursor=cursor, match=f"{prefix}*", count=200)
                    if keys:
                        removed += int(self._redis.delete(*keys))
                    if cursor == 0:
                        break
            except Exception:
                pass
        with self._lock:
            drop = [k for k in self._mem if k.startswith(prefix)]
            for k in drop:
                self._mem.pop(k, None)
                removed += 1
        return removed

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            mem_keys = len(self._mem)
        return {"backend": self.backend, "memory_keys": mem_keys, "redis_connected": self._redis is not None}
