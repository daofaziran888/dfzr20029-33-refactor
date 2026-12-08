"""对外诊断移交（handoff）端到端场景测试。

按任务叙述完整回放：
1. 同一版本 14 个源码条目的默认/诊断双构建与关联；
2. 两份协作单同时领取唯一私有诊断凭据，发布服务仲裁先到单；
3. 对外包零源码正文、私件 14 条正文、按单分别打包导出；
4. 停一侧服务 → 回滚 → 重开两单 → 核对实际定位范围与继续补核方；
5. 撤领取权/收授权后旧签收不能恢复私件，公开件读取范围不变；
6. 版本缺失严格 404，不跨版本充数；重复导出受众隔离。
"""
from __future__ import annotations

import io
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.handoff import fixtures, packages
from app.handoff.service import handoff_service
from app.main import app


@pytest.fixture()
def client(tmp_path):
    from app.handoff.store import DEFAULT_DB
    handoff_service.rebind_database(str(tmp_path / "handoff.sqlite3"))
    handoff_service.reset()
    test_client = TestClient(app)
    try:
        yield test_client
    finally:
        # 还原全局单例指向默认库，避免与同会话其它测试互相干扰。
        handoff_service.rebind_database(str(DEFAULT_DB))


def _zip_json(blob: bytes, name: str) -> dict:
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        return __import__("json").loads(zf.read(name).decode("utf-8"))


def _scan(blob: bytes):
    return packages.scan_zip_source_bodies(blob, fixtures.canonical_sources())


class TestCanonicalBuilds:
    def test_world_has_14_sources_and_correlated_builds(self, client):
        r = client.get("/api/handoff/releases/REL-2026-1208-01")
        assert r.status_code == 200
        d = r.json()
        assert d["version"] == "3.2.0"
        assert d["source_entries"]["count"] == 14
        paths = [e["path"] for e in d["source_entries"]["entries"]]
        assert len(set(paths)) == 14
        assert d["correlation"]["same_source"] is True
        assert d["correlation"]["default_build_id"] == "BUILD-DEFAULT-3.2.0"
        assert d["correlation"]["diagnostic_build_id"] == "BUILD-DIAG-3.2.0"
        assert d["fault"]["location"]["entry_id"] == "SRC-07"
        assert d["fault"]["location"]["start_line"] > 0
        assert d["compatible"]["version"] == "3.1.4"
        assert d["compatible"]["location"]["same_logical_location"] is True

    def test_alias_prefixes_share_state(self, client):
        for prefix in ("/api/handoff", "/api/collab", "/api/diagnostic"):
            assert client.get(f"{prefix}/releases").status_code == 200
            assert client.get(f"{prefix}/tickets").status_code == 200
        # 支持清单独立前缀与发布号路径包导出别名
        assert client.get("/api/support/items").status_code == 200
        assert client.get("/api/support/list", params={"audience": "external"}).status_code == 200
        r = client.get("/api/handoff/releases/REL-2026-1208-01/package",
                       params={"audience": "external"})
        assert r.status_code == 200 and "application/zip" in r.headers["content-type"]
        r2 = client.get("/api/handoff/packages/export",
                        params={"release": "REL-2026-1208-01", "audience": "external"})
        assert r2.status_code == 200

    def test_integrity_report_clean(self, client):
        r = client.get("/api/handoff/integrity")
        assert r.status_code == 200
        j = r.json()
        assert j["canonical_source_entries"] == 14
        assert j["all_external_zero_source_body"] is True
        assert j["violations"] == []


