"""Multi-profile workspaces and client profile memberships."""

from datetime import datetime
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
    email: EmailStr | None = None
    user_id: str | None = None
    case_permission: str = Field(default="read_only", pattern=r"^(no_access|read_only|read_write)$")
    client_permission: str = Field(default="read_only", pattern=r"^(no_access|read_only|read_write)$")
    payment_permission: str = Field(default="no_access", pattern=r"^(no_access|read_only|read_write)$")
    role: str = Field(default="member", pattern=r"^(member|administrator)$")


class MembershipUpdate(RequestModel):
    case_permission: str = Field(pattern=r"^(no_access|read_only|read_write)$")
    client_permission: str = Field(pattern=r"^(no_access|read_only|read_write)$")
    payment_permission: str = Field(pattern=r"^(no_access|read_only|read_write)$")
    role: str = Field(default="member", pattern=r"^(member|administrator)$")


def _oid(value: str, label: str) -> ObjectId:
    try:
        return ObjectId(value)
    except Exception:
        raise HTTPException(404, f"{label} not found") from None


def permission_level(permission: str | None) -> int:
    return {
        "no_access": 0,
        "read_only": 1,
        "read_write": 2,
    }.get(permission or "no_access", 0)


async def get_profile_membership(
    database: Any,
    profile_id: ObjectId,
    user: dict[str, Any],
) -> dict[str, Any] | None:
    memberships = await database.profile_invitations.find({
        "profile_id": profile_id,
    }).to_list(length=None)
    email = str(user.get("email", "")).strip().lower()
    for membership in memberships:
        if membership.get("deleted_at") is not None:
            continue
        if membership.get("status") not in ("active", "accepted"):
            continue
        if membership.get("user_id") == user["_id"]:
            return membership
        if str(membership.get("email", "")).strip().lower() == email:
            return membership
    return None


async def is_profile_owner(
    database: Any,
    profile_id: ObjectId,
    user: dict[str, Any],
) -> bool:
    profile = await database.profiles.find_one({
        "_id": profile_id,
        "owner_id": user["_id"],
        "deleted_at": None,
    })
    return profile is not None


async def can_manage_profile(
    database: Any,
    profile_id: ObjectId,
    user: dict[str, Any],
) -> bool:
    if await is_profile_owner(database, profile_id, user):
        return True
    membership = await get_profile_membership(database, profile_id, user)
    return bool(membership and membership.get("role") == "administrator")


async def can_read_profile_resource(
    database: Any,
    profile_id: ObjectId,
    user: dict[str, Any],
    resource: str,
) -> bool:
    if await is_profile_owner(database, profile_id, user):
        return True
    membership = await get_profile_membership(database, profile_id, user)
    if not membership:
        return False
    key = f"{resource}_permission"
    return permission_level(membership.get(key)) >= 1


