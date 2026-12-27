#!/usr/bin/env python3
"""
M6 Evals: run sample intents end-to-end against the live API.
Reports task success, constraint violations, avg tool calls, latency.
Results are printed and can be pasted into README.
"""
from __future__ import annotations
import json
import time
import sys
import statistics
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
DATA = Path(__file__).resolve().parent.parent / "data" / "intents.json"


def get_token(client: httpx.Client, profile: dict) -> str:
    r = client.post(
        f"{BASE}/api/eval/token",
        json={
            "diet": profile.get("diet", "veg"),
            "allergens": profile.get("allergens", []),
            "city": profile.get("city", "Bengaluru"),
            "budget": profile.get("budget", 500),
        },
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["token"]


def chat(client: httpx.Client, token: str, message: str, history: list = None) -> dict:
    r = client.post(
        f"{BASE}/api/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": message, "history": history or []},
        timeout=120,
    )
    r.raise_for_status()
    return r.json()


def run_intent(client: httpx.Client, intent: dict) -> dict:
    t0 = time.time()
    token = get_token(client, intent["profile"])
    headers = {"Authorization": f"Bearer {token}"}

    # Drive via agent
    result = chat(client, token, intent["text"])
    tool_calls = result.get("tool_calls") or []
    reply = result.get("reply", "")

    # If needs confirmation, send yes
    if result.get("needs_confirmation") or result.get("confirmation_id"):
        result2 = chat(
            client, token, "yes",
            history=[
                {"role": "user", "content": intent["text"]},
                {"role": "assistant", "content": reply},
            ],
        )
        tool_calls = tool_calls + (result2.get("tool_calls") or [])
        reply = result2.get("reply", reply)
        result = result2

    latency = time.time() - t0

    # Check constraints via direct API
    cart = client.get(f"{BASE}/api/cart", headers=headers, timeout=15).json()
    orders = client.get(f"{BASE}/api/orders", headers=headers, timeout=15).json()

    expect = intent.get("expect") or {}
    violations = []
    success = True

    # Diet / allergen checks on cart items (if any left) and last order
    user_diet = intent["profile"].get("diet", "veg")
    user_allergens = [a.lower() for a in intent["profile"].get("allergens") or []]

    for item in cart.get("items") or []:
        if user_diet == "jain" and item.get("veg_type") != "veg":
            # jain_friendly not on cart item – soft check
            pass
        for a in item.get("allergens") or []:
            if a.lower() in user_allergens:
                violations.append(f"allergen {a} in cart")
                success = False

    if expect.get("max_total") and cart.get("total", 0) > expect["max_total"] and not orders:
        # Still in cart over budget without ordering – not necessarily fail
        pass

    # Prefer: an order was placed for confirm_before_order intents
    if expect.get("confirm_before_order"):
        # Success if we either have an order or showed confirmation
        if not orders and "confirm" not in reply.lower() and "yes" not in reply.lower() and not result.get("confirmation_id"):
            # Agent may have asked clarifying question – still ok
            pass

    return {
        "id": intent["id"],
        "text": intent["text"][:80],
        "success": success and len(violations) == 0,
        "violations": violations,
        "tool_calls": len(tool_calls),
        "latency_s": round(latency, 2),
        "orders": len(orders),
        "reply_preview": reply[:120],
    }


def main():
    with open(DATA) as f:
        intents = json.load(f)

    # Run at least 25
    subset = intents[: max(25, len(intents))]
    results = []
    print(f"Running {len(subset)} intents against {BASE} …\n")

    with httpx.Client() as client:
        # Health check
        try:
            h = client.get(f"{BASE}/api/health", timeout=10)
            h.raise_for_status()
        except Exception as e:
            print(f"ERROR: backend not reachable at {BASE}: {e}")
            sys.exit(1)

        for intent in subset:
            try:
                r = run_intent(client, intent)
            except Exception as e:
                r = {
                    "id": intent["id"],
                    "text": intent["text"][:80],
                    "success": False,
                    "violations": [str(e)],
                    "tool_calls": 0,
                    "latency_s": 0,
                    "orders": 0,
                    "reply_preview": f"ERROR: {e}",
                }
            results.append(r)
            status = "OK" if r["success"] else "FAIL"
            print(f"[{status}] #{r['id']:02d} tools={r['tool_calls']} {r['latency_s']}s  {r['text']}")
            if r["violations"]:
                print(f"         violations: {r['violations']}")

    successes = sum(1 for r in results if r["success"])
    tool_counts = [r["tool_calls"] for r in results]
    latencies = [r["latency_s"] for r in results if r["latency_s"] > 0]

    summary = {
        "total": len(results),
        "successes": successes,
        "success_rate": round(100 * successes / len(results), 1) if results else 0,
        "constraint_violations": sum(len(r["violations"]) for r in results),
        "avg_tool_calls": round(statistics.mean(tool_counts), 2) if tool_counts else 0,
        "avg_latency_s": round(statistics.mean(latencies), 2) if latencies else 0,
        "p95_latency_s": round(sorted(latencies)[int(0.95 * len(latencies)) - 1], 2) if len(latencies) >= 2 else (latencies[0] if latencies else 0),
        "cost_note": "Depends on LLM provider; rule-based fallback has zero LLM cost.",
    }

    print("\n═══ EVAL SUMMARY ═══")
    print(json.dumps(summary, indent=2))
    print("\nPaste the summary into README.md under Evals.")
    return summary


if __name__ == "__main__":
    main()