class TestExternalPackageZeroSource:
    def test_seeded_public_package_has_no_source_body(self, client):
        items = client.get("/api/handoff/support-items?audience=external").json()["items"]
        assert items, "支持清单应有基线公开交付项"
        delivery_id = items[0]["delivery_id"]
        r = client.get(f"/api/handoff/deliveries/{delivery_id}/download")
        assert r.status_code == 200
        assert "application/zip" in r.headers["content-type"]
        assert r.headers["X-Source-Body-Count"] == "0"
        blob = r.content
        scan = _scan(blob)
        assert scan["clean"], scan["leak_hits"][:5]
        manifest = _zip_json(blob, "MANIFEST.json")
        assert manifest["source_body_count"] == 0
        assert manifest["mapping_projection"]["entry_count"] == 14
        assert all("content" not in e for e in manifest["mapping_projection"]["entries"])
        # 资源摘要可对包内产物复算
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for res in manifest["resources"]:
                actual = packages.sha256_bytes(zf.read(res["path"]))
                assert actual == res["sha256"], res["path"]

    def test_external_export_is_audience_scoped_and_repeatable(self, client):
        r1 = client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "audience": "external"})
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        r_zip = client.get(d1["download_url"])
        assert r_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
            names = zf.namelist()
        assert not any(n.startswith("diagnostic/") for n in names)
        assert "MANIFEST.json" in names
        # 重复导出另一受众（维护投影），各自包内只含所选受众资料
        r2 = client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01",
            "ticket_id": fixtures.MAINT_TICKET_ID,
            "audience": "maintenance",
            "token": fixtures.MAINT_TOKEN,
        })
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["package_kind"] == "projection"  # 尚未仲裁，只有公众投影
        r_zip2 = client.get(d2["download_url"])
        assert r_zip2.status_code == 200
        scan = _scan(r_zip2.content)
        assert scan["clean"]
        with zipfile.ZipFile(io.BytesIO(r_zip2.content)) as zf:
            names2 = zf.namelist()
            assert "collaboration/compat-location.json" in names2


class TestArbitrationAndPrivateCredential:
    def _claim(self, client, ticket_id, token):
        return client.post(
            "/api/handoff/releases/REL-2026-1208-01/claims",
            json={"ticket_id": ticket_id, "token": token})

    def test_two_claims_one_credential_ordering(self, client):
        r_oem = self._claim(client, fixtures.OEM_TICKET_ID, fixtures.OEM_TOKEN)
        assert r_oem.status_code == 200, r_oem.text
        oem_alloc = r_oem.json()["allocation"]
        assert oem_alloc["winner"]["ticket_id"] == fixtures.OEM_TICKET_ID
        oem_cred = oem_alloc["winner"]["credential_token"]
        assert oem_cred.startswith("HCRED-")

        r_maint = self._claim(client, fixtures.MAINT_TICKET_ID, fixtures.MAINT_TOKEN)
        assert r_maint.status_code == 200, r_maint.text
        maint_alloc = r_maint.json()["allocation"]
        assert maint_alloc["winner"] is not None
        assert maint_alloc["winner"].get("already_awarded") is True
        assert [d["ticket_id"] for d in maint_alloc["deferred"]] == [fixtures.MAINT_TICKET_ID]

        slot = client.get("/api/handoff/releases/REL-2026-1208-01/slot").json()
        assert slot["quota"] == 1
        assert slot["credential_issued"] is True
        assert slot["winner"]["ticket_id"] == fixtures.OEM_TICKET_ID
        won = [c for c in slot["claims"] if c["status"] == "won"]
        deferred = [c for c in slot["claims"] if c["status"] == "deferred"]
        assert len(won) == 1 and len(deferred) == 1

        oem_ticket = client.get(f"/api/handoff/tickets/{fixtures.OEM_TICKET_ID}").json()
        maint_ticket = client.get(f"/api/handoff/tickets/{fixtures.MAINT_TICKET_ID}").json()
        assert oem_ticket["status"] == "claimed"
        assert oem_ticket["credential"]["id"]
        assert maint_ticket["status"] == "awaiting_countersign"
        assert maint_ticket["continuation"] == fixtures.MAINT_TICKET_ID
        # 维护单自动取得公众投影并回写支持清单（独立受众）
        sup = client.get("/api/handoff/support-items?audience=maintenance").json()["items"]
        assert any(i["ticket_id"] == fixtures.MAINT_TICKET_ID for i in sup)

    def test_private_package_contains_exactly_14_bodies_and_oem_downloads(self, client):
        self.test_two_claims_one_credential_ordering(client)
        slot = client.get("/api/handoff/releases/REL-2026-1208-01/slot").json()
        oem_cred = slot["winner"]["credential_token"]
        # OEM 用可验内部授权导出私有诊断包
        r = client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "ticket_id": fixtures.OEM_TICKET_ID,
            "audience": "oem", "token": fixtures.OEM_TOKEN})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["package_kind"] == "private"
        assert d["source_body_count"] == 14
        assert d["ticket_id"] == fixtures.OEM_TICKET_ID
        # 下载（用中标凭据令牌）
        rz = client.get(d["download_url"], params={"token": oem_cred})
        assert rz.status_code == 200, rz.text[:300]
        assert rz.headers["X-Source-Body-Count"] == "14"
        with zipfile.ZipFile(io.BytesIO(rz.content)) as zf:
            mp = __import__("json").loads(zf.read("diagnostic/diagnostic-map.json").decode())
            assert len(mp["sources"]) == 14
            assert all(s["content"] for s in mp["sources"])
            assert mp["hidden"] is True
            src_files = [n for n in zf.namelist() if n.startswith("diagnostic/sources/")]
            assert len(src_files) == 14
            check = zf.read("diagnostic/sources/SRC-07__src__views__CheckoutView.vue").decode()
            assert "form.coupon.trim()" in check
        # 维护单即使带自己的有效授权，本轮也只能拿到公众投影
        r2 = client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "ticket_id": fixtures.MAINT_TICKET_ID,
            "audience": "maintenance", "token": fixtures.MAINT_TOKEN})
        assert r2.status_code == 200
        assert r2.json()["package_kind"] == "projection"
        rz2 = client.get(r2.json()["download_url"])
        assert rz2.status_code == 200
        assert _scan(rz2.content)["clean"]

    def test_claim_without_token_rejected(self, client):
        r = client.post("/api/handoff/releases/REL-2026-1208-01/claims",
                        json={"ticket_id": fixtures.OEM_TICKET_ID})
        assert r.status_code == 401
        assert r.json()["detail"]["code"] == "CLAIM_TOKEN_REQUIRED"

    def test_concurrent_claims_issue_single_credential(self, client):
        def claim(ticket, token):
            from app.handoff.service import handoff_service as svc
            return svc.create_claim("REL-2026-1208-01",
                                     {"ticket_id": ticket, "token": token, "allocate": False})
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(claim, fixtures.OEM_TICKET_ID, fixtures.OEM_TOKEN)
            f2 = pool.submit(claim, fixtures.MAINT_TICKET_ID, fixtures.MAINT_TOKEN)
            c1, c2 = f1.result(), f2.result()
        # 显式仲裁前两张领取单均为 pending
        assert c1["claim"]["status"] == "pending"
        assert c2["claim"]["status"] == "pending"
        alloc = handoff_service.allocate("REL-2026-1208-01")
        slot = client.get("/api/handoff/releases/REL-2026-1208-01/slot").json()
        won = [c for c in slot["claims"] if c["status"] == "won"]
        assert len(won) == 1
        assert alloc["winner"]["ticket_id"] in (fixtures.OEM_TICKET_ID, fixtures.MAINT_TICKET_ID)


