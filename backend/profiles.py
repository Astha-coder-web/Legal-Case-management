"""Multi-profile workspaces and client profile memberships."""

import secrets
import re
from datetime import datetime, timezone
from typing import Annotated, Any, Callable

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from pymongo import ASCENDING


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    category: str = Field(default="General", max_length=100)
    image_url: str = Field(default="", max_length=500)


class ProfileUpdate(ProfileCreate):
    pass


class MembershipCreate(RequestModel):
    email: EmailStr
    permission: str = Field(pattern=r"^(read_only|read_write)$")
    case_ids: list[str] = Field(default_factory=list)


class MembershipUpdate(RequestModel):
    permission: str = Field(pattern=r"^(read_only|read_write)$")
    case_ids: list[str] = Field(default_factory=list)


class TeamMemberCreate(RequestModel):
    user_id: str
    case_permission: str = Field(default="no_access", pattern=r"^(no_access|read_only|read_write)$")
    client_permission: str = Field(default="no_access", pattern=r"^(no_access|read_only|read_write)$")
    payment_permission: str = Field(default="no_access", pattern=r"^(no_access|read_only|read_write)$")
    role: str = Field(default="member", pattern=r"^(member|administrator)$")


class TeamMemberUpdate(RequestModel):
    case_permission: str | None = Field(default=None, pattern=r"^(no_access|read_only|read_write)$")
    client_permission: str | None = Field(default=None, pattern=r"^(no_access|read_only|read_write)$")
    payment_permission: str | None = Field(default=None, pattern=r"^(no_access|read_only|read_write)$")
    role: str | None = Field(default=None, pattern=r"^(member|administrator)$")


def _oid(value: str, label: str) -> ObjectId:
    try:
        return ObjectId(value)
    except Exception:
        raise HTTPException(404, f"{label} not found") from None


def permission_level(permission: str | None) -> int:
    return {"no_access": 0, "read_only": 1, "read_write": 2}.get(permission or "no_access", 0)


def _permission_from_mapping(mapping: Any, key: str) -> str | None:
    if not isinstance(mapping, dict):
        return None
    value = mapping.get(key)
    return value if isinstance(value, str) and value in {"no_access", "read_only", "read_write"} else None


