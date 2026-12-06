"""Multi-profile workspaces and client profile memberships."""

import secrets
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
    email: EmailStr
    permission: str = Field(pattern=r"^(read_only|read_write)$")
    case_ids: list[str] = Field(default_factory=list)


class MembershipUpdate(RequestModel):
    permission: str = Field(pattern=r"^(read_only|read_write)$")
    case_ids: list[str] = Field(default_factory=list)


def _oid(value: str, label: str) -> ObjectId:
    try:
        return ObjectId(value)
    except Exception:
        raise HTTPException(404, f"{label} not found") from None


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
        profile = await database.profiles.find_one({
            "_id": profile_id if isinstance(profile_id, ObjectId) else _oid(str(profile_id), "Profile"),
            "owner_id": user["_id"],
            "deleted_at": None,
        })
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
        profiles = await database.profiles.find({
            "owner_id": user["_id"],
            "deleted_at": None,
        }).sort("created_at", ASCENDING).to_list(length=None)
        active_id = user.get("active_profile_id") or default_profile["_id"]
        items = []
        for profile in profiles:
            item = _serialize_profile(profile)
            item["is_active"] = profile["_id"] == active_id
            item["total_cases"] = await database.cases.count_documents({
                "user_id": user["_id"], "profile_id": profile["_id"],
            })
            item["active_cases"] = await database.cases.count_documents({
                "user_id": user["_id"], "profile_id": profile["_id"],
                "status": "active",
            })
            item["total_clients"] = await database.clients.count_documents({
                "user_id": user["_id"], "profile_id": profile["_id"],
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
        profiles = await database.profiles.find({
            "owner_id": user["_id"],
            "deleted_at": None,
        }).sort("created_at", ASCENDING).to_list(length=None)
        items = []
        for profile in profiles:
            profile_id = profile["_id"]
            clients = await database.clients.find({
                "user_id": user["_id"],
                "profile_id": profile_id,
                "deleted_at": None,
            }).to_list(length=None)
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
            "_id": oid, "owner_id": user["_id"], "deleted_at": None,
        })
        if not doc:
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
        if not await database.profiles.find_one({
            "_id": oid, "owner_id": user["_id"], "deleted_at": None,
        }):
            raise HTTPException(404, "Profile not found")
        invitations = await database.profile_invitations.find({
            "owner_id": user["_id"], "profile_id": oid,
        }).to_list(length=None)
        items = [{
            "id": str(item["_id"]),
            "email": item["email"],
            "permission": item["permission"],
            "case_ids": [str(value) for value in item.get("case_ids", [])],
            "status": item["status"],
        } for item in invitations]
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
        result = await database.profile_invitations.update_one(
            {"_id": mid, "owner_id": user["_id"], "profile_id": poid},
            {"$set": {"status": "revoked", "updated_at": datetime.now().astimezone()}},
        )
        if not result.matched_count:
            raise HTTPException(404, "Membership not found")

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