class TestRollbackReopenAudit:
    def test_stop_rollback_reopen_ranges_and_continuation(self, client):
        # 先完成仲裁与两单交付
        client.post("/api/handoff/releases/REL-2026-1208-01/claims",
                    json={"ticket_id": fixtures.OEM_TICKET_ID, "token": fixtures.OEM_TOKEN})
        client.post("/api/handoff/releases/REL-2026-1208-01/claims",
                    json={"ticket_id": fixtures.MAINT_TICKET_ID, "token": fixtures.MAINT_TOKEN})
        client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "ticket_id": fixtures.OEM_TICKET_ID,
            "audience": "oem", "token": fixtures.OEM_TOKEN})
        client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "ticket_id": fixtures.MAINT_TICKET_ID,
            "audience": "maintenance", "token": fixtures.MAINT_TOKEN})

        # 停一侧服务（维护侧）
        r = client.post(f"/api/handoff/tickets/{fixtures.MAINT_TICKET_ID}/stop", json={"side": "maintenance"})
        assert r.status_code == 200 and r.json()["service_state"] == "stopped"
        assert client.get(f"/api/handoff/tickets/{fixtures.MAINT_TICKET_ID}").json()["service_state"] == "stopped"

        # 回滚到兼容发布 3.1.4
        r = client.post("/api/handoff/releases/REL-2026-1208-01/rollback",
                        json={"to": fixtures.COMPAT_RELEASE_NO, "reason": "前端故障回滚"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "rolled_back"
        rel = client.get("/api/handoff/releases/REL-2026-1208-01").json()
        assert rel["status"] == "rolled_back"
        assert rel["rollback_to"] == fixtures.COMPAT_RELEASE_NO

        # 回滚后重开两份协作单
        r = client.post("/api/handoff/releases/REL-2026-1208-01/reopen")
        assert r.status_code == 200, r.text
        reopened = {t["id"]: t["status"] for t in r.json()["tickets"]}
        assert reopened[fixtures.OEM_TICKET_ID] == "reopened"
        assert reopened[fixtures.MAINT_TICKET_ID] == "reopened"

        # 分别查询实际取得的源码定位范围
        oem_ranges = client.get(f"/api/handoff/tickets/{fixtures.OEM_TICKET_ID}/ranges").json()
        maint_ranges = client.get(f"/api/handoff/tickets/{fixtures.MAINT_TICKET_ID}/ranges").json()
        assert oem_ranges["has_private_credential"] is True
        assert any(x["path"].endswith("CheckoutView.vue") and x.get("obtained_via") == "private-diagnostic-map"
                   for x in oem_ranges["obtained_ranges"])
        assert any(x.get("version") == "3.1.4" for x in maint_ranges["obtained_ranges"])
        # 谁继续补核：未拿到私件的维护单
        detail = client.get("/api/handoff/releases/REL-2026-1208-01").json()
        assert detail["follow_up"]["continuation_ticket_id"] == fixtures.MAINT_TICKET_ID

        # 审计仍能查到交付的是 3.2.0 哪个包
        audit = client.get("/api/handoff/audit", params={"action": "delivery_created"}).json()["items"]
        versions = {(e["detail"].get("version"), e["detail"].get("package_kind"),
                     e["detail"].get("ticket_id")) for e in audit}
        assert ("3.2.0", "private", fixtures.OEM_TICKET_ID) in versions
        assert ("3.2.0", "projection", fixtures.MAINT_TICKET_ID) in versions
        actions = {e["action"] for e in client.get("/api/handoff/audit").json()["items"]}
        assert "release_rolled_back" in actions and "ticket_reopened" in actions

    def test_rollback_to_missing_version_rejected(self, client):
        r = client.post("/api/handoff/releases/REL-2026-1208-01/rollback",
                        json={"to": "9.9.9-nonexistent"})
        assert r.status_code == 404
        assert r.json()["detail"]["code"] == "RELEASE_NOT_FOUND"


class TestRevocationAndReceipts:
    def _setup_winner_private_delivery(self, client):
        client.post("/api/handoff/releases/REL-2026-1208-01/claims",
                    json={"ticket_id": fixtures.OEM_TICKET_ID, "token": fixtures.OEM_TOKEN})
        client.post("/api/handoff/releases/REL-2026-1208-01/claims",
                    json={"ticket_id": fixtures.MAINT_TICKET_ID, "token": fixtures.MAINT_TOKEN})
        d = client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "ticket_id": fixtures.OEM_TICKET_ID,
            "audience": "oem", "token": fixtures.OEM_TOKEN}).json()
        return d

    def test_revoke_loser_claim_keeps_private_with_winner(self, client):
        d = self._setup_winner_private_delivery(client)
        slot = client.get("/api/handoff/releases/REL-2026-1208-01/slot").json()
        maint_claim = next(c for c in slot["claims"] if c["ticket_id"] == fixtures.MAINT_TICKET_ID)
        r = client.post(f"/api/handoff/claims/{maint_claim['id']}/revoke", json={"reason": "撤掉一个领取权"})
        assert r.status_code == 200
        # 中标 OEM 的私件仍可凭其授权下载，且归属仍是 OEM 单
        rz = client.get(d["download_url"], params={"token": fixtures.OEM_TOKEN})
        assert rz.status_code == 200
        assert rz.headers["X-Source-Body-Count"] == "14"
        deliveries = client.get("/api/handoff/deliveries", params={"kind": "private"}).json()["items"]
        assert len(deliveries) == 1
        assert deliveries[0]["ticket_id"] == fixtures.OEM_TICKET_ID
        # 被撤的维护单仍只能下载公开投影
        maint_d = client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "ticket_id": fixtures.MAINT_TICKET_ID,
            "audience": "maintenance", "token": fixtures.MAINT_TOKEN})
        assert maint_d.json()["package_kind"] == "projection"

    def test_revoke_authorization_blocks_old_receipt_and_private(self, client):
        d = self._setup_winner_private_delivery(client)
        receipt = d["receipt_token"]
        cred_token = client.get(f"/api/handoff/tickets/{fixtures.OEM_TICKET_ID}").json()["credential"]["token"]
        # 中断前持有的签收/凭据在授权收回前可下载
        assert client.get(d["download_url"], params={"token": cred_token}).status_code == 200
        assert client.get(f"/api/handoff/receipts/{receipt}/download").status_code == 200

        r = client.post(f"/api/handoff/authorizations/{fixtures.OEM_AUTH_ID}/revoke",
                        json={"reason": "授权收回"})
        assert r.status_code == 200 and r.json()["status"] == "revoked"

        # 旧凭据/旧签收都不能恢复私有副本
        r1 = client.get(d["download_url"], params={"token": cred_token})
        assert r1.status_code == 403
        assert r1.json()["detail"]["code"] in ("AUTH_REVOKED", "CLAIM_REVOKED", "CREDENTIAL_REVOKED")
        r2 = client.get(f"/api/handoff/receipts/{receipt}/download")
        assert r2.status_code == 403
        r3 = client.post("/api/handoff/deliveries", json={
            "release": "REL-2026-1208-01", "ticket_id": fixtures.OEM_TICKET_ID,
            "audience": "oem", "token": fixtures.OEM_TOKEN})
        assert r3.status_code == 403
        # 无令牌直接下载私件 → 401
        assert client.get(d["download_url"]).status_code == 401
        # 公开件持有人的读取范围不变：基线公开包仍可下载且零正文
        public_items = client.get("/api/handoff/support-items?audience=external").json()["items"]
        pub = next(i for i in public_items if i["delivery_id"] == "DEL-PUBLIC-3.2.0")
        rp = client.get(f"/api/handoff/deliveries/{pub['delivery_id']}/download")
        assert rp.status_code == 200
        assert _scan(rp.content)["clean"]
        # 审计记录了拒绝事件
        denied = client.get("/api/handoff/audit", params={"action": "private_download_denied"}).json()["items"]
        assert denied


