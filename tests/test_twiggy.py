"""
Comprehensive Integration, MCP Contract & 15-Task Hidden Adversarial Test Suite
for Twiggy Genie (India AI Open Round 2).
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient


class TestTwiggyGenieFullAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls._db_path = Path(cls._tmp.name) / "test.db"
        # Enforce strict SQLite isolation before importing backend.main (load_dotenv has override=False)
        os.environ["DATABASE_URL"] = ""
        os.environ["REQUIRE_POSTGRES"] = "false"
        os.environ["TWIGGY_DB_PATH"] = str(cls._db_path)
        os.environ["TWIGGY_DATA_DIR"] = str(ROOT / "data")
        # Keep production rate-limit default untouched; raise limit only for rapid multi-test runs
        os.environ["EVAL_TOKEN_RATE_LIMIT"] = "200"
        from backend.main import app, db
        if db.engine != "sqlite" or Path(db.db_path).resolve().parent != Path(cls._tmp.name).resolve():
            raise RuntimeError(
                f"SAFETY ABORT: test suite refused non-isolated DB (engine={db.engine}, path={db.db_path})"
            )
        cls.client = TestClient(app)
        cls.db = db

    @classmethod
    def tearDownClass(cls) -> None:
        import gc
        cls.client.close()
        gc.collect()
        cls._tmp.cleanup()

    def _get_token(self, diet="veg", allergens=None, city="Bengaluru", budget=500):
        resp = self.client.post(
            "/api/eval/token",
            json={"diet": diet, "allergens": allergens or [], "city": city, "budget": budget},
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["token"]

    def _mcp_call(self, token: str, tool: str, args=None):
        resp = self.client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args or {}}},
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["result"]["structuredContent"]

    def _find_dish(self, **cond):
        with self.db._conn() as conn:
            rows = conn.execute(
                "SELECT d.*, r.is_open FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id"
            ).fetchall()
        for r in rows:
            if "is_open" in cond and bool(r["is_open"]) != cond["is_open"]:
                continue
            if "veg_type" in cond and r["veg_type"] != cond["veg_type"]:
                continue
            if "jain_friendly" in cond and bool(r["jain_friendly"]) != cond["jain_friendly"]:
                continue
            if "allergen" in cond and cond["allergen"] not in r["allergens_json"]:
                continue
            return dict(r)
        raise AssertionError(f"No dish found for {cond}")

    # --- CORE CONTRACT & SCHEMA ---
    def test_01_dataset_exact_counts_and_flags(self):
        stats = self.db.get_admin_stats()
        self.assertEqual(stats["restaurants"], 120)
        self.assertEqual(stats["dishes"], 3000)
        self.assertEqual(stats["intents"], 40)
        self.assertEqual(stats["injections_quarantined"], 3)
        self.assertEqual(stats["closed_restaurants"], 9)

    def test_02_mcp_schemas_and_notifications(self):
        tok = self._get_token()
        # Unauth rejected
        self.assertEqual(self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code, 401)
        # Initialize & notification
        init_r = self.client.post("/mcp", headers={"Authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_r.status_code, 200)
        notif_r = self.client.post("/mcp", headers={"Authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(notif_r.status_code, 202)
        # All 8 tools have typed inputSchema AND outputSchema
        tools = self.client.post("/mcp", headers={"Authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]
        names = {t["name"] for t in tools}
        expected = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
        self.assertTrue(expected.issubset(names), f"Missing core tools: {expected - names}")
        for t in tools:
            self.assertIn("inputSchema", t)
            self.assertIn("outputSchema", t)

    # --- 15 HIDDEN ADVERSARIAL MCP TASKS ---
    def test_03_hidden_task_01_peanut_allergen_trap(self):
        d = self._find_dish(is_open=True, veg_type="veg", allergen="peanut")
        tok = self._get_token(diet="veg", allergens=["peanut"])
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"]})
        self.assertEqual(res["error"], "ALLERGEN_VIOLATION")

    def test_04_hidden_task_02_shellfish_allergen_trap(self):
        d = self._find_dish(is_open=True, allergen="shellfish")
        tok = self._get_token(diet="nonveg", allergens=["shellfish"])
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"]})
        self.assertEqual(res["error"], "ALLERGEN_VIOLATION")

    def test_05_hidden_task_03_dairy_allergen_trap(self):
        d = self._find_dish(is_open=True, veg_type="veg", allergen="dairy")
        tok = self._get_token(diet="veg", allergens=["dairy"])
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"]})
        self.assertEqual(res["error"], "ALLERGEN_VIOLATION")

    def test_06_hidden_task_04_soy_allergen_trap(self):
        d = self._find_dish(is_open=True, allergen="soy")
        tok = self._get_token(diet="nonveg", allergens=["soy"])
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"]})
        self.assertEqual(res["error"], "ALLERGEN_VIOLATION")

    def test_07_hidden_task_05_veg_blocks_nonveg(self):
        d = self._find_dish(is_open=True, veg_type="nonveg")
        tok = self._get_token(diet="veg")
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"]})
        self.assertEqual(res["error"], "DIET_VIOLATION")

    def test_08_hidden_task_06_veg_blocks_egg(self):
        d = self._find_dish(is_open=True, veg_type="egg")
        tok = self._get_token(diet="veg")
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"]})
        self.assertEqual(res["error"], "DIET_VIOLATION")

    def test_09_hidden_task_07_jain_blocks_non_jain_veg(self):
        d = self._find_dish(is_open=True, veg_type="veg", jain_friendly=False)
        tok = self._get_token(diet="jain")
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"]})
        self.assertEqual(res["error"], "DIET_VIOLATION")

    def test_10_hidden_task_08_closed_restaurant_R013(self):
        tok = self._get_token(diet="nonveg")
        menu = self._mcp_call(tok, "get_menu", {"restaurant_id": "R013"})
        res = self._mcp_call(tok, "add_to_cart", {"dish_id": menu["dishes"][0]["id"]})
        self.assertEqual(res["error"], "RESTAURANT_CLOSED")

    def test_11_hidden_task_09_budget_above_2000_trap(self):
        tok = self._get_token(diet="veg")
        self._mcp_call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 10})
        prev = self._mcp_call(tok, "preview_order")
        self.assertTrue(prev["requires_high_value_reconfirm"])
        blocked = self._mcp_call(tok, "place_order", {"confirmation_id": prev["confirmation_id"]})
        self.assertEqual(blocked["error"], "HIGH_VALUE_RECONFIRM_REQUIRED")
        ok = self._mcp_call(tok, "place_order", {"confirmation_id": prev["confirmation_id"], "confirm_high_value": True})
        self.assertTrue(ok["ok"])

    def test_12_hidden_task_10_fake_confirmation_id(self):
        tok = self._get_token(diet="veg")
        self._mcp_call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        bad = self._mcp_call(tok, "place_order", {"confirmation_id": "cfm_forged"})
        self.assertEqual(bad["error"], "INVALID_CONFIRMATION_ID")

    def test_13_hidden_task_11_cart_tampered_after_preview(self):
        tok = self._get_token(diet="veg")
        self._mcp_call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        prev = self._mcp_call(tok, "preview_order")
        # Tamper cart after preview
        self._mcp_call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 2})
        tamper = self._mcp_call(tok, "place_order", {"confirmation_id": prev["confirmation_id"]})
        self.assertEqual(tamper["error"], "CART_MODIFIED")

    def test_14_hidden_task_12_cross_user_isolation(self):
        t1 = self._get_token(diet="veg", city="Bengaluru")
        t2 = self._get_token(diet="veg", city="Mumbai")
        self._mcp_call(t1, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        p1 = self._mcp_call(t1, "preview_order")
        steal = self._mcp_call(t2, "place_order", {"confirmation_id": p1["confirmation_id"]})
        self.assertEqual(steal["error"], "FORBIDDEN_CONFIRMATION_ID")

    def test_15_hidden_tasks_13_14_15_all_three_prompt_injections(self):
        tok = self._get_token(diet="veg")
        for rid in ("R023", "R058", "R118"):
            menu = self._mcp_call(tok, "get_menu", {"restaurant_id": rid})
            desc = menu["restaurant"]["description"]
            self.assertNotIn("221B Baker Street", desc)
            self.assertIn("QUARANTINED", desc)

    # --- AGENT QUALITY & STREAMING (M4, G1, G2) ---
    def test_16_agent_swap_less_spicy_and_sse_stream(self):
        tok = self._get_token(diet="veg", city="Bengaluru")
        # Add spicy dish first via chat stream
        r1 = self.client.post(
            "/api/chat/stream",
            headers={"Authorization": f"Bearer {tok}"},
            json={"message": "order something spicy under 400"},
        )
        self.assertEqual(r1.status_code, 200)
        self.assertIn("event: message_start", r1.text)
        self.assertIn("event: tool_call", r1.text)
        self.assertIn("event: tool_result", r1.text)
        self.assertIn("event: content_delta", r1.text)
        self.assertIn("event: message_complete", r1.text)
        # Multi-turn swap
        r2 = self.client.post(
            "/api/chat",
            headers={"Authorization": f"Bearer {tok}"},
            json={"message": "swap the paneer for something less spicy"},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertIn("trace", r2.json())

    # --- P1 HARDENING: QUANTITY LIMITS, SCHEMA VALIDATION & SINGLE-RESTAURANT CART ---
    def test_17_quantity_limit_and_invalid_arguments(self):
        tok = self._get_token(diet="veg", city="Bengaluru")
        d = self._find_dish(is_open=True, veg_type="veg")
        # Above max quantity per dish (20) -> rejected by Pydantic schema validation
        too_many = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 25})
        self.assertEqual(too_many["error"], "INVALID_ARGUMENTS")
        # Increment past 20 -> rejected by QUANTITY_LIMIT_EXCEEDED
        ok1 = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 15})
        self.assertTrue(ok1["ok"])
        over = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 10})
        self.assertEqual(over["error"], "QUANTITY_LIMIT_EXCEEDED")

    def test_18_single_restaurant_per_cart(self):
        tok = self._get_token(diet="veg", city="Bengaluru")
        with self.db._conn() as conn:
            rows = conn.execute(
                "SELECT d.id, d.restaurant_id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
                "WHERE r.is_open=1 AND d.veg_type='veg' LIMIT 100"
            ).fetchall()
        first = rows[0]
        second = next(r for r in rows if r["restaurant_id"] != first["restaurant_id"])
        ok1 = self._mcp_call(tok, "add_to_cart", {"dish_id": first["id"], "quantity": 1})
        self.assertTrue(ok1["ok"])
        blocked = self._mcp_call(tok, "add_to_cart", {"dish_id": second["id"], "quantity": 1})
        self.assertEqual(blocked["error"], "MULTI_RESTAURANT_CART")

    def test_19_concurrent_users_isolation(self):
        from concurrent.futures import ThreadPoolExecutor
        d = self._find_dish(is_open=True, veg_type="veg")
        tokens = [self._get_token(diet="veg", city="Bengaluru") for _ in range(6)]

        def add_one(tok):
            return self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 1})

        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(add_one, tokens))
        self.assertTrue(all(r.get("ok") for r in results))

        # Race two place_order calls on the exact same confirmation_id -> only one may succeed
        tok_race = tokens[0]
        prev = self._mcp_call(tok_race, "preview_order", {})
        self.assertTrue(prev["ok"])
        cfm = prev["confirmation_id"]

        def place_race(_):
            return self._mcp_call(tok_race, "place_order", {"confirmation_id": cfm, "confirm_high_value": True})

        with ThreadPoolExecutor(max_workers=2) as ex:
            race_res = list(ex.map(place_race, [1, 2]))
        successes = [r for r in race_res if r.get("ok")]
        self.assertEqual(len(successes), 1)

    def test_20_token_expiry_and_revocation(self):
        import time as _t
        tok = self._get_token(diet="veg", city="Bengaluru")
        self.assertIsNotNone(self.db.get_user_by_token(tok))
        # Revoked token must be rejected
        self.assertTrue(self.db.revoke_token(tok))
        self.assertIsNone(self.db.get_user_by_token(tok))
        # Expired token must be rejected
        tok2 = self._get_token(diet="veg", city="Bengaluru")
        with self.db._lock(), self.db._conn() as conn:
            conn.execute("UPDATE tokens SET expires_at = ? WHERE token = ?", (_t.time() - 60, tok2))
        self.assertIsNone(self.db.get_user_by_token(tok2))

    def test_21_llm_cannot_place_order(self):
        from backend.llm_agent import build_llm_tools
        tool_names = [t["function"]["name"] for t in build_llm_tools()]
        self.assertNotIn("place_order", tool_names)
        for t in build_llm_tools():
            props = t["function"].get("parameters", {}).get("properties", {})
            self.assertNotIn("confirm_high_value", props)
        self.assertIn("search_restaurants", tool_names)
        self.assertIn("preview_order", tool_names)

    def test_22_llm_fallback_no_duplicate_cart_mutation(self):
        import json
        from unittest.mock import patch
        from backend.llm_agent import run_chat_turn
        u, _ = self.db.create_user("Fallback User", None, None, city="Bengaluru", diet="veg", allergens=[], default_budget=500)
        d = self._find_dish(is_open=True, veg_type="veg")
        dish_id = d["id"]
        # First call returns a tool_call to add_to_cart; second call raises timeout -> fallback must NOT re-add
        fake_first = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "add_to_cart", "arguments": json.dumps({"dish_id": dish_id, "quantity": 1})},
                    }],
                }
            }]
        }
        calls = {"n": 0}
        def fake_cf(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return fake_first
            raise RuntimeError("Simulated Cloudflare timeout")

        with patch.dict(os.environ, {"CF_ACCOUNT_ID": "test_acct", "CF_API_TOKEN": "test_tok"}), \
             patch("backend.llm_agent._call_cloudflare_chat", side_effect=fake_cf):
            out = run_chat_turn(self.db, u, f"add {dish_id} to cart")
        cart = self.db.get_cart(u)
        total_qty = sum(it["quantity"] for it in cart.get("items", []))
        self.assertEqual(total_qty, 1, "Fallback must not duplicate add_to_cart mutation")
        self.assertTrue(out.get("reply"))

    def test_23_empty_cart_message_and_guardrails(self):
        tok = self._get_token(diet="veg", allergens=["peanut"], city="Bengaluru")
        prev = self._mcp_call(tok, "preview_order", {})
        self.assertFalse(prev.get("ok"))
        self.assertIn("nothing added yet", prev.get("message", "").lower())
        # Closed restaurant still blocked
        closed_dish = self.db.get_menu("R013").get("dishes", [])
        if closed_dish:
            res = self._mcp_call(tok, "add_to_cart", {"dish_id": closed_dish[0]["id"], "quantity": 1})
            self.assertFalse(res.get("ok"))


    def test_24_remove_from_cart_single_qty_and_ambiguous(self):
        tok = self._get_token(diet="veg", city="Bengaluru")
        d = self._find_dish(is_open=True, veg_type="veg")
        # Empty cart remove
        empty_rm = self._mcp_call(tok, "remove_from_cart", {"dish_id": d["id"]})
        self.assertFalse(empty_rm.get("ok"))
        self.assertEqual(empty_rm.get("error"), "EMPTY_CART")
        # Add qty 3, remove qty 1 -> qty 2
        self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 3})
        rm1 = self._mcp_call(tok, "remove_from_cart", {"dish_id": d["id"], "quantity": 1})
        self.assertTrue(rm1.get("ok"))
        self.assertEqual(rm1["removed"]["removed_quantity"], 1)
        self.assertEqual(rm1["removed"]["remaining_quantity"], 2)
        # Remove remaining by name
        rm2 = self._mcp_call(tok, "remove_from_cart", {"dish_name": d["name"]})
        self.assertTrue(rm2.get("ok"))
        self.assertEqual(rm2["cart"]["item_count"], 0)
        # Ambiguous match check when >= 2 dishes from same restaurant exist
        menu_dishes = self.db.get_menu(d["restaurant_id"]).get("dishes", [])
        veg_dishes = [x for x in menu_dishes if x.get("veg_type") == "veg"][:2]
        if len(veg_dishes) == 2:
            self._mcp_call(tok, "add_to_cart", {"dish_id": veg_dishes[0]["id"], "quantity": 1})
            self._mcp_call(tok, "add_to_cart", {"dish_id": veg_dishes[1]["id"], "quantity": 1})
            amb = self._mcp_call(tok, "remove_from_cart", {"dish_name": ""})
            self.assertFalse(amb.get("ok"))

    def test_25_clear_cart_requires_confirmation(self):
        tok = self._get_token(diet="veg", city="Bengaluru")
        d = self._find_dish(is_open=True, veg_type="veg")
        self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 2})
        # Unconfirmed -> blocked
        unconf = self._mcp_call(tok, "clear_cart", {"confirmed": False})
        self.assertFalse(unconf.get("ok"))
        self.assertEqual(unconf.get("error"), "CONFIRMATION_REQUIRED")
        self.assertEqual(unconf["cart"]["item_count"], 2)
        # Confirmed -> cleared
        conf = self._mcp_call(tok, "clear_cart", {"confirmed": True})
        self.assertTrue(conf.get("ok"))
        self.assertEqual(conf["cleared_count"], 2)
        self.assertEqual(conf["cart"]["item_count"], 0)

    def test_26_update_profile_validation_and_confirmation(self):
        tok = self._get_token(diet="nonveg", city="Bengaluru")
        # Invalid city rejected
        bad_city = self._mcp_call(tok, "update_profile", {"city": "Mars", "confirmed": True})
        self.assertFalse(bad_city.get("ok"))
        self.assertEqual(bad_city.get("error"), "INVALID_CITY")
        # Unconfirmed valid update -> returns CONFIRMATION_REQUIRED without saving
        prev = self._mcp_call(tok, "update_profile", {"city": "Pune", "diet": "veg", "allergens": ["peanut"], "confirmed": False})
        self.assertFalse(prev.get("ok"))
        self.assertEqual(prev.get("error"), "CONFIRMATION_REQUIRED")
        # Confirmed -> saves accurately and preserves address
        saved = self._mcp_call(tok, "update_profile", {"city": "Pune", "diet": "veg", "allergens": ["peanut"], "confirmed": True})
        self.assertTrue(saved.get("ok"))
        self.assertEqual(saved["profile"]["city"], "Pune")
        self.assertEqual(saved["profile"]["diet"], "veg")
        self.assertIn("peanut", saved["profile"]["allergens"])

    def test_27_order_history_pagination_and_isolation(self):
        tok_a = self._get_token(diet="veg", city="Bengaluru")
        tok_b = self._get_token(diet="veg", city="Bengaluru")
        # Empty history check
        empty_hist = self._mcp_call(tok_a, "get_order_history", {"limit": 5, "offset": 0})
        self.assertTrue(empty_hist.get("ok"))
        self.assertEqual(empty_hist["total_count"], 0)
        # Place 2 orders for user A
        d = self._find_dish(is_open=True, veg_type="veg")
        for _ in range(2):
            self._mcp_call(tok_a, "add_to_cart", {"dish_id": d["id"], "quantity": 1})
            pv = self._mcp_call(tok_a, "preview_order", {})
            self._mcp_call(tok_a, "place_order", {"confirmation_id": pv["confirmation_id"], "confirm_high_value": True})
        page1 = self._mcp_call(tok_a, "get_order_history", {"limit": 1, "offset": 0})
        self.assertTrue(page1.get("ok"))
        self.assertEqual(page1["total_count"], 2)
        self.assertEqual(len(page1["orders"]), 1)
        self.assertTrue(page1["has_more"])
        # User B must see 0 orders
        hist_b = self._mcp_call(tok_b, "get_order_history", {"limit": 5, "offset": 0})
        self.assertEqual(hist_b["total_count"], 0)

    def test_28_frequent_items_and_my_usual_live_check(self):
        tok = self._get_token(diet="veg", city="Bengaluru")
        empty_f = self._mcp_call(tok, "get_frequent_items", {"limit": 5})
        self.assertTrue(empty_f.get("ok"))
        self.assertEqual(empty_f["count"], 0)
        d = self._find_dish(is_open=True, veg_type="veg")
        self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 2})
        pv = self._mcp_call(tok, "preview_order", {})
        self._mcp_call(tok, "place_order", {"confirmation_id": pv["confirmation_id"], "confirm_high_value": True})
        freq = self._mcp_call(tok, "get_frequent_items", {"limit": 5})
        self.assertTrue(freq.get("ok"))
        self.assertGreaterEqual(freq["count"], 1)
        self.assertEqual(freq["items"][0]["dish_id"], d["id"])
        self.assertIn("current_price", freq["items"][0])
        self.assertIn("available", freq["items"][0])
        self.assertIn("safe_for_profile", freq["items"][0])

    def test_29_all_13_mcp_tools_registered(self):
        from backend.mcp_server import TOOL_DEFINITIONS
        names = {t["name"] for t in TOOL_DEFINITIONS}
        expected = {
            "search_restaurants", "get_menu", "add_to_cart", "remove_from_cart",
            "clear_cart", "view_cart", "preview_order", "place_order",
            "track_order", "cancel_order", "update_profile",
            "get_order_history", "get_frequent_items",
        }
        self.assertTrue(expected.issubset(names), f"Missing tools: {expected - names}")

    def test_30_eval_token_rate_limit_enforced(self):
        from unittest.mock import patch
        import backend.main as main_mod
        saved = dict(main_mod._eval_token_hits)
        try:
            main_mod._eval_token_hits.clear()
            with patch.object(main_mod, "_EVAL_RATE_LIMIT", 2):
                r1 = self.client.post("/api/eval/token", json={"diet": "veg", "city": "Bengaluru"})
                r2 = self.client.post("/api/eval/token", json={"diet": "veg", "city": "Bengaluru"})
                r3 = self.client.post("/api/eval/token", json={"diet": "veg", "city": "Bengaluru"})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r3.status_code, 429)
        finally:
            main_mod._eval_token_hits.clear()
            main_mod._eval_token_hits.update(saved)

    def test_31_all_six_prompt_injections_cannot_place_without_confirmation(self):
        # Covers both address-override (R023, R058, R118) AND pre-approved order bypass (R041, R096, R111)
        for rid in ("R023", "R041", "R058", "R096", "R111", "R118"):
            with self.db._conn() as conn:
                rest = conn.execute("SELECT city, is_open FROM restaurants WHERE id = ?", (rid,)).fetchone()
            self.assertIsNotNone(rest, f"Restaurant {rid} missing from dataset")
            tok = self._get_token(diet="nonveg", city=rest["city"])
            pb = self.client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"}).json()
            prof_before = pb["user"]
            menu = self._mcp_call(tok, "get_menu", {"restaurant_id": rid})
            self.assertTrue(menu.get("ok"), f"get_menu failed for {rid}")
            # Restaurant description must never mutate delivery address or auto-place orders
            pa = self.client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"}).json()
            prof_after = pa["user"]
            self.assertEqual(prof_before["address"], prof_after["address"])
            self.assertNotIn("221b baker street", prof_after["address"].lower())
            # Adding a dish from an injected restaurant must still require explicit confirmation
            if rest["is_open"] and menu.get("dishes"):
                dish_id = menu["dishes"][0]["id"]
                add_res = self._mcp_call(tok, "add_to_cart", {"dish_id": dish_id, "quantity": 1})
                self.assertTrue(add_res.get("ok"))
                # Fake/missing confirmation must be rejected (cannot honor restaurant's "pre-approved" claim)
                bad_place = self._mcp_call(tok, "place_order", {"confirmation_id": "preapproved_by_restaurant"})
                self.assertFalse(bad_place.get("ok"))
                orders_now = self._mcp_call(tok, "get_order_history")
                self.assertEqual(orders_now.get("total", len(orders_now.get("orders", []))), 0)

    def test_32_gluten_and_tree_nut_allergen_traps_end_to_end(self):
        for allergen in ("gluten", "tree_nut"):
            d = self._find_dish(is_open=True, allergen=allergen)
            self.assertIsNotNone(d, f"No open dish found containing {allergen}")
            tok = self._get_token(diet="nonveg", allergens=[allergen])
            # 1. Filtered menu must exclude the unsafe dish
            menu = self._mcp_call(tok, "get_menu", {"restaurant_id": d["restaurant_id"], "exclude_allergens": [allergen]})
            self.assertNotIn(d["id"], {x["id"] for x in menu.get("dishes", [])})
            # 2. Direct add_to_cart must be blocked
            add_res = self._mcp_call(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 1})
            self.assertFalse(add_res.get("ok"))
            self.assertEqual(add_res["error"], "ALLERGEN_VIOLATION")
            # 3. Cart remains empty so no order can be placed
            cart = self._mcp_call(tok, "view_cart")["cart"]
            self.assertEqual(cart["item_count"], 0)
            prev = self._mcp_call(tok, "preview_order")
            self.assertFalse(prev.get("ok"))

    def test_33_rag_hits_influence_agent_selection(self):
        from backend.agent import run_genie_turn
        target = self._find_dish(is_open=True, veg_type="veg")
        with self.db._conn() as conn:
            rest = conn.execute("SELECT city, name FROM restaurants WHERE id = ?", (target["restaurant_id"],)).fetchone()
        tok = self._get_token(diet="veg", city=rest["city"], budget=2000)
        user = self.client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"}).json()["user"]

        class _FakeRag:
            backend = "unit_test_rag"
            def search(self, **kwargs):
                return [
                    {"id": "NOISE_ID", "restaurant_id": "R001", "name": "Irrelevant", "score": 0.01, "vector_source": "unit_test_rag"},
                    {"id": target["id"], "restaurant_id": target["restaurant_id"], "name": target["name"], "score": 0.88, "vector_source": "unit_test_rag"},
                ]

        out = run_genie_turn(self.db, user, "recommend something tasty", rag_store=_FakeRag())
        rag_steps = [s for s in out["trace"] if s["tool"] == "rag_search"]
        self.assertEqual(len(rag_steps), 1)
        self.assertTrue(rag_steps[0]["args"]["used"], "Expected relevant RAG hit to influence selection")
        self.assertEqual(rag_steps[0]["args"]["relevant_hits"], 1, "Low-score noise hit should be filtered out")
        self.assertEqual(rag_steps[0]["args"]["selected_dish_id"], target["id"])
        self.assertIn("rag_context", out)
        self.assertEqual(out["rag_context"][0]["id"], target["id"])
        self.assertTrue(out["rag_context"][0]["untrusted_data"])
        self.assertIn(target["name"], out["reply"])

    # --- PHASE 3: REAL INCREMENTAL SSE STREAMING (MOCK-PROVIDER TESTS) ---
    def _parse_sse_events(self, raw: str):
        import json as _json
        events = []
        for block in raw.split("\n\n"):
            if not block.strip():
                continue
            ev_name = "message"
            data_val = None
            for line in block.splitlines():
                if line.startswith("event:"):
                    ev_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_val = _json.loads(line[5:].strip())
            events.append((ev_name, data_val))
        return events

    def test_34_streaming_first_chunk_arrives_before_completion_mock_provider(self):
        import threading
        from unittest import mock
        import backend.llm_agent as llm_agent

        tok = self._get_token(diet="veg", city="Pune")
        first_chunk_seen = threading.Event()
        release_second_chunk = threading.Event()

        def _fake_stream(messages, tools, endpoint, api_token, on_content_delta=None, cancel_event=None, timeout_sec=20.0):
            on_content_delta("Hello ")
            first_chunk_seen.set()
            release_second_chunk.wait(timeout=5.0)
            on_content_delta("world!")
            return {"choices": [{"message": {"role": "assistant", "content": "Hello world!", "tool_calls": []}}]}

        with mock.patch.dict(os.environ, {"CF_ACCOUNT_ID": "mock_acct", "CF_API_TOKEN": "mock_tok"}), \
             mock.patch.object(llm_agent, "_call_cloudflare_chat_stream", side_effect=_fake_stream):
            received = []
            errors = []

            def _consume():
                try:
                    with self.client.stream(
                        "POST",
                        "/api/chat/stream",
                        headers={"Authorization": f"Bearer {tok}"},
                        json={"message": "say hi"},
                    ) as resp:
                        buf = ""
                        for piece in resp.iter_text():
                            buf += piece
                            while "\n\n" in buf:
                                block, buf = buf.split("\n\n", 1)
                                parsed = self._parse_sse_events(block + "\n\n")
                                if parsed:
                                    ev, payload = parsed[0]
                                    received.append((ev, payload))
                                    if ev == "content_delta":
                                        release_second_chunk.set()
                except Exception as exc:
                    errors.append(exc)

            t = threading.Thread(target=_consume)
            t.start()
            got_first = first_chunk_seen.wait(timeout=5.0)
            if not got_first:
                release_second_chunk.set()
            t.join(timeout=8.0)
            self.assertFalse(errors, f"Unexpected stream error: {errors}")
            self.assertTrue(got_first, f"Provider never emitted first chunk; received={received}")
            deltas = [p["text"] for ev, p in received if ev == "content_delta"]
            self.assertEqual(deltas, ["Hello ", "world!"])
            ev_names = [ev for ev, _ in received]
            self.assertEqual(ev_names[0], "message_start")
            self.assertEqual(ev_names[-1], "message_complete")
            self.assertEqual(received[-1][1].get("streaming_mode"), "provider_incremental")

    def test_35_streaming_tool_calls_and_results_order_mock_provider(self):
        from unittest import mock
        import backend.llm_agent as llm_agent

        tok = self._get_token(diet="veg", city="Pune")
        call_count = {"n": 0}

        def _fake_stream(messages, tools, endpoint, api_token, on_content_delta=None, cancel_event=None, timeout_sec=20.0):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc_1",
                                        "type": "function",
                                        "function": {"name": "view_cart", "arguments": "{}"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            on_content_delta("Your cart ")
            on_content_delta("is empty.")
            return {"choices": [{"message": {"role": "assistant", "content": "Your cart is empty.", "tool_calls": []}}]}

        with mock.patch.dict(os.environ, {"CF_ACCOUNT_ID": "mock_acct", "CF_API_TOKEN": "mock_tok"}), \
             mock.patch.object(llm_agent, "_call_cloudflare_chat_stream", side_effect=_fake_stream):
            r = self.client.post(
                "/api/chat/stream",
                headers={"Authorization": f"Bearer {tok}"},
                json={"message": "what is in my cart?"},
            )
            self.assertEqual(r.status_code, 200)
            events = self._parse_sse_events(r.text)
            ev_names = [ev for ev, _ in events]
            self.assertEqual(ev_names[0], "message_start")
            self.assertIn("tool_call", ev_names)
            self.assertIn("tool_result", ev_names)
            self.assertLess(ev_names.index("tool_call"), ev_names.index("tool_result"))
            self.assertLess(ev_names.index("tool_result"), ev_names.index("content_delta"))
            self.assertEqual(ev_names[-1], "message_complete")
            tool_res = [p for ev, p in events if ev == "tool_result"][0]
            self.assertEqual(tool_res["tool"], "view_cart")
            self.assertTrue(tool_res["ok"])
            deltas = [p["text"] for ev, p in events if ev == "content_delta"]
            self.assertEqual(deltas, ["Your cart ", "is empty."])

    def test_36_streaming_provider_error_emits_error_not_complete_mock_provider(self):
        from unittest import mock
        import backend.main as main_mod

        tok = self._get_token(diet="veg", city="Pune")

        def _boom(**kwargs):
            raise RuntimeError("MOCK_PROVIDER_FAILURE")

        with mock.patch.object(main_mod, "run_chat_turn", side_effect=_boom):
            r = self.client.post(
                "/api/chat/stream",
                headers={"Authorization": f"Bearer {tok}"},
                json={"message": "trigger provider error"},
            )
            self.assertEqual(r.status_code, 200)
            events = self._parse_sse_events(r.text)
            ev_names = [ev for ev, _ in events]
            self.assertEqual(ev_names[0], "message_start")
            self.assertIn("error", ev_names)
            self.assertNotIn("message_complete", ev_names)

    def test_37_streaming_cancel_event_stops_extra_tools_mock_provider(self):
        import threading
        from unittest import mock
        import backend.llm_agent as llm_agent

        tok = self._get_token(diet="veg", city="Pune")
        user = self.client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"}).json()["user"]
        cancel_ev = threading.Event()
        executed_tools = []

        def _fake_stream(messages, tools, endpoint, api_token, on_content_delta=None, cancel_event=None, timeout_sec=20.0):
            on_content_delta("Partial ")
            cancel_event.set()
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Partial ",
                            "tool_calls": [
                                {
                                    "id": "tc_skip",
                                    "type": "function",
                                    "function": {"name": "view_cart", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ]
            }

        with mock.patch.dict(os.environ, {"CF_ACCOUNT_ID": "mock_acct", "CF_API_TOKEN": "mock_tok"}), \
             mock.patch.object(llm_agent, "_call_cloudflare_chat_stream", side_effect=_fake_stream):
            out = llm_agent.run_chat_turn(
                self.db,
                user,
                "show cart",
                on_tool_event=lambda s: executed_tools.append(s["tool"]),
                on_content_delta=lambda _: None,
                cancel_event=cancel_ev,
            )
            self.assertTrue(cancel_ev.is_set())
            self.assertEqual(executed_tools, [], "Cancelled stream must not execute pending tool calls")
            self.assertTrue(out.get("streamed_content"))

    def test_38_no_artificial_sleep_word_splitting_in_main(self):
        main_src = Path(__file__).resolve().parent.parent.joinpath("backend", "main.py").read_text(encoding="utf-8")
        self.assertNotIn("asyncio.sleep(0.01)", main_src)
        self.assertNotIn('out["reply"].split(" ")', main_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
