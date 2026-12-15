"""Profile-scoped authorization helpers for practice payment records."""

from typing import Any

from fastapi import HTTPException

from backend.profiles import (
    can_read_profile_resource,
    can_write_profile_resource,
    get_active_profile,
)


async def get_payment_profile(
    database: Any,
    user: dict[str, Any],
    *,
    write: bool = False,
) -> dict[str, Any]:
    profile = await get_active_profile(database, user)
    owner = profile.get("owner_id") == user.get("_id")
    allowed = owner or await (
        can_write_profile_resource(database, profile["_id"], user, "payment")
        if write
        else can_read_profile_resource(database, profile["_id"], user, "payment")
    )
    if not allowed:
        action = "write" if write else "read"
        raise HTTPException(403, f"You do not have {action} access to payments in this profile")
    return profile


async def payment_record_query(
    database: Any,
    profile: dict[str, Any],
    owner_field: str,
) -> dict[str, Any]:
    """Include old unscoped records only in the profile owner's default practice."""
    owner_id = profile["owner_id"]
    default_profile = await database.profiles.find_one(
        {"owner_id": owner_id, "is_default": True, "deleted_at": None},
    )
    if not default_profile:
        default_profile = await database.profiles.find(
            {"owner_id": owner_id, "deleted_at": None}
        ).sort("created_at", 1).limit(1).to_list(length=1)
        default_profile = default_profile[0] if default_profile else None

    if default_profile and default_profile["_id"] == profile["_id"]:
        return {"$or": [
            {"profile_id": profile["_id"]},
            {"$and": [
                {owner_field: owner_id},
                {"profile_id": {"$exists": False}},
            ]},
        ]}
    return {"profile_id": profile["_id"]}