class TestVersionIntegrityAndCustomBuild:
    def test_missing_version_never_substitutes(self, client):
        assert client.get("/api/handoff/releases/VERSION-NOPE").status_code == 404
        assert client.get("/api/handoff/releases/VERSION-NOPE/sources").status_code == 404
        r = client.get("/api/handoff/package/download",
                       params={"release": "VERSION-NOPE", "audience": "external"})
        assert r.status_code == 404

    def test_create_release_with_14_sources_dual_build_and_package(self, client):
        sources = fixtures.canonical_sources()
        payload_sources = [{"path": s["path"], "content": s["content"], "kind": s["kind"]} for s in sources]
        r = client.post("/api/handoff/releases", json={
            "release_no": "REL-TEST-14", "version": "4.0.0-test",
            "title": "自定义14条目", "sources": payload_sources})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["source_entries"]["count"] == 14
        assert d["correlation"]["same_source"] is True
        ext = client.post("/api/handoff/deliveries", json={
            "release": "REL-TEST-14", "audience": "external"})
        assert ext.status_code == 200
        assert ext.json()["source_body_count"] == 0
        rz = client.get(ext.json()["download_url"])
        assert _scan(rz.content)["clean"]
        # 严格按新版本取原文件
        sc = client.get("/api/handoff/releases/REL-TEST-14/sources/SRC-07/content")
        assert sc.status_code == 200 and "form.coupon.trim()" in sc.json()["content"]
        # 旧版本资料不受影响、不被替换
        old = client.get("/api/handoff/releases/REL-2026-1208-01").json()
        assert old["version"] == "3.2.0"


class TestFrontendConsoleAssets:
    def test_static_handoff_console_served_by_vite_public(self):
        from pathlib import Path
        page = Path("/workspace/frontend/public/desk/handoff.html")
        js = Path("/workspace/frontend/public/desk/handoff.js")
        assert page.exists() and js.exists()
        assert "handoff" in page.read_text(encoding="utf-8").lower()
