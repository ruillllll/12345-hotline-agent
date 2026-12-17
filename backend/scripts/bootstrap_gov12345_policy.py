"""初始化两个独立的本地政策账号，口令仅在创建时输出一次。"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import urlsplit

from app.auth import AuthService
from app.config import get_settings
from app.gov12345.access import AccessGrant, AccessScope, Action, DataClass, Role, ScopeCode, allows
from app.gov12345.models import PolicyLevel
from app.gov12345.policy_facts import PolicyQuery
from app.gov12345.workbench import PRINCIPALS
from app.storage.mongodb import MongoDB
from app.storage.store import DataStore, build_store
from pydantic import TypeAdapter

_MARKER = "gov12345-policy-bootstrap-v1"
_ACCOUNTS = (("policy_admin", Role.ADMINISTRATOR), ("policy_reviewer", Role.TEAM_LEAD))


def _assignment(scope: AccessScope, matter: str, levels: set[PolicyLevel], role: Role) -> dict:
    labels = frozenset({DataClass.PUBLIC_POLICY, DataClass.TICKET_CONTENT})
    grant = AccessGrant(role=role, scope=scope, data_classes=labels)
    grants = (grant,) if role == Role.OPERATOR else (
        grant, AccessGrant(role=Role.OPERATOR, scope=scope, data_classes=labels),
    )
    query = PolicyQuery(scope=scope, matter_code=matter, allowed_levels=levels, grants=grants)
    row = query.model_dump(mode="json", exclude={"as_of"})
    row["allowed_levels"] = sorted(row["allowed_levels"])
    for record in row["grants"]:
        record["data_classes"] = sorted(record["data_classes"])
    return row


def _same_assignment(stored: object, expected: dict) -> bool:
    try:
        if not isinstance(stored, dict) or set(stored) - {"scope", "matter_code", "allowed_levels", "grants"}:
            return False
        return PolicyQuery.model_validate(stored) == PolicyQuery.model_validate(expected)
    except (TypeError, ValueError):
        return False


def _legacy_operator(principal: dict | None) -> bool:
    if principal is None or not isinstance(principal.get("assignments"), dict):
        return False
    labels = frozenset({DataClass.PUBLIC_POLICY, DataClass.TICKET_CONTENT})
    for value in principal["assignments"].values():
        try:
            query = PolicyQuery.model_validate(value)
        except (ValueError, TypeError):
            continue
        if allows(tuple(grant for grant in query.grants if grant.role == Role.OPERATOR),
                  Action.EDIT_DRAFT, query.scope, labels):
            return True
    return False


async def bootstrap(
    store: DataStore, assignment_id: str, scope: AccessScope, matter: str, levels: set[PolicyLevel],
    *, grant_operator: bool = False, on_created: Callable[[str, str], None] | None = None,
) -> dict[str, str]:
    """全部对象预检后逐项 insert/CAS，重复运行保留已创建账号与口令。"""
    assignment_id = TypeAdapter(ScopeCode).validate_python(assignment_id)
    roles = list(_ACCOUNTS)
    if grant_operator:
        roles.append(("hotline_operator", Role.OPERATOR))
    plans = []
    for username, role in roles:
        assignment = _assignment(scope, matter, levels, role)
        user = await store.get("users", username)
        principal = await store.get(PRINCIPALS, username)
        if username == "hotline_operator":
            valid_role = bool(user) and (
                user.get("role") == "gov12345" or user.get("role") == "student" and _legacy_operator(principal)
            )
            if not user or user.get("_id") != username or user.get("username") != username or not valid_role:
                raise ValueError("hotline_operator 账号不存在或类型不匹配")
        elif user is not None and (
            user.get("bootstrap_source") != _MARKER or user.get("username") != username
            or user.get("role") != "gov12345" or not user.get("password_hash")
        ):
            raise ValueError(f"{username} 账号已存在，拒绝覆盖")
        if principal is not None and not isinstance(principal.get("assignments"), dict):
            raise ValueError(f"{username} 授权结构无效")
        if username != "hotline_operator" and principal is not None and principal.get("bootstrap_source") != _MARKER:
            raise ValueError(f"{username} 授权记录已存在，拒绝覆盖")
        assignments = principal["assignments"] if principal else {}
        if assignment_id in assignments and not _same_assignment(assignments[assignment_id], assignment):
            raise ValueError(f"{username} 的同名授权范围或角色不匹配")
        # 各账号的该初始化范围固定，添加其他范围须走独立的授权流程。
        expected_scope = {"scope": scope.model_dump(), "matter_code": matter, "allowed_levels": sorted(levels)}
        if username != "hotline_operator":
            for record in (user, principal):
                if record is not None and record.get("bootstrap_scope") != expected_scope:
                    raise ValueError(f"{username} 的初始化范围不匹配")
        plans.append((username, user, principal, assignment, expected_scope))

    credentials = {}
    for username, user, principal, assignment, expected_scope in plans:
        if user is None:
            password = secrets.token_urlsafe(24)
            user = {
                "_id": username, "username": username, "name": "政策上传员" if username == "policy_admin" else "政策审核员",
                "role": "gov12345", "dept_id": scope.department_id,
                "password_hash": AuthService.hash_password(password), "created_at": datetime.now(timezone.utc).isoformat(),
                "bootstrap_source": _MARKER, "bootstrap_scope": expected_scope,
            }
            if not await store.insert_once("users", user):
                raise ValueError(f"{username} 被并发创建，请重跑核验")
            credentials[username] = password
            if on_created is not None:
                on_created(username, password)
        assignments = dict(principal["assignments"]) if principal else {}
        if assignment_id in assignments:
            continue
        assignments[assignment_id] = assignment
        document = {**(principal or {"_id": username}), "assignments": assignments}
        if username != "hotline_operator":
            document.update(bootstrap_source=_MARKER, bootstrap_scope=expected_scope)
        if principal is None:
            written = await store.insert_once(PRINCIPALS, document)
        else:
            written = await store.compare_and_replace(PRINCIPALS, document, {"assignments": principal["assignments"]})
        if not written:
            raise ValueError(f"{username} 授权被并发修改，请重跑核验")
    return credentials


async def _mongo_bootstrap(args) -> dict[str, str]:
    settings = get_settings()
    if not settings.gov12345_mode or settings.storage_mode != "mongo":
        raise ValueError("须启用 GOV12345_MODE=true 且 STORAGE_MODE=mongo")
    try:
        uri = urlsplit(settings.mongodb_uri)
        if uri.scheme != "mongodb" or uri.hostname not in {"localhost", "127.0.0.1", "::1", "mongodb"}:
            raise ValueError("本地初始化仅支持回环或 Compose mongodb 地址")
    except ValueError:
        raise ValueError("本地初始化仅支持回环或 Compose mongodb 地址") from None
    mongo = MongoDB(settings)
    try:
        await mongo.connect()
        return await bootstrap(
            build_store(mongo), args.assignment_id,
            AccessScope(region_code=args.region, business_line=args.business_line, department_id=args.department),
            args.matter, set(args.level), grant_operator=args.grant_operator,
            on_created=lambda username, password: print(json.dumps(
                {"username": username, "password": password}, ensure_ascii=False,
            ), flush=True),
        )
    finally:
        await mongo.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assignment-id", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--business-line", required=True)
    parser.add_argument("--department", required=True)
    parser.add_argument("--matter", required=True)
    parser.add_argument("--level", required=True, action="append",
                        choices=("national", "province", "city", "county", "street"))
    parser.add_argument("--grant-operator", action="store_true")
    args = parser.parse_args()
    try:
        credentials = asyncio.run(_mongo_bootstrap(args))
    except (ValueError, TypeError) as exc:
        parser.exit(2, f"初始化失败。{exc}\n")
    print(f"政策账号与授权已核对。本次创建 {len(credentials)} 个账号，口令已逐项输出，请妥善保存。")


if __name__ == "__main__":
    main()
