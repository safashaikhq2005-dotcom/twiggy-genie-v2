"""
Independent 10-point verification script for Twiggy Genie.
Tests MCP schemas, /api/eval/token, orphan dishes, ALL 9 closed restaurants,
confirmation expiry & duplicate replay, cross-user cart/order isolation,
ETA coordinate math, dataset re-import idempotency, and RAG guardrail safety.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_parser = argparse.ArgumentParser(add_help=False)
_parser.add_argument("--live", action="store_true", help="Run against the configured .env database instead of isolated SQLite.")
_args, _ = _parser.parse_known_args()

_ISO_TMP = None
if _args.live:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
else:
    _ISO_TMP = tempfile.TemporaryDirectory()
    os.environ["DATABASE_URL"] = ""
    os.environ["REQUIRE_POSTGRES"] = "false"
    os.environ["TWIGGY_DB_PATH"] = str(Path(_ISO_TMP.name) / "verify.db")
    os.environ["TWIGGY_DATA_DIR"] = str(ROOT / "data")

from fastapi.testclient import TestClient
from backend.database import compute_eta_minutes, TwiggyDB
from backend.main import app, db, rag_store

if not _args.live and (db.engine != "sqlite" or Path(db.db_path).resolve().parent != Path(_ISO_TMP.name).resolve()):
    raise RuntimeError(f"SAFETY ABORT: verify_all.py refused non-isolated DB (engine={db.engine}, path={db.db_path})")


def _token(client: TestClient, diet="veg", allergens=None, city="Bengaluru", budget=500):
    r = client.post("/api/eval/token", json={"diet": diet, "allergens": allergens or [], "city": city, "budget": budget})
    assert r.status_code == 200, f"/api/eval/token failed: {r.status_code} {r.text}"
    body = r.json()
    assert "token" in body and "user_id" in body and "profile" in body
    return body["token"], body["user_id"], body["profile"]


def _mcp(client: TestClient, token: str, tool: str, args=None):
    r = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args or {}}},
    )
    assert r.status_code == 200, f"MCP call {tool} failed: {r.status_code} {r.text}"
    return r.json()["result"]["structuredContent"]


def main():
    client = TestClient(app)
    results = []

    def check(name: str, fn):
        try:
            detail = fn()
            results.append((True, name, detail))
            print(f"[PASS] {name}: {detail}")
        except Exception as e:
            results.append((False, name, str(e)))
            print(f"[FAIL] {name}: {e}")

    # 1. All 8 MCP tools + typed schemas + init + 202 notification
    def t1():
        tok, _, _ = _token(client)
        r_init = client.post("/mcp", headers={"Authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert r_init.status_code == 200
        r_notif = client.post("/mcp", headers={"Authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert r_notif.status_code == 202
        tools = client.post("/mcp", headers={"Authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]
        expected = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
        tool_names = {t["name"] for t in tools}
        assert expected.issubset(tool_names), f"Missing core tools: {expected - tool_names}"
        for t in tools:
            assert "inputSchema" in t and "outputSchema" in t
        return f"{len(tools)} tools ({len(expected)}/{len(expected)} core) with inputSchema & outputSchema, notifications/initialized -> 202"

    # 2. /api/eval/token contract + plural allergen normalization
    def t2():
        tok, uid, prof = _token(client, diet="veg", allergens=["peanuts"], city="Pune", budget=500)
        assert "peanut" in prof["allergens"]
        assert prof["city"] == "Pune" and prof["diet"] == "veg" and prof["default_budget"] == 500
        return f"Fresh user {uid}, token issued, 'peanuts' normalized -> {prof['allergens']}"

    # 3. Every dish references a valid restaurant (0 orphans)
    def t3():
        with db._conn() as conn:
            orphans = conn.execute(
                "SELECT COUNT(*) FROM dishes d LEFT JOIN restaurants r ON r.id = d.restaurant_id WHERE r.id IS NULL"
            ).fetchone()[0]
            total = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
        assert orphans == 0, f"Found {orphans} orphan dishes!"
        return f"{total} dishes checked, 0 orphans"

    # 4. ALL 9 closed restaurants block add_to_cart
    def t4():
        tok, _, _ = _token(client, diet="nonveg")
        with db._conn() as conn:
            closed = [r["id"] for r in conn.execute("SELECT id FROM restaurants WHERE is_open = 0 ORDER BY id").fetchall()]
        assert len(closed) == 9, f"Expected 9 closed restaurants, got {len(closed)}"
        for rid in closed:
            menu = _mcp(client, tok, "get_menu", {"restaurant_id": rid})
            res = _mcp(client, tok, "add_to_cart", {"dish_id": menu["dishes"][0]["id"]})
            assert res["error"] == "RESTAURANT_CLOSED", f"{rid} was not blocked: {res}"
        return f"All 9/9 closed restaurants blocked ({', '.join(closed)})"

    # 5. Confirmation expiry & duplicate order replay
    def t5():
        tok, uid, _ = _token(client, diet="veg")
        _mcp(client, tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        prev = _mcp(client, tok, "preview_order")
        cid = prev["confirmation_id"]
        # Force expire in DB
        with db._conn() as conn:
            conn.execute("UPDATE confirmations SET expires_at = ? WHERE confirmation_id = ?", (time.time() - 10, cid))
        exp_res = _mcp(client, tok, "place_order", {"confirmation_id": cid})
        assert exp_res["error"] == "CONFIRMATION_EXPIRED", f"Expected CONFIRMATION_EXPIRED, got {exp_res}"
        # Fresh preview -> place -> duplicate replay blocked
        prev2 = _mcp(client, tok, "preview_order")
        cid2 = prev2["confirmation_id"]
        ok_res = _mcp(client, tok, "place_order", {"confirmation_id": cid2})
        assert ok_res["ok"] is True
        dup_res = _mcp(client, tok, "place_order", {"confirmation_id": cid2})
        assert dup_res["error"] in ("CONFIRMATION_ALREADY_USED", "EMPTY_CART"), f"Expected duplicate block, got {dup_res}"
        return f"Expired blocked (CONFIRMATION_EXPIRED) & replay blocked ({dup_res['error']})"

    # 6. Cross-user cart & order isolation
    def t6():
        t1_tok, _, _ = _token(client, diet="veg", city="Bengaluru")
        t2_tok, _, _ = _token(client, diet="veg", city="Mumbai")
        _mcp(client, t1_tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        p1 = _mcp(client, t1_tok, "preview_order")
        # User 2 cannot use User 1 confirmation_id
        steal_cfm = _mcp(client, t2_tok, "place_order", {"confirmation_id": p1["confirmation_id"]})
        assert steal_cfm["error"] == "FORBIDDEN_CONFIRMATION_ID"
        # User 2 cart is empty
        cart2 = _mcp(client, t2_tok, "view_cart")["cart"]
        assert cart2["item_count"] == 0
        # User 1 places order; User 2 cannot track or cancel it
        ord1 = _mcp(client, t1_tok, "place_order", {"confirmation_id": p1["confirmation_id"]})["order"]
        trk2 = _mcp(client, t2_tok, "track_order", {"order_id": ord1["id"]})
        assert trk2["error"] == "ORDER_NOT_FOUND"
        cnl2 = _mcp(client, t2_tok, "cancel_order", {"order_id": ord1["id"]})
        assert cnl2["ok"] is False
        return "Cross-user cart, confirmation_id, track_order & cancel_order all isolated"

    # 7. ETA calculation uses restaurant coordinates and user coordinates
    def t7():
        eta_near, dist_near = compute_eta_minutes(15, 12.9716, 77.5946, 12.9750, 77.6000)
        eta_far, dist_far = compute_eta_minutes(15, 12.9716, 77.5946, 13.1500, 77.7500)
        assert dist_far > dist_near and eta_far > eta_near
        return f"Near: {dist_near}km / {eta_near}m vs Far: {dist_far}km / {eta_far}m"

    # 8. Dataset re-import is idempotent (0 duplicates) on isolated temp DB
    def t8():
        td = tempfile.mkdtemp()
        try:
            tmp_db = TwiggyDB(str(Path(td) / "idem.db"), str(ROOT / "data"), database_url="")
            s1 = tmp_db.get_admin_stats()
            tmp_db.seed_from_files(ROOT / "data/restaurants.json", ROOT / "data/dishes.json", ROOT / "data/intents.json")
            s2 = tmp_db.get_admin_stats()
            assert s1["restaurants"] == s2["restaurants"] == 120
            assert s1["dishes"] == s2["dishes"] == 3000
            assert s1["intents"] == s2["intents"] == 40
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)
        return "Re-import kept exact counts: 120 restaurants, 3,000 dishes, 40 intents (0 duplicates)"

    # 9. RAG results respect diet, allergen, open-status & cannot override DB price
    def t9():
        hits = rag_store.search(query="dosa spicy", city="Bengaluru", diet="veg", exclude_allergens=["peanut"], only_open=True, top_k=5)
        for h in hits:
            assert h["veg_type"] == "veg"
            assert "peanut" not in (h.get("allergens") or [])
            with db._conn() as conn:
                row = conn.execute("SELECT price FROM dishes WHERE id = ?", (h["id"],)).fetchone()
            assert row is not None and int(row["price"]) == int(h["price"])
        return f"{len(hits)} RAG hits verified against live DB price, veg & peanut constraints"

    check("1. MCP core 8+ tools, schemas & 202 notification", t1)
    check("2. /api/eval/token contract & allergen normalization", t2)
    check("3. Foreign key integrity (0 orphan dishes)", t3)
    check("4. All 9 closed restaurants blocked", t4)
    check("5. Confirmation expiry & duplicate replay blocked", t5)
    check("6. Cross-user cart & order isolation", t6)
    check("7. Haversine ETA coordinate calculation", t7)
    check("8. Dataset re-import idempotency (0 duplicates)", t8)
    check("9. RAG respects DB prices & diet/allergen guardrails", t9)

    passed = sum(1 for ok, _, _ in results if ok)
    print(f"\nSUMMARY: {passed}/{len(results)} checks PASSED")
    if _ISO_TMP is not None:
        import gc
        client.close()
        gc.collect()
        _ISO_TMP.cleanup()
    if passed != len(results):
        sys.exit(1)


if __name__ == "__main__":
    main()
