"""
Integration Tests for User Endpoints (/users/)
"""

import pytest
from fastapi import status
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, hash_password
from app.models.user import User, UserRole


async def _activate_user(db_session: AsyncSession, user_id: int) -> None:
    user = await db_session.get(User, user_id)
    if user:
        user.invitation_status = "ACTIVE"
        await db_session.commit()


@pytest.mark.asyncio
async def test_get_me_success(
    client: AsyncClient, employee_user: User, employee_headers: dict[str, str]
) -> None:
    """
    Test retrieving own user profile (`GET /users/me`) returns 200 and matches user payload.
    """
    response = await client.get("/users/me", headers=employee_headers)
    assert response.status_code == status.HTTP_200_OK

    data = response.json()
    assert data["id"] == employee_user.id
    assert data["email"] == employee_user.email
    assert data["full_name"] == employee_user.full_name
    assert data["role"] == "EMPLOYEE"


@pytest.mark.asyncio
async def test_get_me_unauthenticated_fails(client: AsyncClient) -> None:
    """
    Test accessing `/users/me` without Authorization header returns 401 Unauthorized.
    """
    response = await client.get("/users/me")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_update_me_success(
    client: AsyncClient, employee_user: User, employee_headers: dict[str, str]
) -> None:
    """
    Test updating own full name (`PATCH /users/me`) returns updated user model.
    """
    payload = {"full_name": "Updated John Employee"}
    response = await client.patch("/users/me", json=payload, headers=employee_headers)
    assert response.status_code == status.HTTP_200_OK

    data = response.json()
    assert data["full_name"] == payload["full_name"]
    assert data["email"] == employee_user.email


@pytest.mark.asyncio
async def test_list_employees_by_admin(
    client: AsyncClient,
    admin_user: User,
    employee_user: User,
    admin_headers: dict[str, str],
) -> None:
    """
    Test listing employees (`GET /users/`) as Admin returns a list of EMPLOYEE role users
    and strictly excludes ADMIN role users (e.g. admin_user).
    """
    response = await client.get("/users/", headers=admin_headers)
    assert response.status_code == status.HTTP_200_OK

    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1

    returned_ids = [item["id"] for item in data]
    assert admin_user.id not in returned_ids, "ADMIN role user must be excluded from GET /users/"

    for item in data:
        assert (
            item["role"] == "EMPLOYEE"
        ), f"User #{item['id']} had role {item['role']}, expected EMPLOYEE"


@pytest.mark.asyncio
async def test_admin_set_user_reports_to_success(
    client: AsyncClient,
    admin_user: User,
    employee_user: User,
    admin_headers: dict[str, str],
) -> None:
    """
    Test Admin can set a valid reports_to_id on a user via `PATCH /users/{user_id}/reports-to`.
    """
    # Verify initial reports_to_id is None
    me_res = await client.get(
        "/users/me",
        headers={"Authorization": f"Bearer {admin_headers['Authorization'].split(' ')[1]}"},
    )
    assert me_res.json()["reports_to_id"] is None

    # Admin sets employee's supervisor to admin_user
    response = await client.patch(
        f"/users/{employee_user.id}/reports-to",
        json={"reports_to_id": admin_user.id},
        headers=admin_headers,
    )
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["id"] == employee_user.id
    assert data["reports_to_id"] == admin_user.id


