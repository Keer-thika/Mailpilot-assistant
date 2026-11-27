"""Memberships: invite-only sign-in, roles, admin actions, session invalidation, data removal."""
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api.deps import get_checkpointer
from app.core.config import get_settings
from app.db.models import AnalysisRecord, Draft, Member, OAuthToken, Task
from app.db.session import get_db
from app.main import create_app
from app.services import members as svc
from tests.gmail.test_auth import make_creds

ADMIN, ALICE, BOB = "admin@example.com", "alice@gmail.com", "bob@gmail.com"


@pytest.fixture
def world(db):
    """One app + one DB; `login(email)` returns a TestClient holding that account's real session cookie."""
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_checkpointer] = lambda: MemorySaver()
    db.add(Member(email=ADMIN, role="admin", status="active"))
    db.commit()

    def login(email):
        from urllib.parse import parse_qs, urlparse

        c = TestClient(app, follow_redirects=False)
        state = parse_qs(urlparse(c.get("/auth/login").headers["location"]).query)["state"][0]
        flow = MagicMock()
        flow.credentials = make_creds()
        gmail = MagicMock()
        gmail.get_profile_email.return_value = email
        with patch("app.gmail.auth.build_flow", return_value=flow), patch(
            "app.gmail.client.GmailClient.from_credentials", return_value=gmail
        ), patch("app.gmail.auth._revoke_at_google") as revoke:
            c.callback = c.get(f"/auth/callback?state={state}&code=abc")
        c.revoke = revoke
        return c

    return app, login


def seed_data(db, email):
    db.add(OAuthToken(user_email=email, encrypted_credentials="x"))
    db.add(Task(user_email=email, message_id="m1", kind="action", description="d"))
    db.add(Draft(user_email=email, message_id="m1", thread_id="t", run_id=f"run-{email}", to_addr="a@b.c", subject="s", body="b"))
    db.commit()


# ---- sign-in is invite-only -------------------------------------------------------------------------

def test_uninvited_account_is_refused_and_nothing_is_stored(world, db):
    _, login = world
    c = login("stranger@gmail.com")
    assert c.callback.status_code in (302, 307)
    assert "auth_error=not_invited" in c.callback.headers["location"]
    assert db.get(OAuthToken, "stranger@gmail.com") is None  # no usable Gmail credentials saved
    c.revoke.assert_called_once()  # the Google grant is revoked too
    assert c.get("/auth/status").json()["authenticated"] is False
    assert c.get("/dashboard/stats").status_code == 401


def test_invited_account_signs_in_and_becomes_active(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="invited"))
    db.commit()
    c = login(ALICE)
    assert "auth_error" not in c.callback.headers["location"]
    assert db.get(OAuthToken, ALICE) is not None
    assert db.get(Member, ALICE).status == "active"
    assert c.get("/auth/status").json() == {"authenticated": True, "email": ALICE, "role": "member", "theme": "system"}
    assert c.get("/dashboard/stats").status_code == 200


def test_deactivated_account_cannot_sign_in(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="deactivated"))
    db.commit()
    c = login(ALICE)
    assert "auth_error=deactivated" in c.callback.headers["location"]
    assert db.get(OAuthToken, ALICE) is None


def test_domain_rule_is_configurable(world, monkeypatch):
    _, login = world
    monkeypatch.setenv("ALLOWED_EMAIL_DOMAINS", "example.com")
    get_settings.cache_clear()
    try:
        admin = login(ADMIN)
        r = admin.post("/admin/members", json={"email": "x@gmail.com"})
        assert r.status_code == 422 and "example.com" in r.json()["detail"]
        assert admin.post("/admin/members", json={"email": "x@example.com"}).status_code == 201
    finally:
        monkeypatch.delenv("ALLOWED_EMAIL_DOMAINS")
        get_settings.cache_clear()


# ---- authorization ----------------------------------------------------------------------------------

def test_admin_routes_require_login_and_admin_role(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="active"))
    db.commit()
    anon = TestClient(world[0])
    member = login(ALICE)
    for c, expected in ((anon, 401), (member, 403)):
        assert c.get("/admin/members").status_code == expected
        assert c.post("/admin/members", json={"email": BOB}).status_code == expected
        assert c.post(f"/admin/members/{ADMIN}/deactivate").status_code == expected
        assert c.post(f"/admin/members/{ADMIN}/reactivate").status_code == expected
        assert c.delete(f"/admin/members/{ADMIN}").status_code == expected
    assert db.get(Member, ADMIN).status == "active"