async def case_access(
    database: Any,
    user: dict[str, Any],
    case: dict[str, Any],
    profile: dict[str, Any],
    *,
    memberships_by_profile: dict[ObjectId, dict[str, Any]],
    clients_by_profile: dict[ObjectId, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Resolve read/write rights from the profile membership and case access maps."""
    profile_id = profile["_id"]
    if profile.get("owner_id") == user["_id"]:
        return {"can_read": True, "can_edit": True, "access_type": "owner"}

    membership = memberships_by_profile.get(profile_id)
    if membership:
        permission = membership.get("case_permission", membership.get("permission", "read_only"))
        if not isinstance(permission, str):
            permission = "no_access"
        override = _permission_from_mapping(case.get("team_access"), str(user["_id"]))
        if override is not None:
            permission = override
        legacy_case_ids = membership.get("case_ids")
        if (
            "case_permission" not in membership
            and isinstance(legacy_case_ids, list)
            and legacy_case_ids
            and case.get("_id") not in legacy_case_ids
        ):
            permission = "no_access"
        level = permission_level(permission)
        return {
            "can_read": level >= 1,
            "can_edit": level >= 2,
            "access_type": "team",
        }

    client_ids = {
        str(client["_id"])
        for client in clients_by_profile.get(profile_id, [])
        if str(client.get("email", "")).strip().casefold()
        == str(user.get("email", "")).strip().casefold()
    }
    client_access = case.get("client_access")
    if isinstance(client_access, dict):
        levels = [
            permission_level(_permission_from_mapping(client_access, client_id))
            for client_id in client_ids
        ]
        level = max(levels, default=0)
        return {
            "can_read": level >= 1,
            "can_edit": level >= 2,
            "access_type": "client",
        }
    return {"can_read": False, "can_edit": False, "access_type": "none"}


async def get_profile_membership(
    database: Any,
    profile_id: ObjectId,
    user: dict[str, Any],
) -> dict[str, Any] | None:
    entries = await database.profile_invitations.find({"profile_id": profile_id}).to_list(length=None)
    email = str(user.get("email", "")).strip().casefold()
    for entry in entries:
        if entry.get("deleted_at") is not None or entry.get("status") not in ("active", "accepted"):
            continue
        member_id = entry.get("user_id")
        if member_id is not None:
            if member_id == user["_id"]:
                return entry
            continue
        if email and str(entry.get("email", "")).strip().casefold() == email:
            return entry
    return None


async def is_profile_owner(database: Any, profile_id: ObjectId, user: dict[str, Any]) -> bool:
    return await database.profiles.find_one({
        "_id": profile_id, "owner_id": user["_id"], "deleted_at": None,
    }) is not None


async def can_manage_profile(database: Any, profile_id: ObjectId, user: dict[str, Any]) -> bool:
    if await is_profile_owner(database, profile_id, user):
        return True
    membership = await get_profile_membership(database, profile_id, user)
    return bool(membership and membership.get("role") == "administrator")


async def can_read_profile_resource(database: Any, profile_id: ObjectId, user: dict[str, Any], resource: str) -> bool:
    if await is_profile_owner(database, profile_id, user):
        return True
    membership = await get_profile_membership(database, profile_id, user)
    if not membership:
        return False
    if resource == "case":
        # Case-level grants can expose individual matters even when the team
        # member's profile-wide default is set to No Access.
        return True
    permission = membership.get(f"{resource}_permission")
    if permission is None and resource == "case":
        permission = membership.get("permission", "read_only")
    return permission_level(permission) >= 1


async def can_write_profile_resource(database: Any, profile_id: ObjectId, user: dict[str, Any], resource: str) -> bool:
    if await is_profile_owner(database, profile_id, user):
        return True
    membership = await get_profile_membership(database, profile_id, user)
    if not membership:
        return False
    permission = membership.get(f"{resource}_permission")
    if permission is None and resource == "case":
        permission = membership.get("permission", "read_only")
    return permission_level(permission) >= 2


async def visible_case_counts(database: Any, profile: dict[str, Any], user: dict[str, Any]) -> tuple[int, int]:
    profile_id = profile["_id"]
    if profile.get("owner_id") == user["_id"]:
        total = await database.cases.count_documents({"profile_id": profile_id})
        active = await database.cases.count_documents({"profile_id": profile_id, "status": "active"})
        return total, active
    membership = await get_profile_membership(database, profile_id, user)
    if not membership:
        return 0, 0
    cases = await database.cases.find({"profile_id": profile_id}).to_list(length=None)
    visible = []
    user_id = str(user["_id"])
    for case in cases:
        permission = membership.get("case_permission", membership.get("permission", "read_only"))
        team_access = case.get("team_access")
        override = team_access.get(user_id) if isinstance(team_access, dict) else None
        if override is not None:
            permission = override
        legacy_case_ids = membership.get("case_ids")
        if (
            "case_permission" not in membership
            and isinstance(legacy_case_ids, list)
            and legacy_case_ids
            and case.get("_id") not in legacy_case_ids
        ):
            permission = "no_access"
        if permission_level(permission) >= 1:
            visible.append(case)
    return len(visible), sum(1 for case in visible if case.get("status") == "active")


def _serialize_profile(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(doc["_id"]),
        "name": doc["name"],
        "description": doc.get("description", ""),
        "category": doc.get("category", "General"),
        "image_url": doc.get("image_url", ""),
        "owner_id": str(doc["owner_id"]),
        "created_at": doc["created_at"].isoformat() if doc.get("created_at") else None,
        "updated_at": doc["updated_at"].isoformat() if doc.get("updated_at") else None,
    }


async def ensure_default_profile(database: Any, user: dict[str, Any]) -> dict[str, Any]:
    profile = await database.profiles.find_one({
        "owner_id": user["_id"],
        "deleted_at": None,
    })
    if profile:
        if not user.get("active_profile_id"):
            await database.users.update_one(
                {"_id": user["_id"]},
                {"$set": {"active_profile_id": profile["_id"]}},
            )
            user["active_profile_id"] = profile["_id"]
        await database.cases.update_many(
            {"user_id": user["_id"], "profile_id": {"$exists": False}},
            {"$set": {"profile_id": profile["_id"]}},
        )
        await database.clients.update_many(
            {"user_id": user["_id"], "profile_id": {"$exists": False}},
            {"$set": {"profile_id": profile["_id"]}},
        )
        await database.attachments.update_many(
            {"user_id": user["_id"], "profile_id": {"$exists": False}},
            {"$set": {"profile_id": profile["_id"]}},
        )
        return profile

    now = datetime.now().astimezone()
    profile = {
        "owner_id": user["_id"],
        "name": "Main practice",
        "description": "Default workspace",
        "category": "General",
        "image_url": "",
        "is_default": True,
        "created_at": now,
        "updated_at": now,
        "deleted_at": None,
    }
    result = await database.profiles.insert_one(profile)
    profile["_id"] = result.inserted_id
    await database.users.update_one(
        {"_id": user["_id"]},
        {"$set": {"active_profile_id": result.inserted_id, "updated_at": now}},
    )
    user["active_profile_id"] = result.inserted_id

    await database.cases.update_many(
        {"user_id": user["_id"], "profile_id": {"$exists": False}},
        {"$set": {"profile_id": result.inserted_id}},
    )
    await database.clients.update_many(
        {"user_id": user["_id"], "profile_id": {"$exists": False}},
        {"$set": {"profile_id": result.inserted_id}},
    )
    await database.attachments.update_many(
        {"user_id": user["_id"], "profile_id": {"$exists": False}},
        {"$set": {"profile_id": result.inserted_id}},
    )
    return profile


async def get_active_profile(database: Any, user: dict[str, Any]) -> dict[str, Any]:
    profile_id = user.get("active_profile_id")
    profile = None
    if profile_id:
        oid = profile_id if isinstance(profile_id, ObjectId) else _oid(str(profile_id), "Profile")
        candidate = await database.profiles.find_one({"_id": oid, "deleted_at": None})
        if candidate and (
            candidate.get("owner_id") == user["_id"]
            or await can_read_profile_resource(database, oid, user, "case")
        ):
            profile = candidate
    if profile:
        return profile
    return await ensure_default_profile(database, user)


def create_profiles_router(
    get_database: Callable[..., Any],
    current_user: Callable[..., Any],
    csrf_check: Callable[..., Any],
) -> APIRouter:
    router = APIRouter()

    async def db_dep(database: Annotated[Any, Depends(get_database)]):
        return database

    @router.get("/api/profiles")
    async def list_profiles(
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        default_profile = await ensure_default_profile(database, user)
        owned_profiles = await database.profiles.find({
            "owner_id": user["_id"],
            "deleted_at": None,
        }).sort("created_at", ASCENDING).to_list(length=None)
        all_profiles = await database.profiles.find({"deleted_at": None}).sort("created_at", ASCENDING).to_list(length=None)
        profiles = list(owned_profiles)
        owned_ids = {item["_id"] for item in owned_profiles}
        for candidate in all_profiles:
            if candidate["_id"] not in owned_ids and await can_read_profile_resource(database, candidate["_id"], user, "case"):
                profiles.append(candidate)
        shared_owner_ids = {
            profile.get("owner_id") for profile in profiles
            if profile.get("owner_id") != user["_id"]
        }
        shared_owners = await database.users.find({"_id": {"$in": list(shared_owner_ids)}}).to_list(length=None) if shared_owner_ids else []
        owner_names = {
            owner["_id"]: str(owner.get("name") or owner.get("email") or "Profile owner")
            for owner in shared_owners
        }
        profile_ids = {item["_id"] for item in profiles}
        active_id = user.get("active_profile_id") or default_profile["_id"]
        if active_id not in profile_ids:
            active_id = default_profile["_id"]
            await database.users.update_one({"_id": user["_id"]}, {"$set": {"active_profile_id": active_id}})
            user["active_profile_id"] = active_id
        items = []
        for profile in profiles:
            item = _serialize_profile(profile)
            item["is_active"] = profile["_id"] == active_id
            is_owner = profile.get("owner_id") == user["_id"]
            item["owner_name"] = None if is_owner else owner_names.get(profile.get("owner_id"), "Profile owner")
            membership = await get_profile_membership(database, profile["_id"], user)
            item["case_permission"] = (
                "read_write"
                if is_owner
                else (membership or {}).get("case_permission", (membership or {}).get("permission", "no_access"))
            )
            item["client_permission"] = (
                "read_write"
                if is_owner
                else (membership or {}).get("client_permission", "no_access")
            )
            item["payment_permission"] = (
                "read_write"
                if is_owner
                else (membership or {}).get("payment_permission", "no_access")
            )
            item["total_cases"], item["active_cases"] = await visible_case_counts(database, profile, user)
            if await can_read_profile_resource(database, profile["_id"], user, "client"):
                item["total_clients"] = await database.clients.count_documents({
                    "profile_id": profile["_id"],
                    "deleted_at": None,
                })
            else:
                item["total_clients"] = 0
            items.append(item)
        return {"items": items, "active_profile_id": str(active_id)}

    @router.get("/api/profiles/overview")
    async def profiles_overview(
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        await ensure_default_profile(database, user)
        owned_profiles = await database.profiles.find({
            "owner_id": user["_id"],
            "deleted_at": None,
        }).sort("created_at", ASCENDING).to_list(length=None)
        all_profiles = await database.profiles.find({"deleted_at": None}).sort("created_at", ASCENDING).to_list(length=None)
        profiles = list(owned_profiles)
        owned_ids = {item["_id"] for item in owned_profiles}
        for candidate in all_profiles:
            if candidate["_id"] not in owned_ids and await can_read_profile_resource(database, candidate["_id"], user, "case"):
                profiles.append(candidate)
        items = []
        for profile in profiles:
            profile_id = profile["_id"]
            if await can_read_profile_resource(database, profile_id, user, "client"):
                clients = await database.clients.find({
                    "profile_id": profile_id,
                    "deleted_at": None,
                }).to_list(length=None)
            else:
                clients = []
            invitations = await database.profile_invitations.find({
                "owner_id": user["_id"],
                "profile_id": profile_id,
                "status": {"$ne": "revoked"},
            }).to_list(length=None)
            permission_by_email = {
                str(invitation.get("email", "")).lower(): invitation.get("permission", "read_only")
                for invitation in invitations
            }
            client_items = []
            for client in clients:
                email = str(client.get("email", "")).lower()
                client_items.append({
                    "id": str(client["_id"]),
                    "name": client.get("name", ""),
                    "email": client.get("email", ""),
                    "permission": permission_by_email.get(email, "not_invited"),
                })
            items.append({
                **_serialize_profile(profile),
                "total_cases": (await visible_case_counts(database, profile, user))[0],
                "total_clients": len(client_items),
                "clients": client_items,
            })
        return {"items": items}

    @router.post("/api/profiles", status_code=status.HTTP_201_CREATED)
    async def create_profile(
        body: ProfileCreate,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        now = datetime.now().astimezone()
        doc = {
            "owner_id": user["_id"],
            "name": body.name.strip(),
            "description": body.description.strip(),
            "category": body.category.strip() or "General",
            "image_url": body.image_url.strip(),
            "is_default": False,
            "created_at": now,
            "updated_at": now,
            "deleted_at": None,
        }
        result = await database.profiles.insert_one(doc)
        doc["_id"] = result.inserted_id
        await database.users.update_one(
            {"_id": user["_id"]},
            {"$set": {"active_profile_id": result.inserted_id}},
        )
        user["active_profile_id"] = result.inserted_id
        item = _serialize_profile(doc)
        item["is_active"] = True
        return item

    @router.get("/api/profiles/{profile_id}")
    async def get_profile(
        profile_id: str,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        oid = _oid(profile_id, "Profile")
        doc = await database.profiles.find_one({
            "_id": oid, "deleted_at": None,
        })
        if not doc or (
            doc.get("owner_id") != user["_id"]
            and not await can_read_profile_resource(database, oid, user, "case")
        ):
            raise HTTPException(404, "Profile not found")
        return _serialize_profile(doc)

    @router.put("/api/profiles/{profile_id}")
    async def update_profile(
        profile_id: str,
        body: ProfileUpdate,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        oid = _oid(profile_id, "Profile")
        doc = await database.profiles.find_one({
            "_id": oid, "owner_id": user["_id"], "deleted_at": None,
        })
        if not doc:
            raise HTTPException(404, "Profile not found")
        fields = {
            "name": body.name.strip(),
            "description": body.description.strip(),
            "category": body.category.strip() or "General",
            "image_url": body.image_url.strip(),
            "updated_at": datetime.now().astimezone(),
        }
        await database.profiles.update_one({"_id": oid}, {"$set": fields})
        doc.update(fields)
        return _serialize_profile(doc)

    @router.post("/api/profiles/{profile_id}/switch")
    async def switch_profile(
        profile_id: str,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        oid = _oid(profile_id, "Profile")
        doc = await database.profiles.find_one({
            "_id": oid, "deleted_at": None,
        })
        if not doc or (
            doc.get("owner_id") != user["_id"]
            and not await can_read_profile_resource(database, oid, user, "case")
        ):
            raise HTTPException(404, "Profile not found")
        await database.users.update_one(
            {"_id": user["_id"]}, {"$set": {"active_profile_id": oid}},
        )
        user["active_profile_id"] = oid
        item = _serialize_profile(doc)
        item["is_active"] = True
        return item

    @router.delete("/api/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_profile(
        profile_id: str,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> None:
        csrf_check(request)
        oid = _oid(profile_id, "Profile")
        doc = await database.profiles.find_one({
            "_id": oid, "owner_id": user["_id"], "deleted_at": None,
        })
        if not doc:
            raise HTTPException(404, "Profile not found")
        count = await database.profiles.count_documents({
            "owner_id": user["_id"], "deleted_at": None,
        })
        if count <= 1:
            raise HTTPException(409, "You must keep at least one profile")
        await database.profiles.update_one(
            {"_id": oid}, {"$set": {"deleted_at": datetime.now().astimezone()}},
        )
        if user.get("active_profile_id") == oid:
            replacement = await database.profiles.find_one({
                "owner_id": user["_id"], "deleted_at": None,
            })
            if replacement:
                await database.users.update_one(
                    {"_id": user["_id"]},
                    {"$set": {"active_profile_id": replacement["_id"]}},
                )
                user["active_profile_id"] = replacement["_id"]

    @router.get("/api/profiles/{profile_id}/dashboard")
    async def profile_dashboard(
        profile_id: str,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        oid = _oid(profile_id, "Profile")
        profile = await database.profiles.find_one({
            "_id": oid, "owner_id": user["_id"], "deleted_at": None,
        })
        if not profile:
            raise HTTPException(404, "Profile not found")
        base = {"user_id": user["_id"], "profile_id": oid}
        total = await database.cases.count_documents(base)
        active = await database.cases.count_documents({**base, "status": "active"})
        pending = await database.cases.count_documents({**base, "status": "pending"})
        closed = await database.cases.count_documents({**base, "status": "closed"})
        clients = await database.clients.count_documents({
            "user_id": user["_id"], "profile_id": oid, "deleted_at": None,
        })
        return {
            "profile": _serialize_profile(profile),
            "statistics": {
                "total_cases": total,
                "active_cases": active,
                "pending_cases": pending,
                "completed_cases": closed,
                "total_clients": clients,
            },
        }

    @router.post("/api/profiles/{profile_id}/invitations", status_code=status.HTTP_201_CREATED)
    async def invite_client(
        profile_id: str,
        body: MembershipCreate,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        oid = _oid(profile_id, "Profile")
        profile = await database.profiles.find_one({
            "_id": oid, "owner_id": user["_id"], "deleted_at": None,
        })
        if not profile:
            raise HTTPException(404, "Profile not found")
        case_ids = []
        for value in body.case_ids:
            case_oid = _oid(value, "Case")
            case = await database.cases.find_one({
                "_id": case_oid, "user_id": user["_id"], "profile_id": oid,
            })
            if not case:
                raise HTTPException(404, "One or more cases are not in this profile")
            case_ids.append(case_oid)
        now = datetime.now().astimezone()
        token = secrets.token_urlsafe(32)
        doc = {
            "owner_id": user["_id"],
            "profile_id": oid,
            "email": str(body.email).strip().lower(),
            "permission": body.permission,
            "case_ids": case_ids,
            "status": "pending",
            "token": token,
            "created_at": now,
            "updated_at": now,
        }
        result = await database.profile_invitations.insert_one(doc)
        doc["_id"] = result.inserted_id
        return {
            "id": str(doc["_id"]),
            "profile_id": profile_id,
            "email": doc["email"],
            "permission": doc["permission"],
            "case_ids": [str(value) for value in case_ids],
            "status": "pending",
            "acceptance_token": token,
        }

    @router.get("/api/profiles/{profile_id}/members")
    async def list_members(
        profile_id: str,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        oid = _oid(profile_id, "Profile")
        if not await is_profile_owner(database, oid, user):
            raise HTTPException(404, "Profile not found")
        invitations = await database.profile_invitations.find({"profile_id": oid}).to_list(length=None)
        items = []
        for item in invitations:
            if item.get("deleted_at") is not None or item.get("status") not in ("active", "accepted"):
                continue
            if not item.get("user_id"):
                continue
            member = await database.users.find_one({"_id": item["user_id"]})
            if not member:
                continue
            items.append({
                "id": str(item["_id"]),
                "user_id": str(member["_id"]),
                "name": member.get("name", ""),
                "email": member.get("email", item.get("email", "")),
                "case_permission": item.get("case_permission", item.get("permission", "read_only")),
                "client_permission": item.get("client_permission", "no_access"),
                "payment_permission": item.get("payment_permission", "no_access"),
                "role": item.get("role", "member"),
                "status": "active",
            })
        return {"items": items}

    @router.get("/api/profiles/users/search")
    async def search_registered_users(
        q: str,
        profile_id: str,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        oid = _oid(profile_id, "Profile")
        if not await is_profile_owner(database, oid, user):
            raise HTTPException(403, "Only the profile owner can manage team members")
        query = q.strip().casefold()
        if len(query) < 2:
            return {"items": []}
        current_members = await database.profile_invitations.find({"profile_id": oid}).to_list(length=None)
        existing_ids = {
            item.get("user_id")
            for item in current_members
            if item.get("deleted_at") is None and item.get("status") in ("active", "accepted")
        }
        existing_emails = {
            str(item.get("email", "")).strip().casefold()
            for item in current_members
            if item.get("deleted_at") is None
            and item.get("status") in ("active", "accepted")
            and item.get("email")
        }
        users = await database.users.find({
            "_id": {"$ne": user["_id"], "$nin": list(existing_ids)},
            "$or": [
                {"name": {"$regex": re.escape(query), "$options": "i"}},
                {"email": {"$regex": re.escape(query), "$options": "i"}},
            ],
        }).sort("name", ASCENDING).limit(50).to_list(length=50)
        items = []
        for candidate in users:
            name = str(candidate.get("name", "")).strip()
            email = str(candidate.get("email", "")).strip().casefold()
            if email in existing_emails:
                continue
            items.append({"id": str(candidate["_id"]), "name": name, "email": email})
            if len(items) == 10:
                break
        return {"items": items}

    @router.post("/api/profiles/{profile_id}/members", status_code=status.HTTP_201_CREATED)
    async def add_team_member(
        profile_id: str,
        body: TeamMemberCreate,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        oid = _oid(profile_id, "Profile")
        if not await is_profile_owner(database, oid, user):
            raise HTTPException(404, "Profile not found")
        member_oid = _oid(body.user_id, "User")
        member = await database.users.find_one({"_id": member_oid})
        if not member:
            raise HTTPException(404, "Registered user not found")
        if member_oid == user["_id"]:
            raise HTTPException(409, "The profile owner is already a full member")
        if await get_profile_membership(database, oid, member):
            raise HTTPException(409, "This user is already an active member of the profile")
        now = datetime.now(timezone.utc)
        doc = {
            "owner_id": user["_id"],
            "profile_id": oid,
            "user_id": member_oid,
            "email": str(member.get("email", "")).strip().casefold(),
            "case_permission": body.case_permission,
            "client_permission": body.client_permission,
            "payment_permission": body.payment_permission,
            "role": body.role,
            "status": "active",
            "deleted_at": None,
            "created_at": now,
            "updated_at": now,
        }
        result = await database.profile_invitations.insert_one(doc)
        return {
            "id": str(result.inserted_id),
            "user_id": body.user_id,
            "name": member.get("name", ""),
            "email": doc["email"],
            "case_permission": body.case_permission,
            "client_permission": body.client_permission,
            "payment_permission": body.payment_permission,
            "role": body.role,
            "status": "active",
        }

    @router.put("/api/profiles/{profile_id}/members/{membership_id}")
    async def update_membership(
        profile_id: str,
        membership_id: str,
        body: MembershipUpdate,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        poid = _oid(profile_id, "Profile")
        mid = _oid(membership_id, "Membership")
        if not await is_profile_owner(database, poid, user):
            raise HTTPException(403, "Only the profile owner can manage team members")
        doc = await database.profile_invitations.find_one({
            "_id": mid, "owner_id": user["_id"], "profile_id": poid,
        })
        if not doc:
            raise HTTPException(404, "Membership not found")
        case_ids = []
        for value in body.case_ids:
            case_oid = _oid(value, "Case")
            if await database.cases.find_one({
                "_id": case_oid, "user_id": user["_id"], "profile_id": poid,
            }):
                case_ids.append(case_oid)
        await database.profile_invitations.update_one(
            {"_id": mid},
            {"$set": {
                "permission": body.permission,
                "case_ids": case_ids,
                "updated_at": datetime.now().astimezone(),
            }},
        )
        doc["permission"] = body.permission
        doc["case_ids"] = case_ids
        return {
            "id": str(mid),
            "email": doc["email"],
            "permission": body.permission,
            "case_ids": [str(value) for value in case_ids],
            "status": doc["status"],
        }

    @router.put("/api/profiles/{profile_id}/team-members/{membership_id}")
    async def update_team_member(
        profile_id: str,
        membership_id: str,
        body: TeamMemberUpdate,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        poid = _oid(profile_id, "Profile")
        mid = _oid(membership_id, "Membership")
        if not await is_profile_owner(database, poid, user):
            raise HTTPException(403, "Only the profile owner can manage team members")
        entry = await database.profile_invitations.find_one({
            "_id": mid, "owner_id": user["_id"], "profile_id": poid,
            "status": {"$in": ["active", "accepted"]},
        })
        if not entry:
            raise HTTPException(404, "Team member not found")
        updates: dict[str, Any] = {"updated_at": datetime.now().astimezone()}
        if body.case_permission is not None:
            updates["case_permission"] = body.case_permission
        if body.client_permission is not None:
            updates["client_permission"] = body.client_permission
        if body.payment_permission is not None:
            updates["payment_permission"] = body.payment_permission
        if body.role is not None:
            updates["role"] = body.role
        await database.profile_invitations.update_one({"_id": mid}, {"$set": updates})
        return {
            "id": str(mid),
            "case_permission": updates.get("case_permission", entry.get("case_permission", "read_only")),
            "client_permission": updates.get("client_permission", entry.get("client_permission", "no_access")),
            "payment_permission": updates.get("payment_permission", entry.get("payment_permission", "no_access")),
            "role": updates.get("role", entry.get("role", "member")),
        }

    async def _cleanup_member_access(
        database: Any,
        poid: ObjectId,
        membership: dict[str, Any],
    ) -> None:
        if not membership.get("user_id"):
            return
        await database.cases.update_many(
            {"profile_id": poid},
            {"$unset": {
                f"team_access.{membership['user_id']}": "",
                f"payment_access.{membership['user_id']}": "",
            }},
        )
        member_user = await database.users.find_one({"_id": membership["user_id"]})
        if member_user and member_user.get("active_profile_id") == poid:
            replacement = await database.profiles.find_one({
                "owner_id": membership["user_id"], "deleted_at": None,
            })
            if replacement:
                await database.users.update_one(
                    {"_id": membership["user_id"]},
                    {"$set": {"active_profile_id": replacement["_id"]}},
                )

    @router.delete("/api/profiles/{profile_id}/team-members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def remove_team_member(
        profile_id: str,
        membership_id: str,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> None:
        csrf_check(request)
        poid = _oid(profile_id, "Profile")
        mid = _oid(membership_id, "Membership")
        if not await is_profile_owner(database, poid, user):
            raise HTTPException(403, "Only the profile owner can manage team members")
        membership = await database.profile_invitations.find_one({
            "_id": mid, "owner_id": user["_id"], "profile_id": poid,
            "status": {"$in": ["active", "accepted"]},
        })
        if not membership:
            raise HTTPException(404, "Team member not found")
        result = await database.profile_invitations.update_one({"_id": mid}, {"$set": {
            "status": "revoked",
            "deleted_at": datetime.now().astimezone(),
            "updated_at": datetime.now().astimezone(),
        }})
        if not result.matched_count:
            raise HTTPException(404, "Team member not found")
        await _cleanup_member_access(database, poid, membership)

    @router.delete("/api/profiles/{profile_id}/members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def revoke_membership(
        profile_id: str,
        membership_id: str,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> None:
        csrf_check(request)
        poid = _oid(profile_id, "Profile")
        mid = _oid(membership_id, "Membership")
        membership = await database.profile_invitations.find_one(
            {"_id": mid, "owner_id": user["_id"], "profile_id": poid},
        )
        if not membership:
            raise HTTPException(404, "Membership not found")
        await database.profile_invitations.update_one(
            {"_id": mid},
            {"$set": {
                "status": "revoked",
                "deleted_at": datetime.now().astimezone(),
                "updated_at": datetime.now().astimezone(),
            }},
        )
        await _cleanup_member_access(database, poid, membership)

    @router.post("/api/profiles/invitations/{token}/accept")
    async def accept_invitation(
        token: str,
        request: Request,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        csrf_check(request)
        invitation = await database.profile_invitations.find_one({
            "token": token,
            "email": str(user["email"]).strip().lower(),
            "status": "pending",
        })
        if not invitation:
            raise HTTPException(404, "Invitation not found or already used")
        await database.profile_invitations.update_one(
            {"_id": invitation["_id"]},
            {"$set": {
                "status": "accepted",
                "user_id": user["_id"],
                "accepted_at": datetime.now().astimezone(),
            }},
        )
        return {
            "profile_id": str(invitation["profile_id"]),
            "permission": invitation["permission"],
            "case_ids": [str(value) for value in invitation.get("case_ids", [])],
        }

    return router
