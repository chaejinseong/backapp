"""
관리자 기능 API 통합 테스트 (실제 DB·Redis 사용, S3는 호출하지 않음)

대상: 오너 신청, 관리자 신청 목록·상세·승인·반려, 처리 기록·알림, 정지·해제, 오너 재지정, 병원 상세·소속 의사(C12·C13), 오너 API(/doctor/hospital/*)

실행 (backapp/src 에서):
    python ../tests/admin_api_test.py

흐름: 서버 시작(lifespan) -> seed_admin_test_data로 테스트 데이터 넣기 -> HTTP로 API 호출 -> DB 행 확인 -> 정리.
- 결과 출력·토큰·DB 조회 도우미는 doctor_api_test.py의 것을 같이 쓴다.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402
from doctor_api_test import app, AsyncSessionLocal, results, check, token_for, scalar  # noqa: E402
import seed_admin_test_data as seed_module  # noqa: E402
from app.infrastructure import s3 as s3_infra  # noqa: E402

s3_infra.S3_BUCKET_NAME = None  # .env에 버킷이 있어도 보기 URL을 만들지 않는다. (보기 URL 확인은 verification_file_api_test.py)


def cookie(user, role: str | None = None) -> dict:
    # role: 승인 뒤 다시 로그인한 것처럼 토큰의 role만 바꿀 때
    if role is not None:
        user = type("U", (), {"id": user.id, "email": user.email, "role": role, "social_provider": user.social_provider})
    return {"access_token": token_for(user)}


async def run(c: httpx.AsyncClient, data: dict) -> None:
    u, h = data["users"], data["hospitals"]
    ADMIN, OWNER, A2, B, P = (cookie(u[k]) for k in ("admin", "owner_a", "doc_a2", "doc_b", "patient"))
    AP = {i: cookie(u[f"ap{i}"]) for i in range(1, 8)}

    async def call(method, path, body=None, cookies=ADMIN, **params):
        r = await c.request(method, path, cookies=cookies, json=body, params=params)
        try:
            d = r.json().get("data") if r.headers.get("content-type", "").startswith("application/json") else None
        except Exception:
            d = None
        return r.status_code, d

    # 서류 키는 신청자 본인의 업로드 키 형식이어야 한다 (verifications/{user_id}/{kind}/{uuid}.{ext}). S3에는 올리지 않는다.
    def file_key(ap: int, kind: str) -> str:
        return f"verifications/{u[f'ap{ap}'].id}/{kind}/00000000-0000-0000-0000-000000000000.pdf"

    def body(hospital_key: str, ap: int, **extra) -> dict:
        return {"hospitalId": h[hospital_key], "licenseNumber": "ADM-1", "specialty": "정신건강의학과",
                "licenseFileUrl": file_key(ap, "license"), "licenseConsent": True, **extra}

    owner_body = lambda key, ap: body(key, ap, requestType="owner", employmentFileUrl=file_key(ap, "employment"))  # noqa: E731

    # C13 의사 없는 병원: h3(빈병원)은 ②에서 오너 신청이 승인되기 전까지 소속 의사가 없다
    s, d = await call("GET", f"/admin/hospitals/{h['h3']}/doctors")
    check("C13 의사 없는 병원 -> 200 빈 목록", s == 200 and d["totalCount"] == 0 and d["items"] == [], (s, d))

    # ================= ② 신청 =================
    s, d = await call("GET", "/doctor/hospitals", cookies=P, q="[ADMINTEST]")
    owners = {x["name"]: x["hasOwner"] for x in d or []}
    check("병원 검색: hasOwner (오너병원 true, 빈병원 false)",
          s == 200 and owners.get("[ADMINTEST] 오너병원") is True and owners.get("[ADMINTEST] 빈병원") is False, d)

    s, d = await call("POST", "/doctor/verifications", owner_body("h3", 1), cookies=AP[1])
    check("1. owner 신청: 오너 없는 병원 201, requestType=owner, employmentFileUrl",
          s == 201 and d["requestType"] == "owner" and d["employmentFileUrl"] == file_key(1, "employment"), (s, d))
    data["v_owner1"] = d and d["id"]
    rows = await scalar("select count(*) from owner_applications where verification_id = :i", i=data["v_owner1"])
    check("DB: owner 신청이면 owner_applications 1행", rows == 1, rows)

    s, d = await call("POST", "/doctor/verifications", owner_body("h1", 2), cookies=AP[2])
    check("1. owner 신청: 오너 있는 병원 409", s == 409 and d is None, s)
    s, _ = await call("POST", "/doctor/verifications", body("h3", 2, requestType="owner"), cookies=AP[2])
    check("1. owner 신청: 재직증명서 없음 400", s == 400, s)
    cnt = await scalar("select count(*) from doctor_verifications where user_id = :i", i=u["ap2"].id)
    check("DB: 실패한 owner 신청은 저장되지 않음", cnt == 0, cnt)

    s, d = await call("POST", "/doctor/verifications", body("h1", 3), cookies=AP[3])
    check("2. 일반 신청(오너 필드 없음) 201, requestType=doctor, employmentFileUrl null",
          s == 201 and d["requestType"] == "doctor" and d["employmentFileUrl"] is None, (s, d))
    data["v_doc_h1"] = d and d["id"]
    s, d = await call("POST", "/doctor/verifications", body("h3", 4), cookies=AP[4])
    check("2. 일반 신청: 오너 없는 병원도 201", s == 201, s)
    data["v_doc_h3"] = d and d["id"]

    s, d = await call("GET", "/doctor/verifications/me", cookies=AP[4])
    check("내 신청 상태: 오너 없는 병원 hospitalHasOwner=false", s == 200 and d["hospitalHasOwner"] is False, d)
    s, d = await call("GET", "/doctor/verifications/me", cookies=AP[3])
    check("내 신청 상태: 오너 있는 병원 hospitalHasOwner=true", s == 200 and d["hospitalHasOwner"] is True, d)

    # ================= ③ 관리자 목록·상세·승인·반려 =================
    s, d = await call("POST", "/doctor/verifications", owner_body("h3", 5), cookies=AP[5])
    check("같은 병원(h3) 두 번째 owner 신청: 아직 오너가 없으니 201", s == 201, s)
    data["v_owner2"] = d and d["id"]

    s, d = await call("GET", "/admin/doctor-verifications")
    ids = [x["id"] for x in d or []]
    check("관리자 목록: 파라미터 없음 -> 배열, owner·doctor 신청 모두 포함",
          s == 200 and isinstance(d, list) and {data["v_owner1"], data["v_doc_h1"]} <= set(ids), d)
    s, d = await call("GET", "/admin/doctor-verifications", requestType="owner", q="[ADMINTEST]")
    check("관리자 목록: requestType=owner + q -> owner 신청만",
          s == 200 and {x["id"] for x in d} == {data["v_owner1"], data["v_owner2"]}, d)
    s, d = await call("GET", "/admin/doctor-verifications", requestType="doctor", q="빈병원")
    check("관리자 목록: requestType=doctor + q=빈병원 -> h3 일반 신청만",
          s == 200 and [x["id"] for x in d] == [data["v_doc_h3"]], d)
    s, _ = await call("GET", "/admin/doctor-verifications", cookies=P)
    check("8. 관리자 아닌 회원: 신청 목록 403", s == 403, s)

    s, d = await call("GET", f"/admin/doctor-verifications/{data['v_owner1']}")
    check("관리자 상세: verification·hospital(ownerId null)·history·보기 URL null",
          s == 200 and d["verification"]["requestType"] == "owner" and d["hospital"]["hospitalId"] == h["h3"]
          and d["hospital"]["ownerId"] is None and d["history"] == [] and d["licenseFileViewUrl"] is None, d)
    s, _ = await call("GET", "/admin/doctor-verifications/999999999")
    check("관리자 상세: 없는 신청 404", s == 404, s)
    s, _ = await call("GET", f"/admin/doctor-verifications/{data['v_owner1']}", cookies=P)
    check("8. 관리자 아닌 회원: 신청 상세 403", s == 403, s)

    ap1 = u["ap1"].id
    s, d = await call("POST", f"/admin/doctor-verifications/{data['v_owner1']}/approve")
    check("3. 관리자 owner 승인 200 approved", s == 200 and d["status"] == "approved", (s, d))
    role = await scalar("select role from users where id = :i", i=ap1)
    prof = await scalar("select hospital_id from doctor_profiles where user_id = :i", i=ap1)
    owner = await scalar("select user_id from hospital_owners where hospital_id = :h and assigned_by = :a",
                         h=h["h3"], a=data["admin_id"])
    reviewed_by = await scalar("select reviewed_by from doctor_verifications where id = :i", i=data["v_owner1"])
    check("3. DB: role=doctor, doctor_profiles(h3), hospital_owners(h3, assigned_by=관리자), reviewed_by=관리자",
          str(role).endswith("doctor") and prof == h["h3"] and owner == ap1 and reviewed_by == data["admin_id"],
          (role, prof, owner, reviewed_by))
    logs = await scalar("select count(*) from member_action_logs where target_type='verification' and target_id=:i "
                        "and action='approve' and actor_type='admin' and actor_user_id=:a",
                        i=data["v_owner1"], a=u["admin"].id)
    check("3. DB: 처리 기록 1건 (actor_type=admin)", logs == 1, logs)
    noti = await scalar("select count(*) from notifications where user_id=:i and notification_type='system'", i=ap1)
    check("3. DB: 신청자에게 system 알림 1건", noti == 1, noti)

    s, d = await call("POST", f"/admin/doctor-verifications/{data['v_owner2']}/approve")
    check("4. 같은 병원 owner 승인 두 번째 -> 409", s == 409, (s, d))
    st = await scalar("select status from doctor_verifications where id = :i", i=data["v_owner2"])
    role5 = await scalar("select role from users where id = :i", i=u["ap5"].id)
    prof5 = await scalar("select count(*) from doctor_profiles where user_id = :i", i=u["ap5"].id)
    owner = await scalar("select user_id from hospital_owners where hospital_id = :h", h=h["h3"])
    logs5 = await scalar("select count(*) from member_action_logs where target_id = :i and target_type='verification'",
                         i=data["v_owner2"])
    check("4. DB: 두 번째는 전부 롤백 (pending, patient, 프로필 없음, 오너는 첫 번째, 기록 없음)",
          str(st).endswith("pending") and str(role5).endswith("patient") and prof5 == 0 and owner == ap1 and logs5 == 0,
          (st, role5, prof5, owner, logs5))

    s, d = await call("POST", f"/admin/doctor-verifications/{data['v_owner2']}/reject", {"rejectReason": "오너 중복"})
    check("관리자 반려 200 rejected", s == 200 and d["status"] == "rejected", (s, d))
    reason = await scalar("select reason from member_action_logs where target_id=:i and action='reject' "
                          "and actor_type='admin'", i=data["v_owner2"])
    noti = await scalar("select count(*) from notifications where user_id=:i and notification_type='system'",
                        i=u["ap5"].id)
    check("반려 DB: 처리 기록(reason=반려 사유) + 알림 1건", reason == "오너 중복" and noti == 1, (reason, noti))
    s, d = await call("GET", f"/admin/doctor-verifications/{data['v_owner1']}")
    check("관리자 상세: 승인 후 hospital.ownerId = 신청자", s == 200 and d["hospital"]["ownerId"] == ap1, d)

    # 13. 알림 저장이 실패해도 승인은 유지 (레포지토리의 알림 저장 함수를 예외로 바꿔치기)
    from app.repository.doctor_verification_repository import DoctorVerificationRepository
    original = DoctorVerificationRepository.create_notification

    async def broken(self, row):
        raise RuntimeError("알림 저장 실패 (테스트)")

    DoctorVerificationRepository.create_notification = broken
    try:
        s, d = await call("POST", f"/admin/doctor-verifications/{data['v_doc_h3']}/approve")
    finally:
        DoctorVerificationRepository.create_notification = original
    st = await scalar("select status from doctor_verifications where id = :i", i=data["v_doc_h3"])
    noti = await scalar("select count(*) from notifications where user_id=:i", i=u["ap4"].id)
    check("13. 알림 저장 실패해도 승인 200, DB approved, 알림 0건",
          s == 200 and str(st).endswith("approved") and noti == 0, (s, st, noti))

    # ================= ④ 관리자 API (확인·병원 목록·정지·오너 재지정) =================
    s, d = await call("GET", "/admin/me")
    check("C1 /admin/me: 관리자 200 {adminId, userId, name}",
          s == 200 and d["adminId"] == data["admin_id"] and d["userId"] == u["admin"].id and d["name"] == "관리자", d)
    for who, ck in (("일반 회원", P), ("의사", A2), ("오너", OWNER)):
        s, _ = await call("GET", "/admin/me", cookies=ck)
        check(f"8. /admin/me: {who} 403", s == 403, s)
    for method, path in (("GET", "/admin/hospitals"), ("POST", f"/admin/doctors/{u['doc_b'].id}/suspend"),
                         ("POST", f"/admin/hospitals/{h['h2']}/resume"), ("PUT", f"/admin/hospitals/{h['h1']}/owner")):
        s, _ = await call(method, path, {"reason": "x", "doctorId": u["doc_b"].id}, cookies=P)
        check(f"8. 관리자 아닌 회원: {method} {path.split('/')[2]}/.../{path.split('/')[-1]} 403", s == 403, s)

    s, d = await call("GET", "/admin/hospitals", q="[ADMINTEST]")
    rows = {x["name"]: x for x in (d or {}).get("items", [])}
    h1row = rows.get("[ADMINTEST] 오너병원", {})
    check("C6 병원 목록: 페이지 형식, 3곳, h1 오너·의사 수",
          s == 200 and d["totalCount"] == 3 and d["totalPages"] == 1 and len(rows) == 3
          and h1row.get("ownerId") == u["owner_a"].id and h1row.get("ownerName") == "오너의사"
          and h1row.get("doctorCount") == 2 and h1row.get("isSuspended") is False, d)
    s, d = await call("GET", "/admin/hospitals", q="[ADMINTEST]", offset=1, limit=1)
    check("C6 병원 목록: offset·limit", s == 200 and d["totalCount"] == 3 and d["totalPages"] == 3 and len(d["items"]) == 1, d)

    # C12 병원 상세
    s, d = await call("GET", f"/admin/hospitals/{h['h1']}")
    check("C12 병원 상세: 관리자 200, C6 목록의 h1 줄과 같은 값", s == 200 and d == h1row, (s, d, h1row))
    s, _ = await call("GET", "/admin/hospitals/999999999")
    check("C12 없는 병원 404", s == 404, s)
    for who, ck in (("일반 회원", P), ("오너", OWNER)):
        s, _ = await call("GET", f"/admin/hospitals/{h['h1']}", cookies=ck)
        check(f"C12 {who} 403", s == 403, s)

    # C13 병원 소속 의사 목록
    s, d = await call("GET", f"/admin/hospitals/{h['h1']}/doctors")
    docs = {x["doctorId"]: x for x in (d or {}).get("items", [])}
    check("C13 소속 의사 목록: 관리자 200, totalCount=소속 의사 수(2), isOwner는 오너만, 정지 없음",
          s == 200 and d["totalCount"] == h1row.get("doctorCount") == 2
          and set(docs) == {u["owner_a"].id, u["doc_a2"].id}
          and docs[u["owner_a"].id]["isOwner"] is True and docs[u["doc_a2"].id]["isOwner"] is False
          and all(x["isSuspended"] is False and x["joinedAt"] for x in docs.values()), d)
    _, b5 = await call("GET", "/doctor/hospital/doctors", cookies=OWNER)
    check("C13 = 오너용 B5 (같은 항목·같은 순서)", d == b5, (d, b5))
    s, _ = await call("GET", "/admin/hospitals/999999999/doctors")
    check("C13 없는 병원 404", s == 404, s)
    for who, ck in (("일반 회원", P), ("오너", OWNER)):
        s, _ = await call("GET", f"/admin/hospitals/{h['h1']}/doctors", cookies=ck)
        check(f"C13 {who} 403", s == 403, s)

    await call("POST", f"/admin/doctors/{u['doc_a2'].id}/suspend", {"reason": "면허 확인"})
    s, d = await call("GET", f"/admin/hospitals/{h['h1']}/doctors")
    flags = {x["doctorId"]: x["isSuspended"] for x in (d or {}).get("items", [])}
    check("C13 의사 정지 -> 그 의사만 isSuspended=true",
          s == 200 and flags.get(u["doc_a2"].id) is True and flags.get(u["owner_a"].id) is False, d)
    await call("POST", f"/admin/doctors/{u['doc_a2'].id}/resume")
    s, d = await call("GET", f"/admin/hospitals/{h['h1']}/doctors")
    check("C13 의사 정지 해제 -> isSuspended=false",
          s == 200 and all(x["isSuspended"] is False for x in d["items"]), d)

    await call("POST", f"/admin/hospitals/{h['h1']}/suspend", {"reason": "점검"})
    s, d = await call("GET", f"/admin/hospitals/{h['h1']}/doctors")
    s2, d2 = await call("GET", f"/admin/hospitals/{h['h1']}")
    check("C12·C13 정지된 병원도 조회 (isSuspended=true, 의사 2명)",
          s == 200 and d["totalCount"] == 2 and s2 == 200 and d2["isSuspended"] is True, (s, d, s2, d2))
    await call("POST", f"/admin/hospitals/{h['h1']}/resume")

    # 11. 병원 정지·해제
    s, d = await call("POST", f"/admin/hospitals/{h['h2']}/suspend", {"reason": "민원"})
    check("11. 병원 정지 200", s == 200 and d["targetType"] == "hospital" and d["targetId"] == h["h2"]
          and d["liftedAt"] is None, (s, d))
    s, d = await call("GET", "/admin/hospitals", q="[ADMINTEST]", suspended="true")
    check("11. 병원 목록 suspended=true -> 다른병원만 isSuspended=true",
          s == 200 and [(x["name"], x["isSuspended"]) for x in d["items"]] == [("[ADMINTEST] 다른병원", True)], d)
    s, _ = await call("POST", f"/admin/hospitals/{h['h2']}/suspend", {"reason": "민원"})
    check("10. 같은 병원 두 번 정지 409", s == 409, s)
    s, _ = await call("POST", f"/admin/hospitals/{h['h2']}/suspend", {"reason": ""})
    check("정지 사유 빈 값 422", s == 422, s)
    s, _ = await call("POST", "/admin/hospitals/999999999/suspend", {"reason": "x"})
    check("없는 병원 정지 404", s == 404, s)
    s, d = await call("POST", f"/admin/hospitals/{h['h2']}/resume")
    check("11. 병원 정지 해제 200 liftedAt", s == 200 and d["liftedAt"] is not None, (s, d))
    s, d = await call("GET", "/admin/hospitals", q="[ADMINTEST]", suspended="false")
    check("11. 해제 후 suspended=false 목록에 3곳", s == 200 and d["totalCount"] == 3, d)
    s, _ = await call("POST", f"/admin/hospitals/{h['h2']}/resume")
    check("10. 정지 중 아닌 병원 해제 409", s == 409, s)
    logs = await scalar("select string_agg(action, ',' order by id) from member_action_logs "
                        "where target_type='hospital' and target_id=:i", i=h["h2"])
    check("DB: 병원 정지·해제 처리 기록 suspend,resume", logs == "suspend,resume", logs)

    # 10. 의사 정지 중복·해제
    s, d = await call("POST", f"/admin/doctors/{u['doc_b'].id}/suspend", {"reason": "면허 확인"})
    check("의사 정지 200", s == 200 and d["targetType"] == "doctor", (s, d))
    s, _ = await call("POST", f"/admin/doctors/{u['doc_b'].id}/suspend", {"reason": "면허 확인"})
    check("10. 같은 의사 두 번 정지 409", s == 409, s)
    s, _ = await call("POST", f"/admin/doctors/{u['patient'].id}/suspend", {"reason": "x"})
    check("의사 아닌 회원 정지 404", s == 404, s)
    s, _ = await call("POST", f"/admin/doctors/{u['doc_b'].id}/resume")
    check("의사 정지 해제 200", s == 200, s)
    s, _ = await call("POST", f"/admin/doctors/{u['doc_b'].id}/resume")
    check("10. 정지 중 아닌 의사 해제 409", s == 409, s)
    active = await scalar("select count(*) from suspensions where target_type='doctor' and target_id=:i", i=u["doc_b"].id)
    check("DB: 정지 기록은 지우지 않고 남음 (1행, 해제됨)", active == 1, active)

    # 12. 오너 재지정 (규칙 확인. 실제 교체와 이전 오너 403은 ⑤ 끝에서)
    s, _ = await call("PUT", f"/admin/hospitals/{h['h1']}/owner", {"doctorId": u["doc_b"].id})
    check("12. 다른 병원 의사를 오너로 지정 400", s == 400, s)
    s, _ = await call("PUT", "/admin/hospitals/999999999/owner", {"doctorId": u["doc_b"].id})
    check("C11 없는 병원 404", s == 404, s)
    s, d = await call("PUT", f"/admin/hospitals/{h['h3']}/owner", {"doctorId": u["ap1"].id})
    check("C11 이미 그 병원 오너 -> 200 그대로", s == 200 and d["ownerId"] == u["ap1"].id, (s, d))
    s, _ = await call("POST", f"/admin/doctors/{u['doc_a2'].id}/suspend", {"reason": "x"})
    s, _ = await call("PUT", f"/admin/hospitals/{h['h1']}/owner", {"doctorId": u["doc_a2"].id})
    check("C11 정지된 의사를 오너로 지정 400", s == 400, s)
    await call("POST", f"/admin/doctors/{u['doc_a2'].id}/resume")

    # ================= ⑤ 오너 API (/doctor/hospital/*) =================
    s, d = await call("POST", "/doctor/verifications", body("h2", 6), cookies=AP[6])
    data["v_doc_h2"] = d and d["id"]
    s, d = await call("POST", "/doctor/verifications", body("h1", 2), cookies=AP[2])
    data["v_doc_h1_b"] = d and d["id"]
    s, d = await call("POST", "/doctor/verifications", body("h1", 7), cookies=AP[7])
    data["v_owner_h1"] = d and d["id"]
    async with AsyncSessionLocal() as db:  # 오너 신청이 오너 병원에 있는 상황을 DB로 만든다 (API로는 409라 생길 수 없음)
        from sqlalchemy import text
        await db.execute(text("insert into owner_applications values (:i, 'verifications/x/e.pdf')"), {"i": data["v_owner_h1"]})
        await db.commit()

    for who, ck in (("일반 의사", A2), ("다른 병원 의사", B), ("환자", P), ("관리자(의사 아님)", ADMIN)):
        s, _ = await call("GET", "/doctor/hospital/verifications", cookies=ck)
        check(f"7. 오너 아닌 {who}: /doctor/hospital/verifications 403", s == 403, s)
    s, _ = await call("GET", "/doctor/hospital/doctors", cookies=A2)
    check("7. 오너 아닌 의사: /doctor/hospital/doctors 403", s == 403, s)

    s, d = await call("GET", "/doctor/hospital/verifications", cookies=OWNER)
    ids = [x["id"] for x in (d or {}).get("items", [])]
    check("B1 신청 목록: 자기 병원 pending doctor 신청만 (오너 신청·다른 병원 제외), 페이지 형식",
          s == 200 and ids == [data["v_doc_h1"], data["v_doc_h1_b"]] and d["totalCount"] == 2, d)
    s, d = await call("GET", "/doctor/hospital/verifications", cookies=OWNER, limit=1, offset=1)
    check("B1 offset·limit", s == 200 and [x["id"] for x in d["items"]] == [data["v_doc_h1_b"]] and d["totalPages"] == 2, d)

    s, d = await call("GET", f"/doctor/hospital/verifications/{data['v_doc_h1']}", cookies=OWNER)
    check("B2 신청 상세: verification + history 배열, hospital 없음",
          s == 200 and d["verification"]["id"] == data["v_doc_h1"] and d["history"] == [] and d["hospital"] is None, d)
    s, _ = await call("GET", f"/doctor/hospital/verifications/{data['v_doc_h2']}", cookies=OWNER)
    check("6. 다른 병원 신청 상세 404", s == 404, s)
    s, _ = await call("POST", f"/doctor/hospital/verifications/{data['v_doc_h2']}/approve", cookies=OWNER)
    check("6. 다른 병원 신청 승인 404", s == 404, s)
    st = await scalar("select status from doctor_verifications where id = :i", i=data["v_doc_h2"])
    check("6. DB: 다른 병원 신청은 그대로 pending", str(st).endswith("pending"), st)
    s, _ = await call("POST", f"/doctor/hospital/verifications/{data['v_owner_h1']}/approve", cookies=OWNER)
    check("오너 신청을 오너가 승인 -> 403", s == 403, s)
    s, _ = await call("POST", "/doctor/hospital/verifications/999999999/approve", cookies=OWNER)
    check("없는 신청 승인 404", s == 404, s)

    ap3 = u["ap3"].id
    s, d = await call("POST", f"/doctor/hospital/verifications/{data['v_doc_h1']}/approve", cookies=OWNER)
    check("5. 오너가 자기 병원 일반 신청 승인 200", s == 200 and d["status"] == "approved", (s, d))
    role = await scalar("select role from users where id = :i", i=ap3)
    prof = await scalar("select hospital_id from doctor_profiles where user_id = :i", i=ap3)
    rb = await scalar("select coalesce(reviewed_by, -1) from doctor_verifications where id = :i", i=data["v_doc_h1"])
    logs = await scalar("select count(*) from member_action_logs where target_type='verification' and target_id=:i "
                        "and actor_type='owner' and actor_user_id=:o and action='approve'",
                        i=data["v_doc_h1"], o=u["owner_a"].id)
    noti = await scalar("select count(*) from notifications where user_id=:i and notification_type='system'", i=ap3)
    check("5. DB: role=doctor, 프로필(h1), reviewed_by NULL, 처리 기록 actor_type=owner, 알림 1건",
          str(role).endswith("doctor") and prof == h["h1"] and rb == -1 and logs == 1 and noti == 1,
          (role, prof, rb, logs, noti))
    s, _ = await call("POST", f"/doctor/hospital/verifications/{data['v_doc_h1']}/approve", cookies=OWNER)
    check("이미 처리된 신청 승인 409", s == 409, s)

    s, _ = await call("POST", f"/doctor/hospital/verifications/{data['v_doc_h1_b']}/reject", {"rejectReason": ""}, cookies=OWNER)
    check("B4 빈 반려 사유 422", s == 422, s)
    s, d = await call("POST", f"/doctor/hospital/verifications/{data['v_doc_h1_b']}/reject",
                      {"rejectReason": "재직 확인 불가"}, cookies=OWNER)
    check("B4 오너 반려 200 rejected", s == 200 and d["status"] == "rejected", (s, d))
    reason = await scalar("select reason from member_action_logs where target_id=:i and action='reject' and actor_type='owner'",
                          i=data["v_doc_h1_b"])
    check("B4 DB: 처리 기록 actor_type=owner, reason", reason == "재직 확인 불가", reason)
    s, _ = await call("POST", f"/doctor/hospital/verifications/{data['v_doc_h1_b']}/reject", {"rejectReason": "x"}, cookies=OWNER)
    check("이미 처리된 신청 반려 409", s == 409, s)
    s, d = await call("GET", "/doctor/hospital/verifications", cookies=OWNER, status="rejected")
    check("B1 status=rejected", s == 200 and [x["id"] for x in d["items"]] == [data["v_doc_h1_b"]], d)

    s, d = await call("GET", "/doctor/hospital/doctors", cookies=OWNER)
    docs = {x["doctorId"]: x for x in (d or {}).get("items", [])}
    check("B5 소속 의사 목록: 오너·h1의사·새 의사 3명, isOwner는 오너만",
          s == 200 and d["totalCount"] == 3 and set(docs) == {u["owner_a"].id, u["doc_a2"].id, ap3}
          and docs[u["owner_a"].id]["isOwner"] is True and docs[u["doc_a2"].id]["isOwner"] is False
          and all(x["isSuspended"] is False and x["joinedAt"] for x in docs.values()), d)

    # 9. 의사 정지 -> 오너의 의사 목록 isSuspended, 오너 본인 정지 -> /doctor/hospital/* 403, 해제 -> 200
    await call("POST", f"/admin/doctors/{u['doc_a2'].id}/suspend", {"reason": "면허 확인"})
    s, d = await call("GET", "/doctor/hospital/doctors", cookies=OWNER)
    flags = {x["doctorId"]: x["isSuspended"] for x in d["items"]}
    check("9. 의사 정지 -> 오너의 의사 목록에서 그 의사만 isSuspended=true",
          s == 200 and flags[u["doc_a2"].id] is True and flags[u["owner_a"].id] is False, d)
    await call("POST", f"/admin/doctors/{u['doc_a2'].id}/resume")
    s, _ = await call("POST", f"/admin/doctors/{u['owner_a'].id}/suspend", {"reason": "확인 중"})
    s1, _ = await call("GET", "/doctor/hospital/verifications", cookies=OWNER)
    s2, _ = await call("GET", "/doctor/hospital/doctors", cookies=OWNER)
    check("9. 오너 본인 정지 -> /doctor/hospital/* 403", s == 200 and s1 == 403 and s2 == 403, (s, s1, s2))
    r = await c.get("/doctor/patients", cookies=OWNER)
    check("9. 정지된 오너는 의사 API(환자 목록)도 403 DOCTOR_SUSPENDED (get_current_doctor)",
          r.status_code == 403 and r.json().get("detail", "").startswith("DOCTOR_SUSPENDED"), (r.status_code, r.text))
    await call("POST", f"/admin/doctors/{u['owner_a'].id}/resume")
    s, _ = await call("GET", "/doctor/hospital/verifications", cookies=OWNER)
    check("9. 오너 정지 해제 -> 다시 200", s == 200, s)
    await call("POST", f"/admin/hospitals/{h['h1']}/suspend", {"reason": "병원 점검"})
    s, _ = await call("GET", "/doctor/hospital/verifications", cookies=OWNER)
    check("9. 오너 병원 정지 -> /doctor/hospital/* 403", s == 403, s)
    await call("POST", f"/admin/hospitals/{h['h1']}/resume")
    s, _ = await call("GET", "/doctor/hospital/verifications", cookies=OWNER)
    check("9. 병원 정지 해제 -> 다시 200", s == 200, s)

    # 12. 오너 재지정: 같은 병원 의사 지정 200, 이전 오너 403, 새 오너 200
    s, d = await call("PUT", f"/admin/hospitals/{h['h1']}/owner", {"doctorId": u["doc_a2"].id})
    check("12. 같은 병원 의사를 오너로 재지정 200", s == 200 and d["ownerId"] == u["doc_a2"].id, (s, d))
    owner = await scalar("select user_id from hospital_owners where hospital_id = :h", h=h["h1"])
    cnt = await scalar("select count(*) from hospital_owners where hospital_id = :h", h=h["h1"])
    log = await scalar("select count(*) from member_action_logs where target_type='hospital' and target_id=:h "
                       "and action='assign_owner' and actor_type='admin'", h=h["h1"])
    check("12. DB: hospital_owners 1행(새 오너), 처리 기록 assign_owner 1건",
          owner == u["doc_a2"].id and cnt == 1 and log == 1, (owner, cnt, log))
    s, _ = await call("GET", "/doctor/hospital/verifications", cookies=OWNER)
    check("12. 이전 오너 /doctor/hospital/* 403", s == 403, s)
    s, _ = await call("GET", "/doctor/hospital/verifications", cookies=A2)
    check("12. 새 오너 /doctor/hospital/* 200", s == 200, s)
    s, d = await call("GET", "/admin/hospitals", q="오너병원")
    check("12. 관리자 병원 목록 ownerId = 새 오너", s == 200 and d["items"][0]["ownerId"] == u["doc_a2"].id, d)


async def main() -> int:
    async with app.router.lifespan_context(app):
        async with AsyncSessionLocal() as db:
            await seed_module.reset(db)
            data = await seed_module.seed(db)
        try:
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=120) as client:
                await run(client, data)
        except Exception as e:  # 테스트 코드 자체가 깨져도 정리는 한다
            import traceback
            traceback.print_exc()
            check("테스트 실행 중 예외", False, repr(e))
        finally:
            async with AsyncSessionLocal() as db:
                await seed_module.reset(db)
            print("\n정리: 관리자 테스트 데이터 삭제")

    failed = [r for r in results if not r[1]]
    print(f"\n결과: {len(results) - len(failed)}/{len(results)} 통과, 실패 {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
