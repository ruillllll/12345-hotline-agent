import pytest

from app.auth import AuthService
from app.gov12345.access import AccessScope, Action, DataClass, Role, allows
from app.gov12345.policy_facts import PolicyQuery
from app.gov12345.workbench import PRINCIPALS
from app.storage.store import MemoryStore
from scripts.bootstrap_gov12345_policy import bootstrap


@pytest.fixture
def scope():
    return AccessScope(region_code="demo-region", business_line="housing", department_id="unit-a")


async def test_bootstrap_separate_accounts_idempotent_and_hash_only(scope):
    store = MemoryStore()
    credentials = await bootstrap(store, "policy-a", scope, "repair", {"city", "county"})
    assert set(credentials) == {"policy_admin", "policy_reviewer"}
    for username, password in credentials.items():
        user = await store.get("users", username)
        assert user["role"] == "gov12345"
        assert password not in str(user)
        assert AuthService.verify_password(password, user["password_hash"])
    admin = await store.get(PRINCIPALS, "policy_admin")
    reviewer = await store.get(PRINCIPALS, "policy_reviewer")
    assert admin["assignments"]["policy-a"]["grants"][0]["role"] == Role.ADMINISTRATOR
    assert reviewer["assignments"]["policy-a"]["grants"][0]["role"] == Role.TEAM_LEAD
    admin_query = PolicyQuery.model_validate(admin["assignments"]["policy-a"])
    reviewer_query = PolicyQuery.model_validate(reviewer["assignments"]["policy-a"])
    labels = frozenset({DataClass.PUBLIC_POLICY})
    assert allows(admin_query.grants, Action.CONFIGURE, scope, labels)
    assert not allows(admin_query.grants, Action.REVIEW_DRAFT, scope, labels)
    assert allows(reviewer_query.grants, Action.REVIEW_DRAFT, scope, labels)
    assert not allows(reviewer_query.grants, Action.CONFIGURE, scope, labels)
    assert await bootstrap(store, "policy-a", scope, "repair", {"city", "county"}) == {}


async def test_bootstrap_rejects_account_collision_without_partial_writes(scope):
    store = MemoryStore()
    await store.upsert("users", {"_id": "policy_reviewer", "username": "policy_reviewer", "password_hash": "existing"})
    with pytest.raises(ValueError, match="账号已存在"):
        await bootstrap(store, "policy-a", scope, "repair", {"city"})
    assert await store.get("users", "policy_admin") is None
    assert await store.get(PRINCIPALS, "policy_admin") is None


async def test_bootstrap_preserves_unrelated_assignments_and_refuses_scope_change(scope):
    store = MemoryStore()
    await bootstrap(store, "policy-a", scope, "repair", {"city"})
    principal = await store.get(PRINCIPALS, "policy_admin")
    principal["assignments"]["unrelated"] = {"opaque": "keep"}
    await store.upsert(PRINCIPALS, principal)
    await store.upsert("users", {"_id": "hotline_operator", "username": "hotline_operator", "role": "gov12345"})
    await store.upsert(PRINCIPALS, {"_id": "hotline_operator", "assignments": {"unrelated": {"opaque": "keep"}}})
    assert await bootstrap(store, "policy-a", scope, "repair", {"city"}, grant_operator=True) == {}
    operator = await store.get(PRINCIPALS, "hotline_operator")
    assert operator["assignments"]["unrelated"] == {"opaque": "keep"}
    assert operator["assignments"]["policy-a"]["grants"][0]["role"] == Role.OPERATOR
    assert (await store.get(PRINCIPALS, "policy_admin"))["assignments"]["unrelated"] == {"opaque": "keep"}
    with pytest.raises(ValueError, match="范围"):
        await bootstrap(store, "policy-a", scope.model_copy(update={"region_code": "other"}), "repair", {"city"})


async def test_bootstrap_operator_scope_collision_is_preflighted(scope):
    store = MemoryStore()
    await store.upsert("users", {"_id": "hotline_operator", "username": "hotline_operator", "role": "gov12345"})
    await store.upsert(PRINCIPALS, {"_id": "hotline_operator", "assignments": {"policy-a": {"scope": "foreign"}}})
    with pytest.raises(ValueError, match="范围"):
        await bootstrap(store, "policy-a", scope, "repair", {"city"}, grant_operator=True)
    assert await store.get("users", "policy_admin") is None


async def test_legacy_student_operator_requires_existing_valid_gov_assignment(scope):
    store = MemoryStore()
    user = {"_id": "hotline_operator", "username": "hotline_operator", "role": "student"}
    await store.upsert("users", user)
    with pytest.raises(ValueError, match="类型"):
        await bootstrap(store, "policy-a", scope, "repair", {"city"}, grant_operator=True)
    from app.gov12345.access import AccessGrant

    assignment = PolicyQuery(
        scope=scope, matter_code="repair", allowed_levels={"city"},
        grants=(AccessGrant(role=Role.OPERATOR, scope=scope,
                            data_classes={DataClass.PUBLIC_POLICY, DataClass.TICKET_CONTENT}),),
    ).model_dump(mode="json", exclude={"as_of"})
    await store.upsert(PRINCIPALS, {"_id": "hotline_operator", "assignments": {"local-startup": assignment}})
    credentials = await bootstrap(store, "policy-a", scope, "repair", {"city"}, grant_operator=True)
    assert set(credentials) == {"policy_admin", "policy_reviewer"}
    assert await store.get("users", "hotline_operator") == user
    principal = await store.get(PRINCIPALS, "hotline_operator")
    assert principal["assignments"]["local-startup"] == assignment
    assert "policy-a" in principal["assignments"]
