from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

PLAN_CATALOG: dict[str, dict[str, Any]] = {
    "free": {
        "name": "Free",
        "price_paise": 0,
        "case_limit": 5,
        "description": "Essential tools to manage your practice.",
        "features": [
            "5 case creations",
            "Document translation",
            "Reminders and notifications",
            "Client management",
            "Multiple client management",
            "Multiple profile management",
        ],
    },
    "go": {
        "name": "Go",
        "price_paise": 37_500,
        "case_limit": 25,
        "description": "More room for your practice, plus payment and dictionary tools.",
        "features": [
            "Everything in Free",
            "25 case creations per purchase",
            "Payment management",
            "Legal Dictionary",
        ],
    },
    "pro": {
        "name": "Pro",
        "price_paise": 70_000,
        "case_limit": 50,
        "description": "The complete LegalSmart research and practice workspace.",
        "features": [
            "Everything in Go",
            "50 case creations per purchase",
            "Legal Knowledge Hub",
            "Live Court Board Display",
            "All Laws section",
        ],
    },
}

FEATURE_MINIMUM_PLAN = {
    "payment_management": "go",
    "legal_dictionary": "go",
    "legal_knowledge_hub": "pro",
    "live_court_board": "pro",
    "all_laws": "pro",
}

PLAN_RANK = {"free": 0, "go": 1, "pro": 2}


def plan_catalog() -> list[dict[str, Any]]:
    return [
        {"key": key, **{**value, "features": list(value["features"])}}
        for key, value in PLAN_CATALOG.items()
    ]


async def get_plan_state(
    database: Any,
    user: dict[str, Any],
    is_admin: bool = False,
) -> dict[str, Any]:
    if is_admin:
        return {
            "plan": "admin_exempt",
            "plan_name": "Administrator",
            "plan_status": "active",
            "case_limit": None,
            "cases_used": 0,
            "cases_remaining": None,
            "paid_features_active": True,
            "started_at": None,
            "purchase_id": None,
            "legacy_subscription": None,
        }

    now = datetime.now(timezone.utc)
    legacy = await database.case_subscriptions.find({
        "user_id": user["_id"],
        "status": {"$in": ["active", "resumed", "pending", "halted", "cancelled", "paused"]},
        "current_end": {"$gt": now},
    }).sort("current_end", -1).to_list(length=1)
    if legacy:
        current = legacy[0]
        return {
            "plan": "legacy_unlimited",
            "plan_name": "Legacy Unlimited",
            "plan_status": "active",
            "case_limit": None,
            "cases_used": 0,
            "cases_remaining": None,
            "paid_features_active": False,
            "started_at": current.get("current_start"),
            "purchase_id": current.get("razorpay_subscription_id"),
            "legacy_subscription": {
                "status": current.get("status", "active"),
                "current_period_end": current.get("current_end"),
                "cancel_at_cycle_end": bool(current.get("cancel_at_cycle_end")),
            },
        }

    usage = await database.case_usage.find_one({"user_id": user["_id"]})
    plan = usage.get("plan_name", "free") if usage else "free"
    if plan not in PLAN_CATALOG or plan == "free":
        limit = int(usage.get("free_case_limit", PLAN_CATALOG["free"]["case_limit"])) if usage else 5
        used = int(usage.get("free_cases_used", 0)) if usage else 0
        remaining = int(usage.get("free_cases_remaining", max(0, limit - used))) if usage else 5
        return {
            "plan": "free",
            "plan_name": "Free",
            "plan_status": "active" if remaining > 0 else "exhausted",
            "case_limit": limit,
            "cases_used": used,
            "cases_remaining": max(0, remaining),
            "paid_features_active": False,
            "started_at": usage.get("created_at") if usage else None,
            "purchase_id": None,
            "legacy_subscription": None,
        }

    limit = int(usage.get("plan_case_limit", PLAN_CATALOG[plan]["case_limit"]))
    used = int(usage.get("plan_cases_used", 0))
    remaining = max(0, int(usage.get("plan_cases_remaining", limit - used)))
    active = remaining > 0
    return {
        "plan": plan,
        "plan_name": PLAN_CATALOG[plan]["name"],
        "plan_status": "active" if active else "exhausted",
        "case_limit": limit,
        "cases_used": used,
        "cases_remaining": remaining,
        "paid_features_active": active,
        "started_at": usage.get("plan_started_at"),
        "purchase_id": str(usage.get("plan_purchase_id")) if usage.get("plan_purchase_id") else None,
        "legacy_subscription": None,
    }


def feature_is_available(feature: str, plan_state: dict[str, Any]) -> bool:
    required = FEATURE_MINIMUM_PLAN.get(feature)
    if required is None:
        return True
    if plan_state["plan"] == "admin_exempt":
        return True
    if not plan_state.get("paid_features_active"):
        return False
    return PLAN_RANK.get(plan_state["plan"], -1) >= PLAN_RANK[required]


async def require_feature_access(
    database: Any,
    user: dict[str, Any],
    feature: str,
    is_admin: bool = False,
) -> None:
    from fastapi import HTTPException

    state = await get_plan_state(database, user, is_admin)
    if feature_is_available(feature, state):
        return
    required = FEATURE_MINIMUM_PLAN[feature]
    allowed_upgrades = [
        key for key in ("go", "pro")
        if PLAN_RANK[key] >= PLAN_RANK[required]
        and PLAN_RANK[key] > PLAN_RANK.get(state["plan"], -1)
    ]
    feature_labels = {
        "payment_management": "Payment Management",
        "legal_dictionary": "Legal Dictionary",
        "legal_knowledge_hub": "Legal Knowledge Hub",
        "live_court_board": "Live Court Board",
        "all_laws": "All Laws",
    }
    raise HTTPException(
        status_code=402,
        detail={
            "code": "PLAN_FEATURE_REQUIRED",
            "feature": feature,
            "feature_name": feature_labels.get(feature, feature),
            "current_plan": state["plan"],
            "required_plan": required,
            "upgrade_plans": allowed_upgrades,
            "message": "Upgrade your plan to unlock this feature.",
        },
    )