def test_admin_invite_list_deactivate_reactivate_remove(world, db):
    _, login = world
    admin = login(ADMIN)
    r = admin.post("/admin/members", json={"email": "  Bob@Gmail.com ", "role": "member"})
    assert r.status_code == 201 and r.json()["email"] == BOB and r.json()["status"] == "invited"
    assert admin.post("/admin/members", json={"email": BOB}).status_code == 409
    assert admin.post("/admin/members", json={"email": "not-an-email"}).status_code == 422
    rows = {m["email"]: m for m in admin.get("/admin/members").json()}
    assert rows[ADMIN]["is_you"] and rows[ADMIN]["role"] == "admin" and rows[BOB]["invited_by"] == ADMIN
    assert admin.post(f"/admin/members/{BOB}/deactivate").json()["status"] == "deactivated"
    assert admin.post(f"/admin/members/{BOB}/reactivate").json()["status"] == "invited"
    assert admin.delete(f"/admin/members/{BOB}").status_code == 200
    assert db.get(Member, BOB) is None
    assert admin.delete(f"/admin/members/{BOB}").status_code == 404


def test_admin_changes_roles_and_it_applies_immediately(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="invited"))
    db.commit()
    alice, admin = login(ALICE), login(ADMIN)
    assert alice.get("/admin/members").status_code == 403
    r = admin.patch(f"/admin/members/{ALICE}/role", json={"role": "admin"})
    assert r.status_code == 200 and r.json()["role"] == "admin"
    assert alice.get("/admin/members").status_code == 200  # same session, new rights at once
    assert admin.patch(f"/admin/members/{ALICE}/role", json={"role": "member"}).json()["role"] == "member"
    assert alice.get("/admin/members").status_code == 403
    assert admin.patch(f"/admin/members/{ALICE}/role", json={"role": "owner"}).status_code == 422
    assert admin.patch("/admin/members/ghost@gmail.com/role", json={"role": "admin"}).status_code == 404


def test_role_change_is_admin_only_and_not_for_yourself(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="invited"))
    db.commit()
    alice = login(ALICE)
    assert alice.patch(f"/admin/members/{ADMIN}/role", json={"role": "member"}).status_code == 403
    assert alice.patch(f"/admin/members/{ALICE}/role", json={"role": "admin"}).status_code == 403  # no self-promotion
    assert TestClient(world[0]).patch(f"/admin/members/{ALICE}/role", json={"role": "admin"}).status_code == 401
    assert login(ADMIN).patch(f"/admin/members/{ADMIN}/role", json={"role": "member"}).status_code == 400
    assert db.get(Member, ADMIN).role == "admin" and db.get(Member, ALICE).role == "member"


def test_admin_cannot_deactivate_or_remove_self(world, db):
    admin = world[1](ADMIN)
    assert admin.post(f"/admin/members/{ADMIN}/deactivate").status_code == 400
    assert admin.delete(f"/admin/members/{ADMIN}").status_code == 400
    assert db.get(Member, ADMIN).status == "active"


def test_can_invite_a_second_admin(world, db):
    _, login = world
    admin = login(ADMIN)
    admin.post("/admin/members", json={"email": ALICE, "role": "admin"})
    alice = login(ALICE)
    assert alice.get("/admin/members").status_code == 200


# ---- sessions, isolation, removal ------------------------------------------------------------------

def test_deactivation_kills_existing_sessions_immediately(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="invited"))
    db.commit()
    alice, admin = login(ALICE), login(ADMIN)
    assert alice.get("/dashboard/stats").status_code == 200
    admin.post(f"/admin/members/{ALICE}/deactivate")
    r = alice.get("/dashboard/stats")
    assert r.status_code == 401 and "admin" in r.json()["detail"]
    assert alice.get("/auth/status").json()["authenticated"] is False
    # reactivation does not resurrect the old cookie
    admin.post(f"/admin/members/{ALICE}/reactivate")
    assert alice.get("/dashboard/stats").status_code == 401


def test_members_only_see_their_own_data(world, db):
    _, login = world
    db.add_all([Member(email=ALICE, status="invited"), Member(email=BOB, status="invited")])
    db.add(Task(user_email=ALICE, message_id="m1", kind="deadline", description="alice task", due="2999-01-01"))
    db.add(Task(user_email=BOB, message_id="m2", kind="deadline", description="bob task", due="2999-01-01"))
    db.commit()
    alice = login(ALICE)
    texts = [t["description"] for t in alice.get("/tasks?status=open").json()]
    assert texts == ["alice task"]