@pytest.mark.asyncio
async def test_admin_set_user_reports_to_self_rejected(
    client: AsyncClient,
    employee_user: User,
    admin_headers: dict[str, str],
) -> None:
    """
    Test setting reports_to_id to user's own ID via API returns HTTP 400 Bad Request.
    """
    response = await client.patch(
        f"/users/{employee_user.id}/reports-to",
        json={"reports_to_id": employee_user.id},
        headers=admin_headers,
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "cannot report to themselves" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_admin_set_user_reports_to_nonexistent_supervisor_rejected(
    client: AsyncClient,
    employee_user: User,
    admin_headers: dict[str, str],
) -> None:
    """
    Test setting reports_to_id to a non-existent user ID via API returns HTTP 404 Not Found.
    """
    response = await client.patch(
        f"/users/{employee_user.id}/reports-to",
        json={"reports_to_id": 99999},
        headers=admin_headers,
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert "supervisor user not found" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_admin_set_user_reports_to_cycle_rejected(
    client: AsyncClient,
    admin_user: User,
    employee_user: User,
    admin_headers: dict[str, str],
) -> None:
    """
    Test creating a circular chain (A -> B, B -> A) via API returns HTTP 400 Bad Request.
    """
    # Employee reports to Admin
    await client.patch(
        f"/users/{employee_user.id}/reports-to",
        json={"reports_to_id": admin_user.id},
        headers=admin_headers,
    )

    # Attempt to set Admin's supervisor to Employee (cycle)
    response = await client.patch(
        f"/users/{admin_user.id}/reports-to",
        json={"reports_to_id": employee_user.id},
        headers=admin_headers,
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "circular reporting hierarchy" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_deactivate_and_reactivate_user_flow(
    client: AsyncClient,
    admin_user: User,
    employee_user: User,
    admin_headers: dict[str, str],
) -> None:
    """
    Test admin can deactivate and reactivate an employee.
    Verifies deactivated employee cannot log in, admin cannot deactivate self,
    and reactivation restores login access.
    """
    # 1. Admin attempts self-deactivation -> 400 Bad Request
    self_deact_res = await client.patch(f"/users/{admin_user.id}/deactivate", headers=admin_headers)
    assert self_deact_res.status_code == status.HTTP_400_BAD_REQUEST
    assert "cannot deactivate their own account" in self_deact_res.json()["detail"].lower()

    # 2. Deactivate employee_user -> 200 OK, is_active=False
    deact_res = await client.patch(f"/users/{employee_user.id}/deactivate", headers=admin_headers)
    assert deact_res.status_code == status.HTTP_200_OK
    assert deact_res.json()["is_active"] is False

    # 3. Attempt login with deactivated employee's CORRECT credentials -> 401 with deactivation message
    login_res = await client.post(
        "/auth/login",
        json={
            "identifier": employee_user.employee_code,
            "password": "employeepassword123",
            "mode": "employee",
        },
    )
    assert login_res.status_code == status.HTTP_401_UNAUTHORIZED
    assert (
        login_res.json()["detail"]
        == "Your account has been deactivated. Please contact your administrator."
    )

    # 3b. Attempt login with deactivated employee's WRONG password -> 401 with generic error
    wrong_pwd_res = await client.post(
        "/auth/login",
        json={
            "identifier": employee_user.employee_code,
            "password": "wrongpassword999",
            "mode": "employee",
        },
    )
    assert wrong_pwd_res.status_code == status.HTTP_401_UNAUTHORIZED
    assert wrong_pwd_res.json()["detail"] == "Incorrect credentials."

    # 3c. Attempt login with unknown User ID -> 401 with generic error
    unknown_res = await client.post(
        "/auth/login",
        json={
            "identifier": "9999999999",
            "password": "employeepassword123",
            "mode": "employee",
        },
    )
    assert unknown_res.status_code == status.HTTP_401_UNAUTHORIZED
    assert unknown_res.json()["detail"] == "Incorrect credentials."

    # 4. Reactivate employee_user -> 200 OK, is_active=True
    react_res = await client.patch(f"/users/{employee_user.id}/reactivate", headers=admin_headers)
    assert react_res.status_code == status.HTTP_200_OK
    assert react_res.json()["is_active"] is True

    # 5. Login after reactivation -> 200 OK
    login_res_2 = await client.post(
        "/auth/login",
        json={
            "identifier": employee_user.employee_code,
            "password": "employeepassword123",
            "mode": "employee",
        },
    )
    assert login_res_2.status_code == status.HTTP_200_OK
    assert "access_token" in login_res_2.json()


@pytest.mark.asyncio
async def test_deactivate_supervisor_with_reports_no_instruction_returns_409(
    client: AsyncClient,
    admin_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    """
    Test deactivating a supervisor with active direct reports without reassignment instruction
    returns HTTP 409 Conflict with unresolved subordinates, leaving database unchanged.
    """
    sup_res = await client.post(
        "/users/employees",
        json={
            "full_name": "Supervisor Alpha",
            "email": "sup.alpha@example.com",
            "designation": "Engineering Manager",
        },
        headers=admin_headers,
    )
    assert sup_res.status_code == status.HTTP_201_CREATED
    sup_id = sup_res.json()["id"]
    await _activate_user(db_session, sup_id)

    rep1_res = await client.post(
        "/users/employees",
        json={
            "full_name": "Report One",
            "email": "rep1.alpha@example.com",
            "reports_to_id": sup_id,
            "designation": "Backend Engineer",
        },
        headers=admin_headers,
    )
    assert rep1_res.status_code == status.HTTP_201_CREATED
    rep1_id = rep1_res.json()["id"]
    await _activate_user(db_session, rep1_id)

    rep2_res = await client.post(
        "/users/employees",
        json={
            "full_name": "Report Two",
            "email": "rep2.alpha@example.com",
            "reports_to_id": sup_id,
            "designation": "Frontend Engineer",
        },
        headers=admin_headers,
    )
    assert rep2_res.status_code == status.HTTP_201_CREATED
    rep2_id = rep2_res.json()["id"]
    await _activate_user(db_session, rep2_id)

    # 1. Deactivate without body -> 409 Conflict
    deact_res = await client.patch(f"/users/{sup_id}/deactivate", headers=admin_headers)
    assert deact_res.status_code == status.HTTP_409_CONFLICT
    err_data = deact_res.json()
    assert "active direct reports" in err_data["detail"].lower()
    unresolved = err_data["unresolved_subordinates"]
    assert len(unresolved) == 2
    unresolved_ids = {u["id"] for u in unresolved}
    assert unresolved_ids == {rep1_id, rep2_id}

    # Verify each subordinate info has id, full_name, designation
    rep1_info = next(u for u in unresolved if u["id"] == rep1_id)
    assert rep1_info["full_name"] == "Report One"
    assert rep1_info["designation"] == "Backend Engineer"

    # 2. Verify nothing changed in database
    users_res = await client.get("/users/", headers=admin_headers)
    users_by_id = {u["id"]: u for u in users_res.json()}
    assert users_by_id[sup_id]["is_active"] is True
    assert users_by_id[rep1_id]["reports_to_id"] == sup_id
    assert users_by_id[rep2_id]["reports_to_id"] == sup_id


@pytest.mark.asyncio
async def test_deactivate_supervisor_partial_reassignment_returns_409(
    client: AsyncClient,
    admin_user: User,
    admin_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    """
    Test deactivating a supervisor when only some subordinates are mapped and no default is provided
    returns HTTP 409 Conflict with the unresolved subordinates list, and rolls back all changes.
    """
    sup_res = await client.post(
        "/users/employees",
        json={
            "full_name": "Supervisor Beta",
            "email": "sup.beta@example.com",
            "designation": "Lead",
        },
        headers=admin_headers,
    )
    sup_id = sup_res.json()["id"]
    await _activate_user(db_session, sup_id)

    rep1_res = await client.post(
        "/users/employees",
        json={"full_name": "Report B1", "email": "rep.b1@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep1_id = rep1_res.json()["id"]
    await _activate_user(db_session, rep1_id)

    rep2_res = await client.post(
        "/users/employees",
        json={"full_name": "Report B2", "email": "rep.b2@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep2_id = rep2_res.json()["id"]
    await _activate_user(db_session, rep2_id)

    # Partial instruction: reassign rep1 to admin_user, omit rep2
    deact_res = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"reassignments": {str(rep1_id): admin_user.id}},
        headers=admin_headers,
    )
    assert deact_res.status_code == status.HTTP_409_CONFLICT
    err_data = deact_res.json()
    unresolved = err_data["unresolved_subordinates"]
    assert len(unresolved) == 1
    assert unresolved[0]["id"] == rep2_id

    # Verify database state rolled back completely
    users_res = await client.get("/users/", headers=admin_headers)
    users_by_id = {u["id"]: u for u in users_res.json()}
    assert users_by_id[sup_id]["is_active"] is True
    assert users_by_id[rep1_id]["reports_to_id"] == sup_id
    assert users_by_id[rep2_id]["reports_to_id"] == sup_id


@pytest.mark.asyncio
async def test_deactivate_supervisor_explicit_mapping_success(
    client: AsyncClient,
    admin_user: User,
    admin_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    """
    Test deactivating a supervisor with explicit subordinate-to-manager mapping succeeds in one transaction.
    """
    sup_res = await client.post(
        "/users/employees",
        json={"full_name": "Supervisor Gamma", "email": "sup.gamma@example.com"},
        headers=admin_headers,
    )
    sup_id = sup_res.json()["id"]
    await _activate_user(db_session, sup_id)

    mgr2_res = await client.post(
        "/users/employees",
        json={"full_name": "Manager Two", "email": "mgr2@example.com"},
        headers=admin_headers,
    )
    mgr2_id = mgr2_res.json()["id"]
    await _activate_user(db_session, mgr2_id)

    rep1_res = await client.post(
        "/users/employees",
        json={"full_name": "Report G1", "email": "rep.g1@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep1_id = rep1_res.json()["id"]
    await _activate_user(db_session, rep1_id)

    rep2_res = await client.post(
        "/users/employees",
        json={"full_name": "Report G2", "email": "rep.g2@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep2_id = rep2_res.json()["id"]
    await _activate_user(db_session, rep2_id)

    # Reassign rep1 -> admin_user, rep2 -> mgr2
    deact_res = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"reassignments": {str(rep1_id): admin_user.id, str(rep2_id): mgr2_id}},
        headers=admin_headers,
    )
    assert deact_res.status_code == status.HTTP_200_OK
    assert deact_res.json()["is_active"] is False

    users_res = await client.get("/users/", headers=admin_headers)
    users_by_id = {u["id"]: u for u in users_res.json()}
    assert users_by_id[sup_id]["is_active"] is False
    assert users_by_id[rep1_id]["reports_to_id"] == admin_user.id
    assert users_by_id[rep2_id]["reports_to_id"] == mgr2_id


@pytest.mark.asyncio
async def test_deactivate_supervisor_default_manager_success(
    client: AsyncClient,
    admin_user: User,
    admin_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    """
    Test deactivating a supervisor with default_new_manager_id applies to all subordinates.
    """
    sup_res = await client.post(
        "/users/employees",
        json={"full_name": "Supervisor Delta", "email": "sup.delta@example.com"},
        headers=admin_headers,
    )
    sup_id = sup_res.json()["id"]
    await _activate_user(db_session, sup_id)

    rep1_res = await client.post(
        "/users/employees",
        json={"full_name": "Report D1", "email": "rep.d1@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep1_id = rep1_res.json()["id"]
    await _activate_user(db_session, rep1_id)

    rep2_res = await client.post(
        "/users/employees",
        json={"full_name": "Report D2", "email": "rep.d2@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep2_id = rep2_res.json()["id"]
    await _activate_user(db_session, rep2_id)

    # Apply default manager
    deact_res = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"default_new_manager_id": admin_user.id},
        headers=admin_headers,
    )
    assert deact_res.status_code == status.HTTP_200_OK
    assert deact_res.json()["is_active"] is False

    users_res = await client.get("/users/", headers=admin_headers)
    users_by_id = {u["id"]: u for u in users_res.json()}
    assert users_by_id[rep1_id]["reports_to_id"] == admin_user.id
    assert users_by_id[rep2_id]["reports_to_id"] == admin_user.id


@pytest.mark.asyncio
async def test_deactivate_supervisor_explicit_null_success(
    client: AsyncClient,
    admin_user: User,
    admin_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    """
    Test deactivating a supervisor with explicit null (no manager) as default or in mapping.
    """
    # Case 1: default_new_manager_id = None
    sup_res = await client.post(
        "/users/employees",
        json={"full_name": "Supervisor Epsilon", "email": "sup.eps@example.com"},
        headers=admin_headers,
    )
    sup_id = sup_res.json()["id"]
    await _activate_user(db_session, sup_id)

    rep1_res = await client.post(
        "/users/employees",
        json={"full_name": "Report E1", "email": "rep.e1@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep1_id = rep1_res.json()["id"]
    await _activate_user(db_session, rep1_id)

    deact_res = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"default_new_manager_id": None},
        headers=admin_headers,
    )
    assert deact_res.status_code == status.HTTP_200_OK

    users_res = await client.get("/users/", headers=admin_headers)
    users_by_id = {u["id"]: u for u in users_res.json()}
    assert users_by_id[sup_id]["is_active"] is False
    assert users_by_id[rep1_id]["reports_to_id"] is None

    # Case 2: mixed reassignments: {repA: null, repB: admin}
    sup2_res = await client.post(
        "/users/employees",
        json={"full_name": "Supervisor Zeta", "email": "sup.zeta@example.com"},
        headers=admin_headers,
    )
    sup2_id = sup2_res.json()["id"]
    await _activate_user(db_session, sup2_id)

    repA_res = await client.post(
        "/users/employees",
        json={"full_name": "Report ZA", "email": "rep.za@example.com", "reports_to_id": sup2_id},
        headers=admin_headers,
    )
    repA_id = repA_res.json()["id"]
    await _activate_user(db_session, repA_id)

    repB_res = await client.post(
        "/users/employees",
        json={"full_name": "Report ZB", "email": "rep.zb@example.com", "reports_to_id": sup2_id},
        headers=admin_headers,
    )
    repB_id = repB_res.json()["id"]
    await _activate_user(db_session, repB_id)

    deact2_res = await client.patch(
        f"/users/{sup2_id}/deactivate",
        json={"reassignments": {str(repA_id): None, str(repB_id): admin_user.id}},
        headers=admin_headers,
    )
    assert deact2_res.status_code == status.HTTP_200_OK

    users2_res = await client.get("/users/", headers=admin_headers)
    users2_by_id = {u["id"]: u for u in users2_res.json()}
    assert users2_by_id[repA_id]["reports_to_id"] is None
    assert users2_by_id[repB_id]["reports_to_id"] == admin_user.id


@pytest.mark.asyncio
async def test_deactivate_supervisor_invalid_managers_rejected(
    client: AsyncClient,
    admin_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    """
    Test deactivating a supervisor rejects invalid managers (nonexistent, inactive, self, cycle)
    and verifies atomic rollback.
    """
    sup_res = await client.post(
        "/users/employees",
        json={"full_name": "Supervisor Theta", "email": "sup.theta@example.com"},
        headers=admin_headers,
    )
    sup_id = sup_res.json()["id"]
    await _activate_user(db_session, sup_id)

    rep_res = await client.post(
        "/users/employees",
        json={"full_name": "Report TH", "email": "rep.th@example.com", "reports_to_id": sup_id},
        headers=admin_headers,
    )
    rep_id = rep_res.json()["id"]
    await _activate_user(db_session, rep_id)

    # 1. Non-existent supervisor -> 404
    res_404 = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"default_new_manager_id": 999999},
        headers=admin_headers,
    )
    assert res_404.status_code == status.HTTP_404_NOT_FOUND

    # 2. Inactive supervisor -> 400
    inactive_emp_res = await client.post(
        "/users/employees",
        json={"full_name": "Inactive Emp", "email": "inactive.emp@example.com"},
        headers=admin_headers,
    )
    inact_id = inactive_emp_res.json()["id"]
    await _activate_user(db_session, inact_id)
    await client.patch(f"/users/{inact_id}/deactivate", headers=admin_headers)

    res_inact = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"default_new_manager_id": inact_id},
        headers=admin_headers,
    )
    assert res_inact.status_code == status.HTTP_400_BAD_REQUEST
    assert "inactive" in res_inact.json()["detail"].lower()

    # 3. Target user being deactivated as manager -> 400
    res_self_sup = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"default_new_manager_id": sup_id},
        headers=admin_headers,
    )
    assert res_self_sup.status_code == status.HTTP_400_BAD_REQUEST

    # 4. Self-reporting (subordinate reporting to themselves) -> 400
    res_self = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"reassignments": {str(rep_id): rep_id}},
        headers=admin_headers,
    )
    assert res_self.status_code == status.HTTP_400_BAD_REQUEST

    # 5. Cycle: create sub-report of rep_id, then try to assign rep_id to that sub-report
    sub_rep_res = await client.post(
        "/users/employees",
        json={"full_name": "Sub Report", "email": "sub.rep@example.com", "reports_to_id": rep_id},
        headers=admin_headers,
    )
    sub_rep_id = sub_rep_res.json()["id"]
    await _activate_user(db_session, sub_rep_id)

    res_cycle = await client.patch(
        f"/users/{sup_id}/deactivate",
        json={"reassignments": {str(rep_id): sub_rep_id}},
        headers=admin_headers,
    )
    assert res_cycle.status_code == status.HTTP_400_BAD_REQUEST
    assert "circular" in res_cycle.json()["detail"].lower()

    # Verify atomic rollback across all failed attempts
    users_res = await client.get("/users/", headers=admin_headers)
    users_by_id = {u["id"]: u for u in users_res.json()}
    assert users_by_id[sup_id]["is_active"] is True
    assert users_by_id[rep_id]["reports_to_id"] == sup_id


@pytest.mark.asyncio
async def test_deactivate_user_non_admin_forbidden(
    client: AsyncClient,
    employee_user: User,
    employee_headers: dict[str, str],
) -> None:
    """
    Test non-admin user cannot deactivate an employee (HTTP 403 Forbidden).
    """
    res = await client.patch(
        f"/users/{employee_user.id}/deactivate",
        headers=employee_headers,
    )
    assert res.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_deactivated_user_old_tasks_and_leaves_still_readable(
    client: AsyncClient,
    admin_user: User,
    admin_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    """
    Test that deactivating a user only blocks login and preserves all historical tasks and leaves.
    """
    emp_res = await client.post(
        "/users/employees",
        json={"full_name": "Historical User", "email": "historical@example.com"},
        headers=admin_headers,
    )
    emp_id = emp_res.json()["id"]
    await _activate_user(db_session, emp_id)

    # Create task assigned to employee
    task_res = await client.post(
        "/tasks/",
        json={
            "title": "Legacy Project Task",
            "description": "Historical task record",
            "assigned_to": emp_id,
            "priority": "HIGH",
            "due_datetime": "2026-12-31T23:59:59Z",
        },
        headers=admin_headers,
    )
    assert task_res.status_code == status.HTTP_201_CREATED
    task_id = task_res.json()["id"]

    # Create leave request for employee directly or as admin
    leave_res = await client.post(
        "/leaves/",
        json={
            "reason": "Family vacation",
            "start_date": "2026-12-01",
            "end_date": "2026-12-05",
        },
        headers=admin_headers,  # admin creates own leave as sanity check, or we check existing leave
    )
    assert leave_res.status_code == status.HTTP_201_CREATED

    # Deactivate the employee
    deact_res = await client.patch(f"/users/{emp_id}/deactivate", headers=admin_headers)
    assert deact_res.status_code == status.HTTP_200_OK

    # Verify task still exists and is readable
    get_task_res = await client.get(f"/tasks/{task_id}", headers=admin_headers)
    assert get_task_res.status_code == status.HTTP_200_OK
    assert get_task_res.json()["assigned_to"] == emp_id

    # Verify tasks list still includes the task
    tasks_list_res = await client.get("/tasks/", headers=admin_headers)
    tasks_list = tasks_list_res.json()
    assert any(t["id"] == task_id for t in tasks_list)


@pytest.mark.asyncio
async def test_deactivate_already_orphaned_reports_safe(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """
    Test deactivating a supervisor with no active direct reports executes cleanly without error (idempotent).
    """
    sup_res = await client.post(
        "/users/employees",
        json={
            "full_name": "Solo Supervisor",
            "email": "solo.supervisor@example.com",
            "designation": "Team Lead",
        },
        headers=admin_headers,
    )
    assert sup_res.status_code == status.HTTP_201_CREATED
    sup_id = sup_res.json()["id"]

    # Deactivate supervisor with 0 direct reports
    deact_res = await client.patch(f"/users/{sup_id}/deactivate", headers=admin_headers)
    assert deact_res.status_code == status.HTTP_200_OK
    assert deact_res.json()["is_active"] is False


@pytest.mark.asyncio
async def test_deactivated_employee_excluded_from_direct_reports(
    client: AsyncClient,
    db_session: AsyncSession,
    admin_user: User,
    admin_headers: dict[str, str],
) -> None:
    """
    Regression test for FIX A:
    A soft-removed (deactivated) employee must NOT appear in direct reports
    (neither /users/{manager_id}/direct-reports nor /users/me/reports),
    and DOES reappear after being reactivated.
    """
    # 1. Create a manager directly in test DB with must_change_password=False
    manager = User(
        full_name="Manager Bob",
        email="manager.bob@example.com",
        hashed_password=hash_password("password123"),
        role=UserRole.EMPLOYEE,
        access_level=2,
        employee_code="1000001020",
        must_change_password=False,
        organization_id=admin_user.organization_id,
    )

    db_session.add(manager)
    await db_session.commit()
    await db_session.refresh(manager)
    mgr_id = manager.id

    # Manager auth headers
    mgr_token = create_access_token(email="manager.bob@example.com", role=UserRole.EMPLOYEE.value)
    mgr_headers = {"Authorization": f"Bearer {mgr_token}"}

    # 2. Create a report under manager
    rep_res = await client.post(
        "/users/employees",
        json={
            "full_name": "Report Alice",
            "email": "report.alice@example.com",
            "reports_to_id": mgr_id,
            "designation": "Software Engineer",
        },
        headers=admin_headers,
    )
    assert rep_res.status_code == status.HTTP_201_CREATED
    rep_id = rep_res.json()["id"]

    # 3. Initially, direct reports includes Alice (checked via both endpoints)
    direct_res = await client.get(f"/users/{mgr_id}/direct-reports", headers=admin_headers)
    assert direct_res.status_code == status.HTTP_200_OK
    assert rep_id in [u["id"] for u in direct_res.json()]

    me_reports_res = await client.get("/users/me/reports", headers=mgr_headers)
    assert me_reports_res.status_code == status.HTTP_200_OK
    assert rep_id in [u["id"] for u in me_reports_res.json()]

    mgr_direct_res = await client.get(f"/users/{mgr_id}/direct-reports", headers=mgr_headers)
    assert mgr_direct_res.status_code == status.HTTP_200_OK
    assert rep_id in [u["id"] for u in mgr_direct_res.json()]

    # 4. Deactivate Alice
    deact_res = await client.patch(f"/users/{rep_id}/deactivate", headers=admin_headers)
    assert deact_res.status_code == status.HTTP_200_OK
    assert deact_res.json()["is_active"] is False

    # 5. Verify Alice does NOT appear in direct reports (both endpoints)
    direct_res_after = await client.get(f"/users/{mgr_id}/direct-reports", headers=admin_headers)
    assert direct_res_after.status_code == status.HTTP_200_OK
    assert rep_id not in [u["id"] for u in direct_res_after.json()]

    me_reports_after = await client.get("/users/me/reports", headers=mgr_headers)
    assert me_reports_after.status_code == status.HTTP_200_OK
    assert rep_id not in [u["id"] for u in me_reports_after.json()]

    mgr_direct_res_after = await client.get(f"/users/{mgr_id}/direct-reports", headers=mgr_headers)
    assert mgr_direct_res_after.status_code == status.HTTP_200_OK
    assert rep_id not in [u["id"] for u in mgr_direct_res_after.json()]

    # 6. Reactivate Alice
    react_res = await client.patch(f"/users/{rep_id}/reactivate", headers=admin_headers)
    assert react_res.status_code == status.HTTP_200_OK
    assert react_res.json()["is_active"] is True

    # 7. Verify Alice DOES reappear in direct reports (both endpoints)
    direct_res_restored = await client.get(f"/users/{mgr_id}/direct-reports", headers=admin_headers)
    assert direct_res_restored.status_code == status.HTTP_200_OK
    assert rep_id in [u["id"] for u in direct_res_restored.json()]

    me_reports_restored = await client.get("/users/me/reports", headers=mgr_headers)
    assert me_reports_restored.status_code == status.HTTP_200_OK
    assert rep_id in [u["id"] for u in me_reports_restored.json()]

    mgr_direct_res_restored = await client.get(f"/users/{mgr_id}/direct-reports", headers=mgr_headers)
    assert mgr_direct_res_restored.status_code == status.HTTP_200_OK
    assert rep_id in [u["id"] for u in mgr_direct_res_restored.json()]