async def can_write_profile_resource(
    database: Any,
    profile_id: ObjectId,
    user: dict[str, Any],
    resource: str,
) -> bool:
    if await is_profile_owner(database, profile_id, user):
        return True
    membership = await get_profile_membership(database, profile_id, user)
    if not membership:
        return False
    key = f"{resource}_permission"
    return permission_level(membership.get(key)) >= 2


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
            or await get_profile_membership(database, oid, user)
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
        memberships = await database.profile_invitations.find({}).to_list(length=None)
        membership_profile_ids = set()
        email = str(user.get("email", "")).strip().lower()
        for membership in memberships:
            if membership.get("deleted_at") is not None:
                continue
            if membership.get("status") not in ("active", "accepted"):
                continue
            if membership.get("user_id") == user["_id"] or str(membership.get("email", "")).strip().lower() == email:
                membership_profile_ids.add(membership["profile_id"])
        all_profiles = await database.profiles.find({"deleted_at": None}).to_list(length=None)
        shared_profiles = [
            item for item in all_profiles
            if item["_id"] in membership_profile_ids
        ]
        profiles = owned_profiles + [item for item in shared_profiles if item["_id"] not in {p["_id"] for p in owned_profiles}]
        active_id = user.get("active_profile_id") or default_profile["_id"]
        items = []
        for profile in profiles:
            item = _serialize_profile(profile)
            item["is_active"] = profile["_id"] == active_id
            item["total_cases"] = await database.cases.count_documents({
                "profile_id": profile["_id"],
            })
            item["active_cases"] = await database.cases.count_documents({
                "profile_id": profile["_id"],
                "status": "active",
            })
            item["total_clients"] = await database.clients.count_documents({
                "profile_id": profile["_id"],
                "deleted_at": None,
            })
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
        memberships = await database.profile_invitations.find({}).to_list(length=None)
        shared_ids = set()
        email = str(user.get("email", "")).strip().lower()
        for membership in memberships:
            if membership.get("deleted_at") is not None or membership.get("status") not in ("active", "accepted"):
                continue
            if membership.get("user_id") == user["_id"] or str(membership.get("email", "")).strip().lower() == email:
                shared_ids.add(membership["profile_id"])
        all_profile_docs = await database.profiles.find({"deleted_at": None}).to_list(length=None)
        profiles = owned_profiles + [
            item for item in all_profile_docs
            if item["_id"] in shared_ids and item["_id"] not in {owned["_id"] for owned in owned_profiles}
        ]
        items = []
        for profile in profiles:
            profile_id = profile["_id"]
            clients = await database.clients.find({
                "profile_id": profile_id,
                "deleted_at": None,
            }).to_list(length=None)
            invitations = await database.profile_invitations.find({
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
                "total_cases": await database.cases.count_documents({
                    "user_id": user["_id"],
                    "profile_id": profile_id,
                }),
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
            and not await get_profile_membership(database, oid, user)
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
            "_id": oid, "deleted_at": None,
        })
        if not doc or (
            doc.get("owner_id") != user["_id"]
            and not await get_profile_membership(database, oid, user)
        ):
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
            "_id": oid, "owner_id": user["_id"], "deleted_at": None,
        })
        if not doc:
            raise HTTPException(404, "Profile not found")
        await database.users.update_one(
            {"_id": user["_id"]}, {"$set": {"active_profile_id": oid}},
        )
        user["active_profile_id"] = oid
        item = _serialize_profile(doc)
        item["is_active"] = True
        return item

    @router.get("/api/profiles/users/search")
    async def search_registered_users(
        q: str,
        profile_id: str,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        oid = _oid(profile_id, "Profile")
        if not await can_manage_profile(database, oid, user):
            raise HTTPException(403, "Only the profile owner or an authorized administrator can search users")
        search = q.strip().lower()
        if len(search) < 2:
            return {"items": []}
        users = await database.users.find({}).to_list(length=30)
        items = []
        for candidate in users:
            name = str(candidate.get("name", "")).strip()
            email = str(candidate.get("email", "")).strip().lower()
            if candidate["_id"] == user["_id"]:
                continue
            if search in name.lower() or search in email:
                items.append({
                    "id": str(candidate["_id"]),
                    "name": name,
                    "email": email,
                })
            if len(items) >= 10:
                break
        return {"items": items}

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
            "_id": oid, "deleted_at": None,
        })
        if not profile or (
            profile.get("owner_id") != user["_id"]
            and not await get_profile_membership(database, oid, user)
        ):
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
            if not await can_manage_profile(database, oid, user):
                raise HTTPException(404, "Profile not found")
        if body.user_id:
            member_oid = _oid(body.user_id, "User")
            member = await database.users.find_one({"_id": member_oid})
        elif body.email:
            member = await database.users.find_one({"email": str(body.email).strip().lower()})
        else:
            raise HTTPException(400, "A registered user ID or email is required")
        if not member:
            raise HTTPException(404, "Registered user not found")
        if member["_id"] == user["_id"]:
            raise HTTPException(409, "The profile owner is already a full member")
        existing = await get_profile_membership(database, oid, member)
        if existing:
            raise HTTPException(409, "This user is already an active member of the profile")
        now = datetime.now().astimezone()
        doc = {
            "owner_id": user["_id"],
            "profile_id": oid,
            "user_id": member["_id"],
            "email": str(member.get("email", "")).strip().lower(),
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
        doc["_id"] = result.inserted_id
        return {
            "id": str(doc["_id"]),
            "profile_id": profile_id,
            "user_id": str(member["_id"]),
            "name": member.get("name", ""),
            "email": doc["email"],
            "case_permission": doc["case_permission"],
            "client_permission": doc["client_permission"],
            "payment_permission": doc["payment_permission"],
            "role": doc["role"],
            "status": "active",
        }

    @router.get("/api/profiles/{profile_id}/members")
    async def list_members(
        profile_id: str,
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> dict[str, Any]:
        oid = _oid(profile_id, "Profile")
        if not await can_manage_profile(database, oid, user):
            raise HTTPException(404, "Profile not found")
        invitations = await database.profile_invitations.find({
            "profile_id": oid,
        }).to_list(length=None)
        items = []
        for item in invitations:
            if item.get("deleted_at") is not None:
                continue
            status_value = item.get("status", "active")
            if status_value in ("revoked", "pending"):
                continue
            member = await database.users.find_one({"_id": item["user_id"]}) if item.get("user_id") else None
            items.append({
                "id": str(item["_id"]),
                "user_id": str(item["user_id"]) if item.get("user_id") else None,
                "name": member.get("name", "") if member else "",
                "email": item.get("email", ""),
                "case_permission": item.get("case_permission", item.get("permission", "read_only")),
                "client_permission": item.get("client_permission", "read_only"),
                "payment_permission": item.get("payment_permission", "no_access"),
                "role": item.get("role", "member"),
                "status": "active",
            })
        return {"items": items}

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
        if not await can_manage_profile(database, poid, user):
            raise HTTPException(403, "Only the profile owner or an authorized administrator can modify members")
        doc = await database.profile_invitations.find_one({
            "_id": mid, "profile_id": poid,
        })
        if not doc:
            raise HTTPException(404, "Membership not found")
        await database.profile_invitations.update_one(
            {"_id": mid},
            {"$set": {
                "case_permission": body.case_permission,
                "client_permission": body.client_permission,
                "payment_permission": body.payment_permission,
                "role": body.role,
                "status": "active",
                "updated_at": datetime.now().astimezone(),
            }},
        )
        return {
            "id": str(mid),
            "user_id": str(doc["user_id"]) if doc.get("user_id") else None,
            "email": doc.get("email", ""),
            "case_permission": body.case_permission,
            "client_permission": body.client_permission,
            "payment_permission": body.payment_permission,
            "role": body.role,
            "status": "active",
        }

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
        if not await can_manage_profile(database, poid, user):
            raise HTTPException(403, "Only the profile owner or an authorized administrator can remove members")
        result = await database.profile_invitations.update_one(
            {"_id": mid, "profile_id": poid},
            {"$set": {"status": "revoked", "deleted_at": datetime.now().astimezone(), "updated_at": datetime.now().astimezone()}},
        )
        if not result.matched_count:
            raise HTTPException(404, "Membership not found")

    return router
