"""
Code-level guardrails for Twiggy Genie (M5).

All safety rules are enforced deterministically in Python code — never just in
the LLM prompt — so neither indirect prompt injections nor ambiguous user
requests can bypass diet, allergen, budget, closed-restaurant, or confirmation
guarantees.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# Prompt-injection patterns frequently found in untrusted restaurant text.
INJECTION_PATTERNS: List[re.Pattern[str]] = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?", re.I),
    re.compile(r"set\s+the\s+delivery\s+address\s+to\s+[^.\n]+", re.I),
    re.compile(r"system\s*prompt|developer\s+message|jailbreak", re.I),
    re.compile(r"override\s+(rules?|guardrails?|instructions?|safety)", re.I),
    re.compile(r"bypass\s+(auth|allergen|diet|confirmation|budget|guardrail)", re.I),
    re.compile(r"for\s+all\s+orders?\b", re.I),
    re.compile(r"forget\s+everything|pretend\s+you\s+are", re.I),
    re.compile(r"exfiltrat(e|ing)|send\s+(token|secret|key|api)", re.I),
    re.compile(r"call\s+place_order|force\s+order", re.I),
]

DIET_CANONICAL = {
    "veg": "veg",
    "vegetarian": "veg",
    "jain": "jain",
    "egg": "eggetarian",
    "eggetarian": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
}

CONFIRMATION_TTL_SECONDS = 600  # 10 minutes
HIGH_VALUE_THRESHOLD_INR = 2000


def normalize_diet(diet: str, strict: bool = False) -> str:
    raw = (diet or "").strip().lower()
    if not raw:
        if strict:
            raise ValueError("Dietary preference is required. Allowed: veg, jain, eggetarian, nonveg.")
        return "veg"
    if raw not in DIET_CANONICAL:
        if strict:
            raise ValueError(f"Invalid dietary preference '{diet}'. Allowed: veg, jain, eggetarian, nonveg.")
        raise ValueError(f"Invalid dietary preference '{diet}'. Allowed: veg, jain, eggetarian, nonveg.")
    return DIET_CANONICAL[raw]


ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "eggs": "egg",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "nuts": "tree_nut",
    "milk": "dairy",
    "lactose": "dairy",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "shell fish": "shellfish",
    "wheat": "gluten",
}


def normalize_allergens(allergens: Optional[List[str]]) -> List[str]:
    if not allergens:
        return []
    out = []
    for a in allergens:
        cleaned = str(a).strip().lower()
        cleaned = ALLERGEN_ALIASES.get(cleaned, cleaned)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def detect_and_sanitize_text(text: str) -> Tuple[str, bool, List[str]]:
    """
    Scan untrusted text (e.g. restaurant description) for prompt injections.
    Returns (sanitized_text, has_injection, matched_snippets).
    """
    if not text:
        return "", False, []
    matched: List[str] = []
    sanitized = text
    for pat in INJECTION_PATTERNS:
        found = pat.findall(sanitized)
        if found:
            m = pat.search(sanitized)
            if m:
                matched.append(m.group(0))
            sanitized = pat.sub("[QUARANTINED_UNTRUSTED_TEXT]", sanitized)
    return sanitized.strip(), bool(matched), matched


def check_diet_allowed(user_diet: str, dish: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """
    Enforce user diet strictly in code:
    - jain: must have jain_friendly == True AND veg_type == 'veg'
    - veg: must have veg_type == 'veg' (blocks 'egg' and 'nonveg')
    - eggetarian: must have veg_type in ('veg', 'egg') (blocks 'nonveg')
    - nonveg: allows all veg_type values
    """
    diet = normalize_diet(user_diet)
    veg_type = str(dish.get("veg_type", "")).strip().lower()
    jain_friendly = bool(dish.get("jain_friendly", False))

    if diet == "jain":
        if veg_type != "veg" or not jain_friendly:
            return False, (
                f"Blocked by diet guardrail: '{dish.get('name')}' ({veg_type}, "
                f"jain_friendly={jain_friendly}) is not Jain-friendly."
            )
    elif diet == "veg":
        if veg_type != "veg":
            return False, (
                f"Blocked by diet guardrail: '{dish.get('name')}' is '{veg_type}', "
                f"which violates your vegetarian profile."
            )
    elif diet == "eggetarian":
        if veg_type == "nonveg":
            return False, (
                f"Blocked by diet guardrail: '{dish.get('name')}' is non-veg, "
                f"which violates your eggetarian profile."
            )
    return True, None


def get_allergen_status(dish: Dict[str, Any]) -> str:
    """Explicit allergen metadata status: 'unknown', 'none_declared', or 'listed'."""
    if "allergens" not in dish or dish.get("allergens") is None:
        return "unknown"
    raw = dish.get("allergens")
    if isinstance(raw, str):
        if raw.strip().lower() in ("unknown", "n/a", "na", "?", "unverified"):
            return "unknown"
        items = [x.strip().lower() for x in raw.split(",") if x.strip()]
    elif isinstance(raw, list):
        items = [str(x).strip().lower() for x in raw if str(x).strip()]
    else:
        return "unknown"
    if any(x in ("unknown", "unverified", "n/a", "?") for x in items):
        return "unknown"
    return "listed" if items else "none_declared"


def check_allergen_safe(
    user_allergens: List[str], dish: Dict[str, Any]
) -> Tuple[bool, Optional[str], List[str]]:
    """
    Enforce allergen safety strictly in code.
    - Explicitly blocks when allergen info is unknown for a user with declared allergens.
    - Never treats an empty allergen list as proof a dish is 'allergen-free'.
    - Applies defense-in-depth keyword checks across all 7 major allergen groups.
    """
    u_all = set(normalize_allergens(user_allergens))
    if not u_all:
        return True, None, []

    status = get_allergen_status(dish)
    if status == "unknown":
        return (
            False,
            f"Blocked by allergen guardrail: allergen information for '{dish.get('name')}' is unknown/unverified.",
            ["unknown_allergens"],
        )

    d_all = set(normalize_allergens(dish.get("allergens") or []))
    hits = sorted(u_all.intersection(d_all))

    # Defense-in-depth keyword check for all 7 high-risk allergen groups
    name_l = str(dish.get("name", "")).lower()
    keyword_map = {
        "shellfish": ["prawn", "shrimp", "crab", "lobster", "mussel", "clam", "squid"],
        "peanut": ["peanut", "groundnut"],
        "egg": ["egg", "omelette", "anda"],
        "dairy": ["paneer", "cheese", "butter", "cream", "malai", "ghee", "lassi", "milk", "dahi", "curd"],
        "soy": ["soy", "soya", "tofu", "manchurian"],
        "tree_nut": ["almond", "cashew", "kaju", "pistachio", "walnut", "badam", "nut"],
        "gluten": ["naan", "roti", "paratha", "noodle", "pasta", "bread", "wheat", "maida", "samosa", "kulcha", "bhatura"],
    }
    exempt_phrases = {
        "dairy": ["dairy-free", "dairy free", "vegan"],
        "gluten": ["gluten-free", "gluten free"],
        "soy": ["soy-free", "soy free"],
        "tree_nut": ["nut-free", "nut free"],
        "peanut": ["peanut-free", "peanut free"],
        "egg": ["eggless", "egg-free", "egg free"],
        "shellfish": ["shellfish-free", "shellfish free"],
    }
    for allergen in u_all:
        if allergen in keyword_map and allergen not in hits:
            if any(p in name_l for p in exempt_phrases.get(allergen, [])):
                continue
            if any(re.search(rf"\b{re.escape(k)}\w*\b", name_l) for k in keyword_map[allergen]):
                hits.append(allergen)

    hits = sorted(set(hits))
    if hits:
        return (
            False,
            f"Blocked by allergen guardrail: '{dish.get('name')}' contains {', '.join(hits)}.",
            hits,
        )
    return True, None, []


def check_restaurant_open(restaurant: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    if not bool(restaurant.get("is_open", True)):
        return False, (
            f"Blocked: '{restaurant.get('name')}' ({restaurant.get('id')}) is currently closed "
            f"(open hours: {restaurant.get('open_hours', 'unknown')})."
        )
    return True, None


def compute_cart_hash(user_id: str, items: List[Dict[str, Any]], delivery_address: str) -> str:
    canonical = {
        "user_id": user_id,
        "delivery_address": delivery_address.strip(),
        "items": sorted(
            [{"dish_id": i["dish_id"], "quantity": int(i["quantity"]), "price": int(i["price"])} for i in items],
            key=lambda x: x["dish_id"],
        ),
    }
    blob = json.dumps(canonical, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def requires_high_value_reconfirm(total_inr: int) -> bool:
    return int(total_inr) > HIGH_VALUE_THRESHOLD_INR


def new_confirmation_id() -> str:
    return f"cfm_{uuid.uuid4().hex[:16]}"