def test_admin_has_no_route_to_members_email_data(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="invited"))
    db.add(AnalysisRecord(
        user_email=ALICE, message_id="m1", thread_id="t", sender="s", subject="secret subject",
        received_at=__import__("datetime").datetime.now(), category="normal", intent="info", confidence=0.9,
    ))
    db.commit()
    admin = login(ADMIN)
    assert admin.get("/dashboard/emails").json() == []  # admin sees only their own (empty) data
    assert "secret subject" not in admin.get("/admin/members").text


def test_remove_deletes_member_gmail_authorization_and_data_only_for_them(world, db):
    _, login = world
    db.add_all([Member(email=ALICE, status="active"), Member(email=BOB, status="active")])
    db.commit()
    seed_data(db, ALICE)
    seed_data(db, BOB)
    admin = login(ADMIN)
    assert admin.delete(f"/admin/members/{ALICE}").status_code == 200
    assert db.get(OAuthToken, ALICE) is None
    assert db.query(Task).filter_by(user_email=ALICE).count() == 0
    assert db.query(Draft).filter_by(user_email=ALICE).count() == 0
    assert db.get(OAuthToken, BOB) is not None and db.query(Task).filter_by(user_email=BOB).count() == 1


def test_removed_member_session_stops_working(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="invited"))
    db.commit()
    alice, admin = login(ALICE), login(ADMIN)
    admin.delete(f"/admin/members/{ALICE}")
    assert alice.get("/dashboard/stats").status_code == 401
    assert login(ALICE).callback.headers["location"].endswith("auth_error=not_invited")


# ---- personal settings ------------------------------------------------------------------------------

def test_theme_is_saved_per_user_and_validated(world, db):
    _, login = world
    db.add(Member(email=ALICE, status="invited"))
    db.commit()
    alice = login(ALICE)
    s = alice.get("/settings").json()
    assert s == {"email": ALICE, "role": "member", "theme": "system", "gmail_connected": True, "can_send": False}
    assert alice.patch("/settings", json={"theme": "dark"}).json()["theme"] == "dark"
    assert alice.patch("/settings", json={"theme": "neon"}).status_code == 422
    # "across devices": a brand-new session (another device) gets the saved theme
    assert login(ALICE).get("/auth/status").json()["theme"] == "dark"
    assert login(ADMIN).get("/settings").json()["theme"] == "system"  # other users unaffected


def test_settings_require_login(world):
    assert TestClient(world[0]).get("/settings").status_code == 401
    assert TestClient(world[0]).patch("/settings", json={"theme": "dark"}).status_code == 401


# ---- bootstrap & legacy accounts --------------------------------------------------------------------

def test_bootstrap_admin_is_created_once_and_not_by_suffix(db):
    s = get_settings().model_copy(update={"bootstrap_admin_email": " Boss@Acme.com "})
    svc.sync_members(db, s)
    svc.sync_members(db, s)
    boss = db.get(Member, "boss@acme.com")
    assert (boss.role, boss.status) == ("admin", "invited")
    assert db.query(Member).count() == 1
    with pytest.raises(svc.AccessDenied):  # same domain, not invited: no access
        svc.authorize_signin(db, "colleague@acme.com")


def test_bootstrap_restores_admin_only_when_no_admin_remains(db):
    s = get_settings().model_copy(update={"bootstrap_admin_email": "boss@acme.com"})
    db.add_all([Member(email="boss@acme.com", role="admin", status="deactivated"),
                Member(email="other@acme.com", role="admin", status="active")])
    db.commit()
    svc.sync_members(db, s)
    assert db.get(Member, "boss@acme.com").status == "deactivated"  # another admin exists: respected
    db.get(Member, "other@acme.com").status = "deactivated"
    db.commit()
    svc.sync_members(db, s)
    assert db.get(Member, "boss@acme.com").status == "active"  # lock-out recovery


def test_existing_signed_in_accounts_keep_access_as_members(db):
    db.add(OAuthToken(user_email="old@gmail.com", encrypted_credentials="x"))
    db.commit()
    svc.sync_members(db, get_settings())
    m = db.get(Member, "old@gmail.com")
    assert (m.role, m.status) == ("member", "active")


def test_monitor_only_polls_active_members(db, session_factory):
    from app.monitor.runner import connected_users

    for e, st in ((ALICE, "active"), (BOB, "deactivated")):
        db.add(Member(email=e, status=st))
        db.add(OAuthToken(user_email=e, encrypted_credentials="x"))
    db.commit()
    assert connected_users(session_factory) == [ALICE]
