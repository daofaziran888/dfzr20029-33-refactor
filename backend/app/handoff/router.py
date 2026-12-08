"""诊断移交 HTTP 接口：发行记录、构建、协作单、授权、仲裁、受众分包与审计。

同一组路由同时挂载在 /api/handoff、/api/collab、/api/diagnostic 三个前缀下，
方便协作脚本按不同术语接入；行为与数据完全一致。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Header, Query, Request
from fastapi.responses import Response

from app.handoff.service import HandoffError, handoff_service

router = APIRouter(tags=["诊断移交-对外协作"])


def _error(exc: HandoffError):
    from fastapi import HTTPException
    raise HTTPException(status_code=exc.status_code, detail={
        "code": exc.code, "message": exc.message, **exc.extra})


def _q(request: Request, *names: str) -> str | None:
    for name in names:
        value = request.query_params.get(name)
        if value is not None and value != "":
            return value
    return None


def _token_from(request: Request, query_token: str | None) -> str | None:
    if query_token:
        return query_token
    for alias in ("token", "auth_token", "authorization_token", "credential_token",
                  "receipt_token", "access_token"):
        value = request.query_params.get(alias)
        if value:
            return value
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-handoff-token") or request.headers.get("x-auth-token")


def _json_body(body: dict[str, Any] | None) -> dict[str, Any]:
    return body or {}


# ---------------------------------------------------------------------------
# 目录 / 重置 / 完整性
# ---------------------------------------------------------------------------

@router.get("")
@router.get("/")
def catalog():
    return handoff_service.catalog()


@router.get("/catalog")
def catalog_alias():
    return handoff_service.catalog()


@router.post("/reset")
def reset_scenario():
    return handoff_service.reset()


@router.get("/integrity")
def integrity():
    return handoff_service.integrity_report()


# ---------------------------------------------------------------------------
# 发行记录
# ---------------------------------------------------------------------------

@router.get("/releases")
@router.get("/release")
def list_releases():
    return handoff_service.list_releases()


@router.post("/releases")
def create_release(body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.create_release(_json_body(body))
    except HandoffError as exc:
        _error(exc)


@router.get("/releases/{key}")
@router.get("/release/{key}")
def get_release(key: str):
    try:
        return handoff_service.release_detail(key)
    except HandoffError as exc:
        _error(exc)


@router.get("/releases/{key}/sources")
@router.get("/release/{key}/sources")
def list_sources(key: str, include_content: bool = Query(default=False)):
    try:
        return handoff_service.list_source_entries(key, include_content=include_content)
    except HandoffError as exc:
        _error(exc)


@router.get("/releases/{key}/sources/{entry_id}/content")
def source_content(key: str, entry_id: str):
    try:
        return handoff_service.get_source_content(key, entry_id)
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/builds")
@router.post("/release/{key}/builds")
def run_builds(key: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        kinds = body.get("kinds") or body.get("build_kinds")
        return handoff_service.build_release(key, kinds=kinds)
    except HandoffError as exc:
        _error(exc)


@router.get("/releases/{key}/builds")
def list_builds(key: str):
    try:
        rel = handoff_service.get_release(key)
        return {"release_no": rel["release_no"], "version": rel["version"],
                "source_digest": rel["source_digest"],
                "builds": handoff_service._build_summaries(rel["id"])}
    except HandoffError as exc:
        _error(exc)


@router.get("/builds/{build_id}")
def get_build(build_id: str, include_map: bool = Query(default=False)):
    try:
        bundle = handoff_service._load_build_bundle(build_id)
        result = {k: v for k, v in bundle.items() if k != "artifacts"}
        result["artifacts"] = [
            {k: v for k, v in a.items() if k != "data"} for a in bundle["artifacts"]]
        if include_map and bundle.get("diagnostic_map"):
            result["diagnostic_map"] = bundle["diagnostic_map"]
        return result
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/rollback")
@router.post("/release/{key}/rollback")
def rollback_release(key: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.rollback(key, _json_body(body))
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/reopen")
@router.post("/release/{key}/reopen")
def reopen_release(key: str):
    try:
        return handoff_service.reopen_release_tickets(key)
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/service-control")
def service_control(key: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        rel = handoff_service.get_release(key)
        audience = body.get("side") or body.get("audience") or "oem"
        tickets = handoff_service.list_tickets(release=rel["id"])["items"]
        target = next((t for t in tickets if t["audience"] == audience), tickets[0] if tickets else None)
        if not target:
            raise HandoffError(404, "TICKET_NOT_FOUND", "该发布下没有协作单")
        return handoff_service.set_ticket_service(target["id"], body.get("state", "stopped"),
                                                   side=audience)
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/rounds/approve")
def approve_round(key: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.approve_round(
            key, approved_by=body.get("approved_by") or body.get("approver") or "user",
            quota=int(body.get("quota", 1)))
    except HandoffError as exc:
        _error(exc)


@router.get("/releases/{key}/slot")
def slot(key: str):
    try:
        return handoff_service.get_slot(key)
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/claims")
@router.post("/release/{key}/claims")
def create_claim(key: str, request: Request, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        token = _token_from(request, body.get("token"))
        return handoff_service.create_claim(key, _json_body(body), header_token=token)
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/arbitrate")
@router.post("/releases/{key}/allocate")
@router.post("/releases/{key}/slot/allocate")
def arbitrate(key: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.allocate(key, body.get("round_id"))
    except HandoffError as exc:
        _error(exc)


# ---------------------------------------------------------------------------
# 协作单
# ---------------------------------------------------------------------------

@router.get("/tickets")
def list_tickets(request: Request):
    return handoff_service.list_tickets(
        release=_q(request, "release", "release_no", "version"),
        audience=_q(request, "audience", "受众"),
        status=_q(request, "status"))


@router.post("/tickets")
def create_ticket(body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.create_ticket(_json_body(body))
    except HandoffError as exc:
        _error(exc)


@router.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: str):
    try:
        return handoff_service.get_ticket(ticket_id)
    except HandoffError as exc:
        _error(exc)


@router.get("/tickets/{ticket_id}/ranges")
def ticket_ranges(ticket_id: str):
    try:
        return handoff_service.ticket_ranges(ticket_id)
    except HandoffError as exc:
        _error(exc)


@router.post("/tickets/{ticket_id}/reopen")
def reopen_ticket(ticket_id: str):
    try:
        return {"ok": True, "ticket": handoff_service.get_ticket(handoff_service.reopen_ticket(ticket_id))}
    except HandoffError as exc:
        _error(exc)


@router.post("/tickets/{ticket_id}/stop")
def stop_ticket(ticket_id: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.set_ticket_service(ticket_id, "stopped",
                                                  side=body.get("side"))
    except HandoffError as exc:
        _error(exc)


@router.post("/tickets/{ticket_id}/start")
def start_ticket(ticket_id: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.set_ticket_service(ticket_id, "running",
                                                  side=body.get("side"))
    except HandoffError as exc:
        _error(exc)


@router.post("/tickets/{ticket_id}/service")
def ticket_service(ticket_id: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.set_ticket_service(ticket_id, body.get("state", "stopped"),
                                                  side=body.get("side"))
    except HandoffError as exc:
        _error(exc)


@router.post("/tickets/{ticket_id}/countersign")
def countersign_ticket(ticket_id: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.countersign_ticket(ticket_id, _json_body(body))
    except HandoffError as exc:
        _error(exc)


@router.post("/tickets/{ticket_id}/continue")
def continue_ticket(ticket_id: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.continue_ticket(ticket_id, _json_body(body))
    except HandoffError as exc:
        _error(exc)


@router.post("/tickets/{ticket_id}/export")
def export_ticket(ticket_id: str, request: Request, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        ticket = handoff_service.get_ticket(ticket_id)
        payload = dict(body)
        payload.setdefault("release", ticket["release_no"])
        payload.setdefault("ticket_id", ticket_id)
        payload.setdefault("audience", ticket["audience"])
        token = _token_from(request, payload.get("token"))
        return handoff_service.create_delivery(payload, header_token=token)
    except HandoffError as exc:
        _error(exc)


@router.get("/tickets/{ticket_id}/package")
def ticket_package(ticket_id: str, request: Request, token: str | None = Query(default=None)):
    try:
        ticket = handoff_service.get_ticket(ticket_id)
        payload = {"release": ticket["release_no"], "ticket_id": ticket_id,
                   "audience": ticket["audience"]}
        presented = _token_from(request, token)
        delivery = handoff_service.create_delivery(payload, header_token=presented)
        filename, data, _meta = handoff_service.download_delivery(delivery["id"], presented)
        return _zip_response(filename, data, delivery["sha256"], delivery["source_body_count"])
    except HandoffError as exc:
        _error(exc)


# ---------------------------------------------------------------------------
# 授权 / 领取
# ---------------------------------------------------------------------------

@router.get("/authorizations")
def list_authorizations():
    return handoff_service.list_authorizations()


@router.post("/authorizations")
def create_authorization(body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.create_authorization(_json_body(body))
    except HandoffError as exc:
        _error(exc)


@router.post("/authorizations/{auth_id}/revoke")
def revoke_authorization(auth_id: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.revoke_authorization(
            auth_id, reason=body.get("reason") or "authorization_revoked",
            actor=body.get("actor") or "user")
    except HandoffError as exc:
        _error(exc)


@router.get("/claims")
def list_claims(request: Request):
    slot_key = _q(request, "release", "release_no", "version")
    if slot_key:
        return handoff_service.get_slot(slot_key)
    return {"items": handoff_service.store.fetchall("SELECT * FROM h_claims ORDER BY seq ASC")}


@router.get("/claims/{claim_id}")
def get_claim(claim_id: str):
    row = handoff_service.store.fetchone("SELECT * FROM h_claims WHERE id=?", (claim_id,))
    if not row:
        from fastapi import HTTPException
        raise HTTPException(404, detail={"code": "CLAIM_NOT_FOUND", "message": f"领取记录 {claim_id} 不存在"})
    return handoff_service._claim_dict(row)


@router.post("/claims/{claim_id}/revoke")
def revoke_claim(claim_id: str, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.revoke_claim(claim_id, reason=body.get("reason") or "claim_right_revoked")
    except HandoffError as exc:
        _error(exc)


@router.get("/credentials")
def list_credentials():
    rows = handoff_service.store.fetchall("SELECT id, release_id, round_id, ticket_id, claim_id, "
                                          "status, created_at FROM h_credentials ORDER BY created_at ASC")
    return {"items": rows, "total": len(rows)}


# ---------------------------------------------------------------------------
# 交付 / 下载 / 支持清单 / 审计
# ---------------------------------------------------------------------------

@router.post("/deliveries")
@router.post("/packages/export")
def create_delivery(request: Request, body: dict[str, Any] = Body(default_factory=dict)):
    try:
        token = _token_from(request, body.get("token"))
        return handoff_service.create_delivery(_json_body(body), header_token=token)
    except HandoffError as exc:
        _error(exc)


@router.get("/deliveries")
@router.get("/packages")
def list_deliveries(request: Request):
    return handoff_service.list_deliveries(
        release=_q(request, "release", "release_no", "version"),
        ticket=_q(request, "ticket_id", "ticket"),
        audience=_q(request, "audience", "受众"),
        kind=_q(request, "package_kind", "kind"))


@router.get("/deliveries/{delivery_id}")
def get_delivery(delivery_id: str):
    try:
        return handoff_service.get_delivery(delivery_id)
    except HandoffError as exc:
        _error(exc)


def _zip_response(filename: str, data: bytes, sha: str | None = None,
                  source_body_count: int | None = None) -> Response:
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if sha:
        headers["X-Package-Sha256"] = sha
    if source_body_count is not None:
        headers["X-Source-Body-Count"] = str(source_body_count)
    return Response(content=data, media_type="application/zip", headers=headers)


@router.get("/deliveries/{delivery_id}/download")
def download_delivery(delivery_id: str, request: Request, token: str | None = Query(default=None)):
    try:
        presented = _token_from(request, token)
        filename, data, meta = handoff_service.download_delivery(delivery_id, presented)
        return _zip_response(filename, data, meta.get("sha256"), meta.get("source_body_count"))
    except HandoffError as exc:
        _error(exc)


@router.get("/receipts/{receipt_token}/download")
def download_receipt(receipt_token: str, request: Request, token: str | None = Query(default=None)):
    try:
        presented = _token_from(request, token)
        filename, data, meta = handoff_service.download_by_receipt(receipt_token, presented)
        return _zip_response(filename, data, meta.get("sha256"), meta.get("source_body_count"))
    except HandoffError as exc:
        _error(exc)


@router.get("/package/download")
@router.get("/packages/export")
def package_download(request: Request,
                     release: str | None = Query(default=None),
                     audience: str | None = Query(default=None),
                     ticket_id: str | None = Query(default=None),
                     token: str | None = Query(default=None)):
    """便捷导出：按查询参数现场生成所选受众包并回写支持清单后下载。"""
    try:
        payload: dict[str, Any] = {}
        if release:
            payload["release"] = release
        if audience:
            payload["audience"] = audience
        if ticket_id:
            payload["ticket_id"] = ticket_id
        presented = _token_from(request, token)
        delivery = handoff_service.create_delivery(payload, header_token=presented)
        filename, data, _meta = handoff_service.download_delivery(delivery["id"], presented)
        return _zip_response(filename, data, delivery["sha256"], delivery["source_body_count"])
    except HandoffError as exc:
        _error(exc)


@router.get("/releases/{key}/package")
@router.get("/releases/{key}/packages")
def release_package(key: str, request: Request,
                    audience: str | None = Query(default=None),
                    ticket_id: str | None = Query(default=None),
                    token: str | None = Query(default=None)):
    """发布号路径下的受众包导出（与 /package/download 同一契约）。"""
    try:
        payload: dict[str, Any] = {"release": key}
        if audience:
            payload["audience"] = audience
        if ticket_id:
            payload["ticket_id"] = ticket_id
        presented = _token_from(request, token)
        delivery = handoff_service.create_delivery(payload, header_token=presented)
        filename, data, _meta = handoff_service.download_delivery(delivery["id"], presented)
        return _zip_response(filename, data, delivery["sha256"], delivery["source_body_count"])
    except HandoffError as exc:
        _error(exc)


@router.post("/releases/{key}/packages")
def create_release_package(key: str, request: Request, body: dict[str, Any] = Body(default_factory=dict)):
    """在发布号路径下创建受众交付并回写支持清单。"""
    try:
        payload = dict(body)
        payload["release"] = key
        token = _token_from(request, body.get("token"))
        return handoff_service.create_delivery(payload, header_token=token)
    except HandoffError as exc:
        _error(exc)


@router.get("/support-items")
@router.get("/support-list")
def support_items(request: Request):
    return handoff_service.list_support_items(
        audience=_q(request, "audience", "受众"),
        release=_q(request, "release", "release_no", "version"),
        ticket=_q(request, "ticket_id", "ticket"))


@router.post("/support-items")
def add_support_item(body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.add_support_item(_json_body(body))
    except HandoffError as exc:
        _error(exc)


@router.get("/audit")
def audit_log(request: Request):
    return handoff_service.list_audit(
        release=_q(request, "release", "release_no", "version"),
        ticket=_q(request, "ticket_id", "ticket"),
        action=_q(request, "action"))


# ---------------------------------------------------------------------------
# 支持清单的独立前缀 /api/support（交付结果回写，每项带独立受众）
# ---------------------------------------------------------------------------

support_router = APIRouter(tags=["支持清单"])


@support_router.get("/items")
@support_router.get("/list")
def support_items_alias(request: Request):
    return handoff_service.list_support_items(
        audience=_q(request, "audience", "受众"),
        release=_q(request, "release", "release_no", "version"),
        ticket=_q(request, "ticket_id", "ticket"))


@support_router.post("/items")
def add_support_item_alias(body: dict[str, Any] = Body(default_factory=dict)):
    try:
        return handoff_service.add_support_item(_json_body(body))
    except HandoffError as exc:
        _error(exc)
