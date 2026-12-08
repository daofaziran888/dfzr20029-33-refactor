"""诊断移交领域服务：发布/构建、协作单授权、单凭据仲裁、受众分包下载与审计。

所有写操作在同一把可重入锁内完成，保证“同一发布号本轮只送出一份私有诊断凭据”
在并发领取下也成立；下载时重新校验授权当前状态，授权收回后旧签收无法恢复私件。
"""
from __future__ import annotations

import io
import json
import secrets
import threading
import zipfile
from datetime import datetime, timezone
from typing import Any

from app.handoff import fixtures, packages
from app.handoff.store import HandoffStore


class HandoffError(Exception):
    def __init__(self, status_code: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(5)}"


def pick(payload: dict[str, Any], *names: str, default: Any = None) -> Any:
    """按候选键名取字段，兼容 camelCase / snake_case / 中文键。"""
    for name in names:
        if name in payload and payload[name] is not None:
            return payload[name]
    return default


def jloads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def normalize_audience(value: str | None) -> str:
    text = (value or "").strip().lower()
    mapping = {
        "external": "external", "public": "external", "open": "external",
        "外部": "external", "公开": "external", "公众": "external", "公众投影": "external",
        "oem": "oem", "原厂": "oem", "原厂流程": "oem", "oem_stack": "oem",
        "maintenance": "maintenance", "maint": "maintenance", "维护": "maintenance",
        "维护流程": "maintenance", "maintenance_compat": "maintenance",
        "internal": "internal", "private": "private", "diagnostic": "private",
        "内部": "private", "私有": "private", "诊断": "private", "私有诊断": "private",
    }
    return mapping.get(text, text or "external")


def normalize_flow(value: str | None) -> str:
    text = (value or "").strip().lower()
    if text in ("oem_stack", "oem", "stack", "原厂", "原厂流程", "堆栈核查", "核查堆栈"):
        return "oem_stack"
    if text in ("maintenance_compat", "maintenance", "compat", "维护", "维护流程",
                "兼容", "兼容发布", "兼容位置对照"):
        return "maintenance_compat"
    return text or "oem_stack"


class HandoffService:
    def __init__(self, store: HandoffStore | None = None):
        self.store = store or HandoffStore()
        self.lock = threading.RLock()
        self.seed_canonical()

    # ------------------------------------------------------------------ 基础
    def rebind_database(self, path: str) -> None:
        """测试用：切换到隔离数据库并重建标准场景。"""
        with self.lock:
            self.store = HandoffStore(path)
            self.seed_canonical()

    def reset(self) -> dict:
        with self.lock:
            self.store.wipe()
            self.seed_canonical()
            return {"ok": True, "message": "诊断移交场景已重置为标准数据"}

    def audit(self, action: str, *, release_id: str | None = None, ticket_id: str | None = None,
              audience: str | None = None, actor: str | None = "system", detail: dict | None = None) -> None:
        self.store.insert("h_audit", {
            "ts": now_iso(), "action": action, "release_id": release_id,
            "ticket_id": ticket_id, "audience": audience, "actor": actor,
            "detail": json.dumps(detail or {}, ensure_ascii=False),
        })

    def list_audit(self, release: str | None = None, ticket: str | None = None,
                   action: str | None = None, limit: int = 300) -> dict:
        sql = "SELECT * FROM h_audit WHERE 1=1"
        params: list[Any] = []
        if release:
            rel = self.resolve_release_row(release)
            sql += " AND release_id=?"
            params.append(rel["id"])
        if ticket:
            sql += " AND ticket_id=?"
            params.append(ticket)
        if action:
            sql += " AND action=?"
            params.append(action)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = self.store.fetchall(sql, tuple(params))
        items = [{**r, "detail": jloads(r["detail"], {})} for r in rows]
        return {"items": items, "total": len(items)}

    # ------------------------------------------------------------- 标准场景
    def seed_canonical(self) -> None:
        with self.lock:
            exists = self.store.fetchone(
                "SELECT id FROM h_releases WHERE id=?", (fixtures.RELEASE_NO,))
            if exists:
                return
            sources = fixtures.canonical_sources()
            digest = fixtures.source_digest(sources)
            fault = fixtures.build_fault(sources)
            compat_sources = fixtures.compat_sources()
            compat_digest = fixtures.source_digest(compat_sources)
            compat_loc = fixtures.compat_location()
            t0 = "2026-12-08T08:00:00+00:00"

            self.store.insert("h_releases", {
                "id": fixtures.RELEASE_NO, "release_no": fixtures.RELEASE_NO,
                "version": fixtures.VERSION, "formal_version": fixtures.VERSION,
                "title": fixtures.RELEASE_TITLE, "status": "released",
                "source_digest": digest, "compatible_id": fixtures.COMPAT_RELEASE_NO,
                "rollback_to": None, "rollback_reason": None, "rolled_back_at": None,
                "created_at": t0, "updated_at": t0,
                "payload": json.dumps({"fault_id": fault["id"], "canonical": True}, ensure_ascii=False),
            })
            self._insert_sources(fixtures.RELEASE_NO, sources)

            self.store.insert("h_releases", {
                "id": fixtures.COMPAT_RELEASE_NO, "release_no": fixtures.COMPAT_RELEASE_NO,
                "version": fixtures.COMPAT_VERSION, "formal_version": fixtures.COMPAT_VERSION,
                "title": fixtures.COMPAT_TITLE, "status": "released",
                "source_digest": compat_digest, "compatible_id": None,
                "rollback_to": None, "rollback_reason": None, "rolled_back_at": None,
                "created_at": "2026-10-21T02:00:00+00:00", "updated_at": "2026-10-21T02:00:00+00:00",
                "payload": json.dumps({"canonical_compat": True, "location": compat_loc}, ensure_ascii=False),
            })
            self._insert_sources(fixtures.COMPAT_RELEASE_NO, compat_sources)

            release_dict = self._release_dict(self.store.fetchone(
                "SELECT * FROM h_releases WHERE id=?", (fixtures.RELEASE_NO,)))
            default_bundle = packages.build_default_artifacts(release_dict, sources)
            diag_bundle = packages.build_diagnostic_artifacts(release_dict, sources, fault)
            self._persist_build(fixtures.RELEASE_NO, "BUILD-DEFAULT-3.2.0", default_bundle, t0)
            self._persist_build(fixtures.RELEASE_NO, "BUILD-DIAG-3.2.0", diag_bundle, t0)

            self.store.insert("h_rounds", {
                "id": fixtures.ROUND_ID, "release_id": fixtures.RELEASE_NO,
                "approved_by": fixtures.APPROVED_BY, "status": "approved",
                "quota": 1, "consumed": 0, "created_at": t0,
            })

            self._seed_ticket(
                tid=fixtures.OEM_TICKET_ID, release_id=fixtures.RELEASE_NO,
                flow="oem_stack", audience="oem", party="原厂支持团队（OEM）",
                title="原厂流程：核查 3.2.0 前端故障堆栈",
                purpose="核查 TypeError 堆栈与隐藏映射回到 14 个源码条目的定位范围",
                auth_id=fixtures.OEM_AUTH_ID, token=fixtures.OEM_TOKEN,
                scopes=fixtures.OEM_SCOPES, t0=t0,
            )
            self._seed_ticket(
                tid=fixtures.MAINT_TICKET_ID, release_id=fixtures.RELEASE_NO,
                flow="maintenance_compat", audience="maintenance", party="平台维护团队",
                title="维护流程：对照兼容发布 3.1.4 同一位置",
                purpose="在兼容发布 3.1.4 中核实 CheckoutView 同一逻辑位置的保护写法",
                auth_id=fixtures.MAINT_AUTH_ID, token=fixtures.MAINT_TOKEN,
                scopes=fixtures.MAINT_SCOPES, t0=t0,
            )

            self.audit("scenario_seeded", release_id=fixtures.RELEASE_NO, actor="system",
                       detail={"source_entries": len(sources), "round": fixtures.ROUND_ID,
                               "tickets": [fixtures.OEM_TICKET_ID, fixtures.MAINT_TICKET_ID]})
            # 基线公开清单：已存在一份对外协作包交付，支持清单每一项带独立受众。
            self.create_delivery({
                "release": fixtures.RELEASE_NO, "audience": "external",
                "note": "标准场景基线公开包",
            }, _seed=True)

    def _seed_ticket(self, *, tid: str, release_id: str, flow: str, audience: str, party: str,
                     title: str, purpose: str, auth_id: str, token: str, scopes: list[str], t0: str) -> None:
        self.store.insert("h_authorizations", {
            "id": auth_id, "ticket_id": tid, "subject": party, "token": token,
            "scopes": json.dumps(scopes, ensure_ascii=False), "status": "active",
            "issued_at": t0, "revoked_at": None, "revoke_reason": None,
            "payload": json.dumps({"verifiable": True, "kind": "internal-grant"}, ensure_ascii=False),
        })
        timeline = [
            {"ts": t0, "action": "ticket_registered", "message": f"协作单登记（{flow}）"},
            {"ts": t0, "action": "authorization_issued", "message": "内部授权已签发，可验令牌"},
            {"ts": t0, "action": "round_approved", "message": "用户批准本轮处理，槽位私有凭据配额 1"},
        ]
        self.store.insert("h_tickets", {
            "id": tid, "release_id": release_id, "flow": flow, "audience": audience,
            "party": party, "title": title, "purpose": purpose,
            "status": "open", "service_state": "running", "auth_id": auth_id,
            "continuation": None, "continuation_note": None,
            "obtained_ranges": "[]", "obtained_at": None,
            "timeline": json.dumps(timeline, ensure_ascii=False),
            "created_at": t0, "updated_at": t0, "payload": "{}",
        })

    def _insert_sources(self, release_id: str, sources: list[dict]) -> None:
        for ordinal, item in enumerate(sources, start=1):
            self.store.insert("h_sources", {
                "release_id": release_id, "entry_id": item["id"], "ord": ordinal,
                "path": item["path"], "kind": item.get("kind", ""),
                "language": item.get("language", ""), "content": item["content"],
                "sha256": item["sha256"], "line_count": item["line_count"],
                "ranges": json.dumps(item.get("ranges", []), ensure_ascii=False),
            })

    def _persist_build(self, release_id: str, build_id: str, bundle: dict, created_at: str | None = None) -> None:
        ts = created_at or now_iso()
        payload = {"resources": bundle["resources"]}
        if "diagnostic_map" in bundle:
            payload["diagnostic_map"] = bundle["diagnostic_map"]
        self.store.insert("h_builds", {
            "id": build_id, "release_id": release_id, "kind": bundle["kind"],
            "hidden_map": 1 if bundle.get("hidden_map") else 0,
            "source_digest": bundle.get("source_digest"),
            "created_at": ts, "payload": json.dumps(payload, ensure_ascii=False),
        })
        for index, artifact in enumerate(bundle["artifacts"], start=1):
            self.store.insert("h_artifacts", {
                "id": f"{build_id}-ART-{index:02d}", "build_id": build_id,
                "release_id": release_id, "path": artifact["path"], "role": artifact.get("role"),
                "size": artifact["size"], "sha256": artifact["sha256"],
                "data": artifact["data"],
            })

    # ------------------------------------------------------------- 行装配
    def _release_dict(self, row: dict | None) -> dict:
        if row is None:
            raise HandoffError(404, "RELEASE_NOT_FOUND", "发布记录不存在")
        return {
            "id": row["id"], "release_no": row["release_no"], "version": row["version"],
            "formal_version": row["formal_version"] or row["version"],
            "title": row["title"], "status": row["status"],
            "source_digest": row["source_digest"],
            "compatible_id": row["compatible_id"],
            "rollback_to": row["rollback_to"], "rollback_reason": row["rollback_reason"],
            "rolled_back_at": row["rolled_back_at"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "payload": jloads(row["payload"], {}),
        }

    def resolve_release_row(self, key: str | None) -> dict:
        if not key:
            key = fixtures.RELEASE_NO
        rows = self.store.fetchall(
            "SELECT * FROM h_releases WHERE id=? OR release_no=? OR version=? OR formal_version=?",
            (key, key, key, key))
        if not rows:
            raise HandoffError(
                404, "RELEASE_NOT_FOUND",
                f"找不到发布号/版本「{key}」的发行记录；资料缺失时不会改用其它版本充数",
                {"requested": key})
        for row in rows:
            if row["id"] == key or row["release_no"] == key:
                return row
        for row in rows:
            if row["version"] == key or row["formal_version"] == key:
                return row
        return rows[0]

    def get_release(self, key: str | None) -> dict:
        return self._release_dict(self.resolve_release_row(key))

    def list_releases(self) -> dict:
        rows = self.store.fetchall("SELECT * FROM h_releases ORDER BY created_at ASC")
        items = []
        for row in rows:
            rel = self._release_dict(row)
            rel["source_entry_count"] = self.store.fetchone(
                "SELECT COUNT(*) AS c FROM h_sources WHERE release_id=?", (row["id"],))["c"]
            rel["build_count"] = self.store.fetchone(
                "SELECT COUNT(*) AS c FROM h_builds WHERE release_id=?", (row["id"],))["c"]
            rel["ticket_count"] = self.store.fetchone(
                "SELECT COUNT(*) AS c FROM h_tickets WHERE release_id=?", (row["id"],))["c"]
            rel["delivery_count"] = self.store.fetchone(
                "SELECT COUNT(*) AS c FROM h_deliveries WHERE release_id=?", (row["id"],))["c"]
            items.append(rel)
        return {"items": items, "total": len(items)}

    def release_detail(self, key: str | None) -> dict:
        rel = self.get_release(key)
        rid = rel["id"]
        sources = self.store.fetchall(
            "SELECT entry_id, ord, path, kind, language, sha256, line_count, ranges "
            "FROM h_sources WHERE release_id=? ORDER BY ord", (rid,))
        source_items = [{
            "id": r["entry_id"], "ord": r["ord"], "path": r["path"], "kind": r["kind"],
            "language": r["language"], "sha256": r["sha256"], "line_count": r["line_count"],
            "ranges": jloads(r["ranges"], []), "content_included": False,
        } for r in sources]
        builds = self._build_summaries(rid)
        default_build = next((b for b in builds if b["kind"] == "default"), None)
        diag_build = next((b for b in builds if b["kind"] == "diagnostic"), None)
        fault = None
        if diag_build and diag_build.get("diagnostic_map"):
            fault = diag_build["diagnostic_map"].get("fault")
        if fault is None:
            try:
                full_sources = self.load_sources(rid)
                fault = fixtures.build_fault(full_sources)
            except Exception:
                fault = rel.get("payload", {}).get("fault")
        compat = None
        if rel.get("compatible_id"):
            crow = self.store.fetchone("SELECT * FROM h_releases WHERE id=?", (rel["compatible_id"],))
            if crow:
                compat_rel = self._release_dict(crow)
                compat = {
                    "release_no": compat_rel["release_no"], "version": compat_rel["version"],
                    "title": compat_rel["title"], "status": compat_rel["status"],
                    "source_digest": compat_rel["source_digest"],
                    "location": jloads(crow["payload"], {}).get("location"),
                }
        tickets = self.list_tickets(release=rid)["items"]
        slot = self.get_slot(rid)
        support = self.list_support_items(release=rid)["items"]
        winner = slot.get("winner")
        follow_up = self._follow_up(rid, tickets, winner)
        rel.update({
            "source_entries": {"count": len(source_items), "entries": source_items},
            "builds": builds,
            "correlation": {
                "same_source": bool(default_build and diag_build and
                                    default_build["source_digest"] == diag_build["source_digest"] == rel["source_digest"]),
                "version": rel["version"], "release_no": rel["release_no"],
                "source_digest": rel["source_digest"],
                "default_build_id": default_build["id"] if default_build else None,
                "diagnostic_build_id": diag_build["id"] if diag_build else None,
                "note": "同一源码分别构建默认产物与隐藏映射诊断产物，二者对应同一正式版本",
            },
            "fault": fault,
            "compatible": compat,
            "tickets": tickets,
            "slot": slot,
            "support_items": support[:20],
            "follow_up": follow_up,
        })
        return rel

    def _follow_up(self, rid: str, tickets: list[dict], winner: dict | None) -> dict:
        """回滚重开后回答“谁继续补核”。"""
        continuers = [
            {"ticket_id": t["id"], "audience": t["audience"], "party": t.get("party"),
             "flow": t["flow"], "continuation": t.get("continuation") or t["id"],
             "note": t.get("continuation_note") or "回滚重开后继续补核",
             "has_private": bool(t.get("credential")),
             "obtained_range_count": len(t.get("obtained_ranges") or [])}
            for t in tickets
        ]
        deferred = [t for t in tickets if not t.get("credential")]
        primary = deferred[0]["id"] if deferred else (winner or {}).get("ticket_id")
        return {
            "continuation_ticket_id": primary,
            "continuers": continuers,
            "rule": "本轮唯一私有凭据归中标单；未取得私件的协作单持公众投影继续补核或等候补签",
        }

    def load_sources(self, release_id: str) -> list[dict]:
        rows = self.store.fetchall(
            "SELECT entry_id, ord, path, kind, language, content, sha256, line_count, ranges "
            "FROM h_sources WHERE release_id=? ORDER BY ord", (release_id,))
        if not rows:
            raise HandoffError(409, "SOURCE_MATERIAL_MISSING",
                                f"版本 {release_id} 缺少源码资料，不得改拿另一个版本充数")
        return [{
            "id": r["entry_id"], "path": r["path"], "kind": r["kind"],
            "language": r["language"], "content": r["content"], "sha256": r["sha256"],
            "line_count": r["line_count"], "ranges": jloads(r["ranges"], []),
        } for r in rows]

    def list_source_entries(self, key: str | None, include_content: bool = False) -> dict:
        rel = self.get_release(key)
        sources = self.load_sources(rel["id"])
        items = []
        for item in sources:
            row = {k: v for k, v in item.items() if k != "content"}
            row["content_included"] = include_content
            if include_content:
                row["content"] = item["content"]
            items.append(row)
        return {"release_no": rel["release_no"], "version": rel["version"],
                "source_digest": rel["source_digest"], "count": len(items), "entries": items}

    def get_source_content(self, key: str, entry_id: str) -> dict:
        rel = self.get_release(key)
        row = self.store.fetchone(
            "SELECT * FROM h_sources WHERE release_id=? AND entry_id=?", (rel["id"], entry_id))
        if not row:
            raise HandoffError(404, "SOURCE_ENTRY_NOT_FOUND",
                               f"版本 {rel['version']} 下没有源码条目 {entry_id}")
        return {
            "release_no": rel["release_no"], "version": rel["version"],
            "id": row["entry_id"], "path": row["path"], "sha256": row["sha256"],
            "line_count": row["line_count"], "content": row["content"],
        }

    def _build_summaries(self, release_id: str) -> list[dict]:
        rows = self.store.fetchall("SELECT * FROM h_builds WHERE release_id=? ORDER BY created_at",
                                   (release_id,))
        result = []
        for row in rows:
            payload = jloads(row["payload"], {})
            result.append({
                "id": row["id"], "release_id": row["release_id"], "kind": row["kind"],
                "hidden_map": bool(row["hidden_map"]), "source_digest": row["source_digest"],
                "created_at": row["created_at"], "resources": payload.get("resources", []),
                "has_diagnostic_map": "diagnostic_map" in payload,
                "source_entry_count": payload.get("diagnostic_map", {}).get("source_entry_count"),
            })
        return result

    def _load_build_bundle(self, build_id: str) -> dict:
        row = self.store.fetchone("SELECT * FROM h_builds WHERE id=?", (build_id,))
        if not row:
            raise HandoffError(404, "BUILD_NOT_FOUND", f"构建 {build_id} 不存在")
        payload = jloads(row["payload"], {})
        art_rows = self.store.fetchall("SELECT * FROM h_artifacts WHERE build_id=? ORDER BY id", (build_id,))
        artifacts = [{
            "path": a["path"], "role": a["role"], "size": a["size"], "sha256": a["sha256"],
            "data": a["data"] if isinstance(a["data"], bytes) else (a["data"] or b""),
        } for a in art_rows]
        return {
            "id": row["id"], "release_id": row["release_id"], "kind": row["kind"],
            "hidden_map": bool(row["hidden_map"]), "source_digest": row["source_digest"],
            "resources": payload.get("resources", []), "artifacts": artifacts,
            "diagnostic_map": payload.get("diagnostic_map"),
        }

    # ------------------------------------------------------------- 创建发布
    def create_release(self, data: dict) -> dict:
        with self.lock:
            release_no = str(pick(data, "release_no", "releaseNo", "release", "发布号") or
                             f"REL-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}")
            version = str(pick(data, "version", "formal_version", "版本") or
                          f"0.0.{secrets.randbelow(90) + 10}")
            if self.store.fetchone("SELECT id FROM h_releases WHERE release_no=? OR version=?",
                                   (release_no, version)):
                raise HandoffError(409, "RELEASE_EXISTS", f"发布号 {release_no} / 版本 {version} 已存在")
            raw_sources = pick(data, "sources", "source_entries", "sourceEntries", "源码条目")
            if raw_sources:
                sources = []
                for index, raw in enumerate(raw_sources, start=1):
                    content = raw.get("content") or raw.get("source") or raw.get("body") or ""
                    sources.append({
                        "id": raw.get("id") or f"SRC-{index:02d}",
                        "path": raw.get("path") or raw.get("file") or f"src/entry-{index}.ts",
                        "kind": raw.get("kind") or "typescript",
                        "language": raw.get("language") or "typescript",
                        "content": content,
                        "sha256": packages.sha256_text(content),
                        "line_count": len(content.splitlines()),
                        "ranges": raw.get("ranges", []),
                    })
            else:
                sources = fixtures.canonical_sources()
            digest = fixtures.source_digest(sources)
            title = pick(data, "title", "名称") or f"前端发布 {version}"
            compat_key = pick(data, "compatible_release_no", "compatible", "compat", "兼容发布")
            compat_id = None
            if compat_key:
                compat_id = self.resolve_release_row(str(compat_key))["id"]
            ts = now_iso()
            self.store.insert("h_releases", {
                "id": release_no, "release_no": release_no, "version": version,
                "formal_version": pick(data, "formal_version") or version,
                "title": title, "status": "released", "source_digest": digest,
                "compatible_id": compat_id, "rollback_to": None, "rollback_reason": None,
                "rolled_back_at": None, "created_at": ts, "updated_at": ts,
                "payload": json.dumps({"canonical": not raw_sources}, ensure_ascii=False),
            })
            self._insert_sources(release_no, sources)
            rel = self.get_release(release_no)
            try:
                fault = fixtures.build_fault(sources) if not raw_sources else data.get("fault")
            except Exception:
                fault = data.get("fault")
            default_bundle = packages.build_default_artifacts(rel, sources)
            self._persist_build(release_no, new_id("BUILD-DEFAULT"), default_bundle, ts)
            # 同一源码始终产出默认构建 + 开启隐藏映射的诊断构建。
            if fault is None:
                fault = self._synthetic_fault(sources, version)
            diag_bundle = packages.build_diagnostic_artifacts(rel, sources, fault)
            self._persist_build(release_no, new_id("BUILD-DIAG"), diag_bundle, ts)
            self.approve_round(release_no, approved_by=pick(data, "approved_by", "approver") or "user")
            self.audit("release_created", release_id=release_no,
                       detail={"release_no": release_no, "version": version,
                               "source_entries": len(sources), "source_digest": digest})
            return self.release_detail(release_no)

    @staticmethod
    def _synthetic_fault(sources: list[dict], version: str) -> dict:
        entry = sources[min(6, len(sources) - 1)]
        line = max(1, entry["line_count"])
        return {
            "id": f"FAULT-{version}", "title": "外部登记故障位置",
            "error_type": "Error", "message": "（由登记数据提供）",
            "release_no": version, "version": version,
            "source_digest": fixtures.source_digest(sources),
            "generated_artifact": None, "generated_position": {"line": 1, "column": 1},
            "location": {"entry_id": entry["id"], "path": entry["path"],
                         "start_line": line, "end_line": line, "symbol": None},
            "stack": [],
        }

    def build_release(self, key: str, kinds: list[str] | None = None) -> dict:
        with self.lock:
            rel = self.get_release(key)
            sources = self.load_sources(rel["id"])
            fault = None
            existing_diag = next((b for b in self._build_summaries(rel["id"]) if b["kind"] == "diagnostic"), None)
            if existing_diag and existing_diag["has_diagnostic_map"]:
                fault = self._load_build_bundle(existing_diag["id"])["diagnostic_map"]["fault"]
            if fault is None:
                try:
                    fault = fixtures.build_fault(sources)
                except Exception:
                    fault = self._synthetic_fault(sources, rel["version"])
            wanted = set(kinds or ["default", "diagnostic"])
            built = []
            if "default" in wanted:
                bundle = packages.build_default_artifacts(rel, sources)
                bid = new_id("BUILD-DEFAULT")
                self._persist_build(rel["id"], bid, bundle)
                built.append({"build_id": bid, "kind": "default",
                              "source_digest": bundle["source_digest"], "resources": bundle["resources"]})
            if "diagnostic" in wanted:
                bundle = packages.build_diagnostic_artifacts(rel, sources, fault)
                bid = new_id("BUILD-DIAG")
                self._persist_build(rel["id"], bid, bundle)
                built.append({"build_id": bid, "kind": "diagnostic", "hidden_map": True,
                              "source_digest": bundle["source_digest"], "resources": bundle["resources"],
                              "source_entry_count": len(sources)})
            self.audit("build_run", release_id=rel["id"], detail={"built": [b["kind"] for b in built]})
            return {"ok": True, "message": "已用同一源码完成默认构建与诊断构建",
                    "release_no": rel["release_no"], "version": rel["version"],
                    "source_digest": rel["source_digest"], "builds": built}

    # ------------------------------------------------------------- 回滚/服务
    def rollback(self, key: str, data: dict | None = None) -> dict:
        data = data or {}
        with self.lock:
            row = self.resolve_release_row(key)
            rel = self._release_dict(row)
            to = pick(data, "to", "rollback_to", "target_version", "回滚到")
            to_id = None
            if to:
                target = self.resolve_release_row(str(to))  # 严格：目标版本必须存在
                to_id = target["id"]
                to_version = target["version"]
            else:
                to_id = rel.get("compatible_id")
                to_version = None
                if to_id:
                    to_row = self.store.fetchone("SELECT version FROM h_releases WHERE id=?", (to_id,))
                    to_version = to_row["version"] if to_row else None
            reason = pick(data, "reason", "note", "原因") or "发布回滚"
            ts = now_iso()
            self.store.execute(
                "UPDATE h_releases SET status='rolled_back', rollback_to=?, rollback_reason=?, "
                "rolled_back_at=?, updated_at=? WHERE id=?",
                (to_id or to, reason, ts, ts, rel["id"]))
            self.audit("release_rolled_back", release_id=rel["id"], actor=pick(data, "actor") or "user",
                       detail={"from_version": rel["version"], "to": to_version or to_id,
                               "reason": reason, "deliveries_remain_auditable": True})
            return {"ok": True, "message": f"发布 {rel['version']} 已回滚",
                    "release_no": rel["release_no"], "status": "rolled_back",
                    "rollback_to": to_version or to_id, "rolled_back_at": ts}

    def set_ticket_service(self, ticket_id: str, state: str, side: str | None = None) -> dict:
        with self.lock:
            ticket = self._get_ticket_row(ticket_id)
            state = "stopped" if str(state).lower() in ("stop", "stopped", "停用", "停止", "停") else "running"
            self.store.execute("UPDATE h_tickets SET service_state=?, updated_at=? WHERE id=?",
                               (state, now_iso(), ticket["id"]))
            self._append_timeline(ticket["id"], f"service_{state}",
                                  f"{'一侧服务已停止' if state == 'stopped' else '一侧服务已恢复'}"
                                  + (f"（{side}）" if side else ""))
            self.audit(f"service_{state}", release_id=ticket["release_id"], ticket_id=ticket["id"],
                       audience=ticket["audience"], detail={"side": side or ticket["audience"]})
            return {"ok": True, "ticket_id": ticket["id"], "service_state": state}

    def reopen_release_tickets(self, key: str) -> dict:
        with self.lock:
            rel = self.get_release(key)
            tickets = self.store.fetchall("SELECT id FROM h_tickets WHERE release_id=?", (rel["id"],))
            reopened = []
            for row in tickets:
                reopened.append(self.reopen_ticket(row["id"], _internal=True))
            self.audit("tickets_reopened", release_id=rel["id"],
                       detail={"ticket_ids": list(reopened)})
            detail = self.release_detail(rel["id"])
            return {"ok": True, "message": "回滚后两份协作单已重开",
                    "tickets": [self.get_ticket(tid) for tid in reopened],
                    "follow_up": detail["follow_up"]}

    def reopen_ticket(self, ticket_id: str, actor: str = "user", _internal: bool = False) -> dict:
        with self.lock:
            ticket = self._get_ticket_row(ticket_id)
            self.store.execute("UPDATE h_tickets SET status='reopened', updated_at=? WHERE id=?",
                               (now_iso(), ticket["id"]))
            note = "回滚后重开协作单，继续核查实际取得的定位范围"
            self._append_timeline(ticket["id"], "ticket_reopened", note)
            if not ticket["continuation"]:
                self.store.execute(
                    "UPDATE h_tickets SET continuation=?, continuation_note=? WHERE id=?",
                    (ticket["id"], "重开后由本单继续补核", ticket["id"]))
            self.audit("ticket_reopened", release_id=ticket["release_id"], ticket_id=ticket["id"],
                       audience=ticket["audience"], actor=actor)
            return ticket["id"]

    # ------------------------------------------------------------- 协作单
    def create_ticket(self, data: dict) -> dict:
        with self.lock:
            release_key = pick(data, "release", "release_no", "releaseNo", "version", "发布号", "版本")
            rel = self.get_release(release_key)
            flow = normalize_flow(pick(data, "flow", "kind", "type", "流程", "用途"))
            default_audience = "oem" if flow == "oem_stack" else "maintenance"
            audience = normalize_audience(pick(data, "audience", "受众") or default_audience)
            tid = str(pick(data, "ticket_id", "ticketId", "id", "协作单号") or
                      f"COLLAB-{flow.replace('_', '-').upper()}-{secrets.token_hex(3).upper()}")
            if self.store.fetchone("SELECT id FROM h_tickets WHERE id=?", (tid,)):
                raise HandoffError(409, "TICKET_EXISTS", f"协作单 {tid} 已存在")
            party = pick(data, "party", "assignee", "负责人", "接收方") or (
                "原厂支持团队（OEM）" if flow == "oem_stack" else "平台维护团队")
            title = pick(data, "title", "标题") or (
                "原厂流程：核查堆栈" if flow == "oem_stack" else "维护流程：对照兼容发布位置")
            purpose = pick(data, "purpose", "desc", "用途说明") or (
                "核查堆栈与隐藏映射位置" if flow == "oem_stack" else "核实兼容版中的同一位置")
            auth_id = pick(data, "auth_id", "authorization_id")
            token = pick(data, "token", "auth_token", "authorization_token", "授权令牌")
            scopes = pick(data, "scopes") or (
                fixtures.OEM_SCOPES if flow == "oem_stack" else fixtures.MAINT_SCOPES)
            if auth_id and self.store.fetchone("SELECT id FROM h_authorizations WHERE id=?", (auth_id,)):
                auth_row = self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?", (auth_id,))
                token = auth_row["token"]
            else:
                auth_id = new_id("AUTH")
                if not token:
                    token = f"HAT-{flow.upper()}-{secrets.token_hex(8)}"
                self.store.insert("h_authorizations", {
                    "id": auth_id, "ticket_id": tid, "subject": party, "token": token,
                    "scopes": json.dumps(scopes, ensure_ascii=False), "status": "active",
                    "issued_at": now_iso(), "revoked_at": None, "revoke_reason": None,
                    "payload": json.dumps({"verifiable": True}, ensure_ascii=False),
                })
            ts = now_iso()
            timeline = [{"ts": ts, "action": "ticket_registered", "message": "协作单登记"},
                        {"ts": ts, "action": "authorization_issued", "message": "内部授权已签发"}]
            self.store.insert("h_tickets", {
                "id": tid, "release_id": rel["id"], "flow": flow, "audience": audience,
                "party": party, "title": title, "purpose": purpose, "status": "open",
                "service_state": "running", "auth_id": auth_id, "continuation": None,
                "continuation_note": None, "obtained_ranges": "[]", "obtained_at": None,
                "timeline": json.dumps(timeline, ensure_ascii=False),
                "created_at": ts, "updated_at": ts, "payload": "{}",
            })
            self.audit("ticket_registered", release_id=rel["id"], ticket_id=tid, audience=audience,
                       detail={"flow": flow, "auth_id": auth_id})
            return self.get_ticket(tid)

    def _get_ticket_row(self, ticket_id: str) -> dict:
        row = self.store.fetchone("SELECT * FROM h_tickets WHERE id=?", (ticket_id,))
        if not row:
            raise HandoffError(404, "TICKET_NOT_FOUND", f"协作单 {ticket_id} 不存在")
        return row

    def _ticket_dict(self, row: dict) -> dict:
        auth = None
        if row["auth_id"]:
            a = self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?", (row["auth_id"],))
            if a:
                auth = {
                    "id": a["id"], "subject": a["subject"], "token": a["token"],
                    "scopes": jloads(a["scopes"], []), "status": a["status"],
                    "issued_at": a["issued_at"], "revoked_at": a["revoked_at"],
                    "revoke_reason": a["revoke_reason"],
                    "verifiable": a["status"] == "active",
                }
        claim = self.store.fetchone(
            "SELECT * FROM h_claims WHERE ticket_id=? ORDER BY seq DESC LIMIT 1", (row["id"],))
        cred = None
        if claim and claim["credential_id"]:
            c = self.store.fetchone("SELECT * FROM h_credentials WHERE id=?", (claim["credential_id"],))
            if c:
                cred = {"id": c["id"], "token": c["token"], "status": c["status"],
                        "round_id": c["round_id"], "created_at": c["created_at"]}
        release = self.store.fetchone("SELECT release_no, version, status FROM h_releases WHERE id=?",
                                      (row["release_id"],))
        return {
            "id": row["id"], "release_id": row["release_id"],
            "release_no": release["release_no"] if release else None,
            "version": release["version"] if release else None,
            "release_status": release["status"] if release else None,
            "flow": row["flow"], "audience": row["audience"], "party": row["party"],
            "title": row["title"], "purpose": row["purpose"], "status": row["status"],
            "service_state": row["service_state"], "auth_id": row["auth_id"],
            "authorization": auth, "claim": self._claim_dict(claim) if claim else None,
            "credential": cred,
            "continuation": row["continuation"], "continuation_note": row["continuation_note"],
            "obtained_ranges": jloads(row["obtained_ranges"], []),
            "obtained_at": row["obtained_at"],
            "timeline": jloads(row["timeline"], []),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def list_tickets(self, release: str | None = None, audience: str | None = None,
                     status: str | None = None) -> dict:
        sql = "SELECT * FROM h_tickets WHERE 1=1"
        params: list[Any] = []
        if release:
            rel = self.resolve_release_row(release)
            sql += " AND release_id=?"
            params.append(rel["id"])
        if audience:
            sql += " AND audience=?"
            params.append(normalize_audience(audience))
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY created_at ASC"
        rows = self.store.fetchall(sql, tuple(params))
        return {"items": [self._ticket_dict(r) for r in rows], "total": len(rows)}

    def get_ticket(self, ticket_id: str) -> dict:
        return self._ticket_dict(self._get_ticket_row(ticket_id))

    def ticket_ranges(self, ticket_id: str) -> dict:
        ticket = self.get_ticket(ticket_id)
        return {
            "ticket_id": ticket["id"], "audience": ticket["audience"], "flow": ticket["flow"],
            "release_no": ticket["release_no"], "version": ticket["version"],
            "obtained_ranges": ticket["obtained_ranges"],
            "obtained_at": ticket["obtained_at"],
            "continuation": ticket["continuation"],
            "continuation_note": ticket["continuation_note"],
            "has_private_credential": bool(ticket["credential"] and ticket["credential"]["status"] == "issued"),
        }

    def countersign_ticket(self, ticket_id: str, data: dict | None = None) -> dict:
        data = data or {}
        with self.lock:
            ticket = self._get_ticket_row(ticket_id)
            self.store.execute("UPDATE h_tickets SET status='countersigned', "
                               "continuation=?, continuation_note=?, updated_at=? WHERE id=?",
                               (ticket["id"], pick(data, "note", "备注") or "已候补签，继续补核",
                                now_iso(), ticket["id"]))
            self._append_timeline(ticket["id"], "countersigned",
                                  pick(data, "note") or "另一方完成候补签，继续公众投影范围补核")
            self.audit("countersigned", release_id=ticket["release_id"], ticket_id=ticket["id"],
                       audience=ticket["audience"], detail={"note": data.get("note")})
            return {"ok": True, "ticket": self.get_ticket(ticket_id),
                    "message": "候补签已记录；本轮唯一私有凭据不因此增发"}

    def continue_ticket(self, ticket_id: str, data: dict | None = None) -> dict:
        data = data or {}
        with self.lock:
            ticket = self._get_ticket_row(ticket_id)
            assignee = pick(data, "assignee", "continuation", "补核人") or ticket["id"]
            note = pick(data, "note", "reason", "备注") or "继续补充核查同一位置"
            self.store.execute("UPDATE h_tickets SET continuation=?, continuation_note=?, updated_at=? WHERE id=?",
                               (assignee, note, now_iso(), ticket["id"]))
            self._append_timeline(ticket["id"], "supplement_continued", f"{assignee}：{note}")
            self.audit("supplement_continued", release_id=ticket["release_id"], ticket_id=ticket["id"],
                       audience=ticket["audience"], detail={"assignee": assignee, "note": note})
            return {"ok": True, "ticket": self.get_ticket(ticket_id)}

    def _append_timeline(self, ticket_id: str, action: str, message: str) -> None:
        row = self._get_ticket_row(ticket_id)
        timeline = jloads(row["timeline"], [])
        timeline.append({"ts": now_iso(), "action": action, "message": message})
        self.store.execute("UPDATE h_tickets SET timeline=?, updated_at=? WHERE id=?",
                           (json.dumps(timeline, ensure_ascii=False), now_iso(), ticket_id))

    # ------------------------------------------------------------- 授权
    def list_authorizations(self) -> dict:
        rows = self.store.fetchall("SELECT * FROM h_authorizations ORDER BY issued_at ASC")
        items = [{**r, "scopes": jloads(r["scopes"], [])} for r in rows]
        return {"items": items, "total": len(items)}

    def create_authorization(self, data: dict) -> dict:
        with self.lock:
            ticket_id = pick(data, "ticket_id", "ticketId", "ticket")
            subject = pick(data, "subject", "主体") or "外部复核方"
            token = pick(data, "token", "auth_token") or f"HAT-{secrets.token_hex(10)}"
            scopes = pick(data, "scopes") or ["diagnostic:claim", "diagnostic:download"]
            aid = new_id("AUTH")
            ts = now_iso()
            self.store.insert("h_authorizations", {
                "id": aid, "ticket_id": ticket_id, "subject": subject, "token": token,
                "scopes": json.dumps(scopes, ensure_ascii=False), "status": "active",
                "issued_at": ts, "revoked_at": None, "revoke_reason": None, "payload": "{}",
            })
            if ticket_id:
                self.store.execute("UPDATE h_tickets SET auth_id=? WHERE id=?", (aid, ticket_id))
            self.audit("authorization_issued", ticket_id=ticket_id, detail={"auth_id": aid, "subject": subject})
            return self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?", (aid,)) | {
                "scopes": scopes}

    def revoke_authorization(self, auth_id: str, reason: str = "authorization_revoked",
                             actor: str = "user") -> dict:
        with self.lock:
            auth = self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?", (auth_id,))
            if not auth:
                raise HandoffError(404, "AUTH_NOT_FOUND", f"授权 {auth_id} 不存在")
            ts = now_iso()
            self.store.execute(
                "UPDATE h_authorizations SET status='revoked', revoked_at=?, revoke_reason=? WHERE id=?",
                (ts, reason, auth_id))
            # 关联领取权与凭据一并失效（下载闸门仍会实时校验，双保险）。
            claims = self.store.fetchall("SELECT id, credential_id FROM h_claims WHERE auth_id=?", (auth_id,))
            for claim in claims:
                self.store.execute("UPDATE h_claims SET status='revoked' WHERE id=?", (claim["id"],))
                if claim["credential_id"]:
                    self.store.execute("UPDATE h_credentials SET status='revoked' WHERE id=?",
                                       (claim["credential_id"],))
            self.audit("authorization_revoked", ticket_id=auth["ticket_id"], actor=actor,
                       detail={"auth_id": auth_id, "reason": reason,
                               "affected_claims": [c["id"] for c in claims]})
            return {"ok": True, "auth_id": auth_id, "status": "revoked",
                    "ticket_id": auth["ticket_id"],
                    "message": "授权已收回：此后私有诊断资料下载一律拒绝，旧签收不能恢复私件"}

    # ------------------------------------------------------------- 轮次/槽位
    def ensure_round(self, release_id: str, approved_by: str = fixtures.APPROVED_BY) -> dict:
        row = self.store.fetchone(
            "SELECT * FROM h_rounds WHERE release_id=? ORDER BY created_at DESC LIMIT 1", (release_id,))
        if row:
            return row
        rid = new_id("ROUND")
        ts = now_iso()
        self.store.insert("h_rounds", {
            "id": rid, "release_id": release_id, "approved_by": approved_by, "status": "approved",
            "quota": 1, "consumed": 0, "created_at": ts})
        return self.store.fetchone("SELECT * FROM h_rounds WHERE id=?", (rid,))

    def approve_round(self, key: str, approved_by: str = "user", quota: int = 1) -> dict:
        with self.lock:
            rel = self.get_release(key)
            rid = f"ROUND-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}"
            ts = now_iso()
            self.store.insert("h_rounds", {
                "id": rid, "release_id": rel["id"], "approved_by": approved_by, "status": "approved",
                "quota": int(quota), "consumed": 0, "created_at": ts})
            self.audit("round_approved", release_id=rel["id"], actor=approved_by,
                       detail={"round_id": rid, "quota": quota, "note": "用户只批准本轮处理"})
            return {"ok": True, "round_id": rid, "release_no": rel["release_no"], "quota": quota,
                    "message": "本轮处理已获用户批准，私有诊断凭据配额为 1"}

    def get_slot(self, key: str | None) -> dict:
        rel = self.resolve_release_row(key)
        round_row = self.store.fetchone(
            "SELECT * FROM h_rounds WHERE release_id=? ORDER BY created_at DESC LIMIT 1", (rel["id"],))
        round_id = round_row["id"] if round_row else None
        winner_claim = self.store.fetchone(
            "SELECT * FROM h_claims WHERE release_id=? AND round_id=? AND status='won' "
            "ORDER BY seq ASC LIMIT 1", (rel["id"], round_id)) if round_id else None
        winner = None
        if winner_claim:
            cred = self.store.fetchone("SELECT * FROM h_credentials WHERE id=?",
                                       (winner_claim["credential_id"],)) if winner_claim["credential_id"] else None
            ticket = self._ticket_dict(self._get_ticket_row(winner_claim["ticket_id"]))
            winner = {
                "claim_id": winner_claim["id"], "ticket_id": winner_claim["ticket_id"],
                "audience": ticket["audience"], "flow": ticket["flow"], "party": ticket["party"],
                "credential_id": cred["id"] if cred else None,
                "credential_token": cred["token"] if cred else None,
                "credential_status": cred["status"] if cred else None,
                "claim_status": winner_claim["status"],
            }
        claims = self.store.fetchall(
            "SELECT * FROM h_claims WHERE release_id=? ORDER BY seq ASC", (rel["id"],))
        return {
            "release_id": rel["id"], "release_no": rel["release_no"], "version": rel["version"],
            "round": {**round_row, "quota": round_row["quota"], "consumed": round_row["consumed"]}
            if round_row else None,
            "quota": round_row["quota"] if round_row else 1,
            "credential_issued": bool(winner),
            "winner": winner,
            "claims": [self._claim_dict(c) for c in claims],
            "rule": "同一发布号本轮只允许送出一份私有诊断凭据；按领取顺序由发布服务仲裁",
        }

    def _claim_dict(self, row: dict | None) -> dict | None:
        if not row:
            return None
        return {
            "id": row["id"], "release_id": row["release_id"], "round_id": row["round_id"],
            "ticket_id": row["ticket_id"], "auth_id": row["auth_id"], "seq": row["seq"],
            "status": row["status"], "decision": row["decision"],
            "credential_id": row["credential_id"], "detail": jloads(row["detail"], {}),
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------- 领取/仲裁
    def _verify_claim_token(self, ticket_id: str | None, token: str | None) -> dict:
        if not token:
            raise HandoffError(401, "CLAIM_TOKEN_REQUIRED", "领取诊断槽位需要可验的内部授权令牌")
        auth = self.store.fetchone("SELECT * FROM h_authorizations WHERE token=?", (token,))
        if not auth:
            cred = self.store.fetchone("SELECT * FROM h_credentials WHERE token=?", (token,))
            if cred:
                auth = self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?",
                                           (self._get_ticket_row(cred["ticket_id"])["auth_id"],))
            if not auth:
                raise HandoffError(403, "CLAIM_AUTH_INVALID", "内部授权令牌无法验证")
        if auth["status"] != "active":
            raise HandoffError(403, "AUTH_REVOKED", "该内部授权已收回，不能领取私有诊断凭据")
        scopes = jloads(auth["scopes"], [])
        if "diagnostic:claim" not in scopes:
            raise HandoffError(403, "CLAIM_SCOPE_DENIED", "授权范围不含诊断槽位领取")
        if ticket_id and auth["ticket_id"] and auth["ticket_id"] != ticket_id:
            raise HandoffError(403, "AUTH_TICKET_MISMATCH", "授权不属于该协作单")
        return auth

    def create_claim(self, key: str, data: dict, header_token: str | None = None) -> dict:
        with self.lock:
            rel = self.resolve_release_row(key)
            token = pick(data, "token", "auth_token", "authorization_token", "credential_token",
                         "授权令牌", "凭据") or header_token
            ticket_id = pick(data, "ticket_id", "ticketId", "ticket", "协作单号")
            if not ticket_id and token:
                auth = self.store.fetchone("SELECT * FROM h_authorizations WHERE token=?", (token,))
                if auth:
                    ticket_id = auth["ticket_id"]
            if not ticket_id:
                raise HandoffError(400, "TICKET_REQUIRED", "领取需要指定协作单 ticket_id")
            ticket = self._get_ticket_row(ticket_id)
            if ticket["release_id"] != rel["id"]:
                raise HandoffError(400, "TICKET_RELEASE_MISMATCH", "协作单不属于该发布号")
            auth = self._verify_claim_token(ticket_id, token)
            round_row = None
            round_id = pick(data, "round_id", "roundId", "轮次")
            if round_id:
                round_row = self.store.fetchone("SELECT * FROM h_rounds WHERE id=?", (round_id,))
                if not round_row or round_row["release_id"] != rel["id"]:
                    raise HandoffError(404, "ROUND_NOT_FOUND", f"轮次 {round_id} 不存在")
            else:
                round_row = self.ensure_round(rel["id"])
            seq_row = self.store.fetchone(
                "SELECT COALESCE(MAX(seq),0) AS m FROM h_claims WHERE release_id=?", (rel["id"],))
            seq = int(seq_row["m"]) + 1
            claim_id = new_id("CLAIM")
            self.store.insert("h_claims", {
                "id": claim_id, "release_id": rel["id"], "round_id": round_row["id"],
                "ticket_id": ticket_id, "auth_id": auth["id"], "seq": seq,
                "status": "pending", "decision": None, "credential_id": None,
                "detail": json.dumps({"flow": ticket["flow"], "audience": ticket["audience"]},
                                     ensure_ascii=False),
                "created_at": now_iso(),
            })
            self.audit("claim_received", release_id=rel["id"], ticket_id=ticket_id,
                       audience=ticket["audience"], detail={"claim_id": claim_id, "seq": seq})
            allocation = None
            if pick(data, "allocate", "auto_allocate", "立即仲裁", default=True) is not False \
                    and str(pick(data, "allocate", default=True)).lower() not in ("false", "0", "no"):
                allocation = self.allocate(rel["id"], round_row["id"])
            return {"ok": True, "claim": self._claim_dict(self.store.fetchone(
                        "SELECT * FROM h_claims WHERE id=?", (claim_id,))),
                    "allocation": allocation,
                    "slot": self.get_slot(rel["id"])}

    def allocate(self, key: str, round_id: str | None = None) -> dict:
        """发布服务仲裁：按领取顺序把本轮唯一私有凭据发给第一个有效领取。"""
        with self.lock:
            rel = self.resolve_release_row(key)
            if round_id:
                round_row = self.store.fetchone("SELECT * FROM h_rounds WHERE id=?", (round_id,))
            else:
                round_row = self.store.fetchone(
                    "SELECT * FROM h_rounds WHERE release_id=? ORDER BY created_at DESC LIMIT 1",
                    (rel["id"],))
            if not round_row:
                round_row = self.ensure_round(rel["id"])
            rid = round_row["id"]
            existing_winner = self.store.fetchone(
                "SELECT * FROM h_claims WHERE round_id=? AND status='won' LIMIT 1", (rid,))
            pending = self.store.fetchall(
                "SELECT * FROM h_claims WHERE round_id=? AND status='pending' ORDER BY seq ASC", (rid,))
            winner_info = None
            deferred: list[dict] = []
            rejected: list[dict] = []
            order = [c["id"] for c in self.store.fetchall(
                "SELECT id FROM h_claims WHERE release_id=? ORDER BY seq ASC", (rel["id"],))]

            def award(claim: dict) -> dict:
                cred_id = new_id("CRED")
                cred_token = f"HCRED-{secrets.token_hex(16)}"
                ts = now_iso()
                self.store.insert("h_credentials", {
                    "id": cred_id, "release_id": rel["id"], "round_id": rid,
                    "ticket_id": claim["ticket_id"], "claim_id": claim["id"],
                    "token": cred_token, "status": "issued", "created_at": ts})
                self.store.execute(
                    "UPDATE h_claims SET status='won', decision='private_credential', credential_id=? "
                    "WHERE id=?", (cred_id, claim["id"]))
                self.store.execute("UPDATE h_rounds SET consumed=quota WHERE id=?", (rid,))
                self.store.execute("UPDATE h_tickets SET status='claimed', updated_at=? WHERE id=?",
                                   (ts, claim["ticket_id"]))
                self._append_timeline(claim["ticket_id"], "credential_granted",
                                      "发布服务仲裁：取得本轮唯一私有诊断凭据")
                self.audit("credential_issued", release_id=rel["id"], ticket_id=claim["ticket_id"],
                           detail={"claim_id": claim["id"], "credential_id": cred_id, "round_id": rid})
                return {"claim_id": claim["id"], "ticket_id": claim["ticket_id"],
                        "credential_id": cred_id, "credential_token": cred_token}

            if existing_winner:
                winner_cred = self.store.fetchone("SELECT * FROM h_credentials WHERE id=?",
                                                  (existing_winner["credential_id"],))
                winner_info = {
                    "claim_id": existing_winner["id"], "ticket_id": existing_winner["ticket_id"],
                    "credential_id": existing_winner["credential_id"],
                    "credential_token": winner_cred["token"] if winner_cred else None,
                    "already_awarded": True,
                }

            for claim in pending:
                auth = self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?",
                                           (claim["auth_id"],)) if claim["auth_id"] else None
                valid = bool(auth and auth["status"] == "active"
                             and "diagnostic:claim" in jloads(auth["scopes"], []))
                if not valid:
                    self.store.execute(
                        "UPDATE h_claims SET status='rejected', decision='auth_invalid' WHERE id=?",
                        (claim["id"],))
                    rejected.append({"claim_id": claim["id"], "ticket_id": claim["ticket_id"],
                                     "reason": "授权不可验或已收回"})
                    self.audit("claim_rejected", release_id=rel["id"], ticket_id=claim["ticket_id"],
                               detail={"claim_id": claim["id"]})
                    continue
                if winner_info is None and int(round_row["consumed"]) < int(round_row["quota"]):
                    winner_info = award(claim)
                else:
                    self.store.execute(
                        "UPDATE h_claims SET status='deferred', decision='public_projection' WHERE id=?",
                        (claim["id"],))
                    ticket = self._get_ticket_row(claim["ticket_id"])
                    self.store.execute(
                        "UPDATE h_tickets SET status='awaiting_countersign', continuation=?, "
                        "continuation_note=?, updated_at=? WHERE id=?",
                        (ticket["id"], "本轮唯一私有凭据已归另一单；持公众投影继续补核或等候补签",
                         now_iso(), ticket["id"]))
                    self._append_timeline(ticket["id"], "claim_deferred",
                                          "未取得私有凭据，继续取得公众投影 / 等候补签")
                    self.audit("claim_deferred", release_id=rel["id"], ticket_id=ticket["id"],
                               audience=ticket["audience"], detail={"claim_id": claim["id"]})
                    # 另一方立即取得公众投影包并回写支持清单。
                    delivery = self.create_delivery({
                        "release": rel["id"], "ticket_id": ticket["id"],
                        "audience": ticket["audience"], "note": "仲裁后公众投影"})
                    deferred.append({"claim_id": claim["id"], "ticket_id": ticket["id"],
                                     "delivery_id": delivery["id"],
                                     "download_url": delivery["download_url"]})

            return {
                "ok": True, "release_no": rel["release_no"], "round_id": rid,
                "quota": int(round_row["quota"]), "order": order,
                "winner": winner_info, "deferred": deferred, "rejected": rejected,
                "message": "发布服务已按领取顺序仲裁：本轮仅送出一份私有诊断凭据",
            }

    def revoke_claim(self, claim_id: str, reason: str = "claim_right_revoked") -> dict:
        with self.lock:
            claim = self.store.fetchone("SELECT * FROM h_claims WHERE id=?", (claim_id,))
            if not claim:
                raise HandoffError(404, "CLAIM_NOT_FOUND", f"领取记录 {claim_id} 不存在")
            self.store.execute("UPDATE h_claims SET status='revoked' WHERE id=?", (claim_id,))
            if claim["auth_id"]:
                self.store.execute("UPDATE h_authorizations SET status='revoked', revoked_at=?, "
                                   "revoke_reason=? WHERE id=?", (now_iso(), f"claim:{reason}", claim["auth_id"]))
            if claim["credential_id"]:
                self.store.execute("UPDATE h_credentials SET status='revoked' WHERE id=?",
                                   (claim["credential_id"],))
            ticket = self._get_ticket_row(claim["ticket_id"])
            self._append_timeline(claim["ticket_id"], "claim_revoked", f"领取权已撤：{reason}")
            self.audit("claim_revoked", release_id=claim["release_id"], ticket_id=claim["ticket_id"],
                       audience=ticket["audience"], detail={"claim_id": claim_id, "reason": reason})
            return {"ok": True, "claim_id": claim_id, "ticket_id": claim["ticket_id"],
                    "status": "revoked",
                    "message": "领取权已撤销；已交付私件的归属仍锁定原本获准的协作单，不转移、不补发"}

    # ------------------------------------------------------------- 交付/分包
    def _winner_credential(self, release_id: str, ticket_id: str) -> dict | None:
        claim = self.store.fetchone(
            "SELECT * FROM h_claims WHERE release_id=? AND ticket_id=? AND status='won' "
            "ORDER BY seq DESC LIMIT 1", (release_id, ticket_id))
        if not claim or not claim["credential_id"]:
            return None
        cred = self.store.fetchone("SELECT * FROM h_credentials WHERE id=?", (claim["credential_id"],))
        return dict(cred) if cred else None

    def _historical_winner_credential(self, release_id: str, ticket_id: str) -> dict | None:
        """该单是否曾取得本轮私有凭据（含随后授权/领取权被撤销的情形）。"""
        cred = self._winner_credential(release_id, ticket_id)
        if cred:
            return cred
        row = self.store.fetchone(
            "SELECT * FROM h_credentials WHERE release_id=? AND ticket_id=? "
            "ORDER BY created_at DESC LIMIT 1", (release_id, ticket_id))
        return dict(row) if row else None

    def check_private_token(self, ticket: dict | None, presented: str | None,
                            delivery: dict | None = None) -> dict:
        """下载/导出私件时实时校验授权；旧签收只触发对当前授权状态的复查。"""
        if not presented:
            raise HandoffError(401, "PRIVATE_AUTH_REQUIRED",
                                "私有诊断资料需要有效授权凭据；无授权拒绝下载，可领取公开资料")
        ticket_id = ticket["id"] if ticket else (delivery or {}).get("ticket_id")
        if not ticket_id:
            raise HandoffError(403, "PRIVATE_NOT_BOUND", "私有资料必须绑定协作单")
        ticket_row = self._get_ticket_row(ticket_id)

        cred_row = self.store.fetchone("SELECT * FROM h_credentials WHERE token=?", (presented,))
        auth_row = self.store.fetchone("SELECT * FROM h_authorizations WHERE token=?", (presented,))
        receipt_match = bool(delivery and presented == delivery.get("receipt_token"))

        if cred_row:
            if cred_row["ticket_id"] != ticket_id:
                self._deny_private(delivery, ticket_id, "CREDENTIAL_SCOPE_MISMATCH",
                                   "凭据不属于该协作单")
            if cred_row["status"] != "issued":
                self._deny_private(delivery, ticket_id, "CREDENTIAL_REVOKED", "私有凭据已被撤销")
        elif auth_row:
            if auth_row["ticket_id"] and auth_row["ticket_id"] != ticket_id:
                self._deny_private(delivery, ticket_id, "AUTH_TICKET_MISMATCH", "授权不属于该协作单")
            if auth_row["status"] != "active":
                self._deny_private(delivery, ticket_id, "AUTH_REVOKED",
                                   "授权已收回：不能借中断前的签收恢复私有副本")
            if "diagnostic:download" not in jloads(auth_row["scopes"], []):
                self._deny_private(delivery, ticket_id, "DOWNLOAD_SCOPE_DENIED", "授权不含私有资料下载范围")
        elif receipt_match:
            # 签收令牌本身不是长期能力：必须复查该单当前授权与领取权状态。
            if ticket_row["auth_id"]:
                current_auth = self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?",
                                                   (ticket_row["auth_id"],))
                if not current_auth or current_auth["status"] != "active":
                    self._deny_private(delivery, ticket_id, "AUTH_REVOKED",
                                       "授权已收回，旧签收不能恢复私有副本；仅可领取公开资料")
            claim = self.store.fetchone(
                "SELECT * FROM h_claims WHERE ticket_id=? AND status='won' ORDER BY seq DESC LIMIT 1",
                (ticket_id,))
            if not claim or claim["status"] != "won":
                self._deny_private(delivery, ticket_id, "CLAIM_NOT_ENTITLED",
                                   "该协作单当前不再持有有效私有领取权")
        else:
            self._deny_private(delivery, ticket_id, "INVALID_TOKEN", "授权令牌/签收无法验证")

        # 统一的实时开关：协作单授权被收回或中标领取权被撤销，任何凭据/签收都失效。
        if ticket_row["auth_id"]:
            current_auth = self.store.fetchone("SELECT * FROM h_authorizations WHERE id=?",
                                               (ticket_row["auth_id"],))
            if current_auth and current_auth["status"] != "active":
                self._deny_private(delivery, ticket_id, "AUTH_REVOKED",
                                   "协作单授权已收回，私有诊断资料拒绝下载")
        if delivery and delivery.get("payload"):
            meta = jloads(delivery["payload"], {})
            claim_id = meta.get("claim_id")
            if claim_id:
                claim = self.store.fetchone("SELECT status FROM h_claims WHERE id=?", (claim_id,))
                if not claim or claim["status"] != "won":
                    self._deny_private(delivery, ticket_id, "CLAIM_REVOKED",
                                       "对应领取权已撤销，私件仍只归原本获准的那一单但下载被拒绝")
        return {"ticket": self._ticket_dict(ticket_row)}

    def _deny_private(self, delivery: dict | None, ticket_id: str, code: str, message: str) -> None:
        self.audit("private_download_denied", ticket_id=ticket_id,
                   detail={"code": code, "delivery_id": delivery["id"] if delivery else None,
                           "message": message})
        raise HandoffError(403, code, message, {
            "public_download": "/api/handoff/support-items?audience=external",
            "hint": "授权收回后仅可领取公开资料",
        })

    def create_delivery(self, data: dict, header_token: str | None = None, _seed: bool = False) -> dict:
        with self.lock:
            release_key = pick(data, "release", "release_no", "releaseNo", "version", "key", "发布号", "版本")
            rel = self.get_release(release_key)
            rid = rel["id"]
            audience_req = normalize_audience(pick(data, "audience", "受众", "scope") or "external")
            scope = str(pick(data, "scope", "包类型") or "").lower()
            ticket_id = pick(data, "ticket_id", "ticketId", "ticket", "协作单号")
            token = pick(data, "token", "auth_token", "authorization_token", "credential_token",
                         "receipt_token", "授权令牌", "凭据") or header_token
            ticket_row = self._get_ticket_row(ticket_id) if ticket_id else None
            if ticket_row and ticket_row["release_id"] != rid:
                raise HandoffError(400, "TICKET_RELEASE_MISMATCH", "协作单与发布号不匹配")
            sources = self.load_sources(rid)  # 缺失即 409，绝不跨版本充数

            default_summary = next((b for b in self._build_summaries(rid) if b["kind"] == "default"), None)
            diag_summary = next((b for b in self._build_summaries(rid) if b["kind"] == "diagnostic"), None)
            if not default_summary:
                self.build_release(rid, ["default"])
                default_summary = next(b for b in self._build_summaries(rid) if b["kind"] == "default")
            default_bundle = self._load_build_bundle(default_summary["id"])

            fault = None
            if diag_summary and diag_summary["has_diagnostic_map"]:
                fault = self._load_build_bundle(diag_summary["id"])["diagnostic_map"].get("fault")
            if fault is None:
                try:
                    fault = fixtures.build_fault(sources)
                except Exception:
                    fault = self._synthetic_fault(sources, rel["version"])

            compat = None
            if rel.get("compatible_id"):
                try:
                    compat = fixtures.compat_location()
                except Exception:
                    crow = self.store.fetchone("SELECT payload FROM h_releases WHERE id=?",
                                               (rel["compatible_id"],))
                    if crow:
                        compat = jloads(crow["payload"], {}).get("location")

            want_private = audience_req == "private" or scope == "private" or \
                (scope == "diagnostic") or audience_req in ("oem", "maintenance") and scope == "private"
            effective_audience = audience_req
            package_kind = "external"
            credential = None
            ticket_dict = self._ticket_dict(ticket_row) if ticket_row else None

            if ticket_row:
                historical_cred = self._historical_winner_credential(rid, ticket_row["id"])
                requests_private = want_private or audience_req == ticket_row["audience"] or \
                    pick(data, "package", "package_kind") == "private" or scope == "private"
                if requests_private and historical_cred:
                    # 该单曾是本轮唯一私有凭据的归属单：私件导出/下载必须实时通过
                    # 授权校验；授权或领取权被收回时直接拒绝，绝不静默降级为投影。
                    self.check_private_token(ticket_dict, token)
                    diag_bundle = self._load_build_bundle(diag_summary["id"]) if diag_summary else None
                    if diag_bundle is None:
                        self.build_release(rid, ["diagnostic"])
                        diag_summary = next(b for b in self._build_summaries(rid)
                                            if b["kind"] == "diagnostic")
                        diag_bundle = self._load_build_bundle(diag_summary["id"])
                    package_kind = "private"
                    effective_audience = ticket_row["audience"]
                    credential = historical_cred
                else:
                    # 从未中标本轮私凭据的协作单：只能取得公众投影
                    # （即使持有有效内部授权，本轮私件只有一份）。
                    package_kind = "projection" if requests_private else "external"
                    effective_audience = ticket_row["audience"]
            elif want_private:
                # 无协作单但携带凭据/授权：由令牌反查绑定单。
                checked = self.check_private_token(None, token)
                ticket_dict = checked["ticket"]
                ticket_row = self._get_ticket_row(ticket_dict["id"])
                winner_cred = self._winner_credential(rid, ticket_dict["id"])
                if not winner_cred:
                    raise HandoffError(403, "NO_PRIVATE_CREDENTIAL",
                                       "该协作单本轮未取得私有诊断凭据，仅可领取公众投影")
                credential = winner_cred
                diag_bundle = self._load_build_bundle(diag_summary["id"]) if diag_summary else None
                if diag_bundle is None:
                    self.build_release(rid, ["diagnostic"])
                    diag_summary = next(b for b in self._build_summaries(rid) if b["kind"] == "diagnostic")
                    diag_bundle = self._load_build_bundle(diag_summary["id"])
                package_kind = "private"
                effective_audience = ticket_row["audience"]

            include_compat = compat is not None and (
                ticket_row is None or ticket_row["flow"] == "maintenance_compat")

            if package_kind == "private":
                delivery_meta = {"round_id": credential["round_id"],
                                 "claim_id": self.store.fetchone(
                                     "SELECT claim_id FROM h_credentials WHERE id=?",
                                     (credential["id"],))["claim_id"],
                                 "credential_id": credential["id"],
                                 "authorized_at": now_iso()}
                zip_bytes, manifest = packages.build_private_zip(
                    release=rel, diagnostic_build=diag_bundle, sources=sources, fault=fault,
                    ticket=ticket_dict, credential=credential, delivery_meta=delivery_meta)
                source_body_count = len(sources)
                filename = f"internal-diagnostic-{rel['version']}-{effective_audience}.zip"
                payload_meta = delivery_meta
                ranges = self._private_ranges(fault)
            else:
                zip_bytes, manifest = packages.build_external_zip(
                    release=rel, default_build=default_bundle, sources=sources, fault=fault,
                    audience=effective_audience, ticket=ticket_dict,
                    compat=compat if include_compat else None,
                    package_kind=package_kind)
                scan = packages.scan_zip_source_bodies(zip_bytes, sources)
                if not scan["clean"]:
                    raise HandoffError(500, "SOURCE_BODY_LEAK", "对外包扫描发现源码正文",
                                       {"hits": scan["leak_hits"][:5]})
                source_body_count = 0
                label = "public-projection" if package_kind == "projection" else "external-collaboration"
                filename = f"{label}-{rel['version']}-{effective_audience}.zip"
                payload_meta = {"scan": {k: v for k, v in scan.items() if k != "leak_hits"}}
                ranges = self._public_ranges(fault, compat if include_compat else None, ticket_row)

            delivery_id = "DEL-PUBLIC-3.2.0" if _seed else new_id("DEL")
            receipt_token = "RCPT-PUBLIC-3.2.0" if _seed else f"RCPT-{secrets.token_hex(12)}"
            if self.store.fetchone("SELECT id FROM h_deliveries WHERE id=?", (delivery_id,)):
                if _seed:
                    return self._delivery_public(self.store.fetchone(
                        "SELECT * FROM h_deliveries WHERE id=?", (delivery_id,)))
                delivery_id = new_id("DEL")
            sha = packages.sha256_bytes(zip_bytes)
            try:
                file_count = len(zipfile.ZipFile(io.BytesIO(zip_bytes)).namelist())
            except Exception:
                file_count = 0
            ts = now_iso()
            self.store.insert("h_deliveries", {
                "id": delivery_id, "release_id": rid,
                "ticket_id": ticket_row["id"] if ticket_row else None,
                "audience": effective_audience, "package_kind": package_kind,
                "filename": filename, "sha256": sha, "size": len(zip_bytes),
                "zip": zip_bytes, "receipt_token": receipt_token,
                "source_body_count": source_body_count, "file_count": file_count,
                "created_at": "2026-12-08T08:05:00+00:00" if _seed else ts,
                "payload": json.dumps(payload_meta, ensure_ascii=False),
            })
            support_id = "SUP-PUBLIC-3.2.0" if _seed else new_id("SUP")
            self.store.insert("h_support_items", {
                "id": support_id, "delivery_id": delivery_id, "release_id": rid,
                "ticket_id": ticket_row["id"] if ticket_row else None,
                "audience": effective_audience,
                "title": f"{rel['title']}｜{package_kind}｜受众:{effective_audience}",
                "version": rel["version"], "package_kind": package_kind, "sha256": sha,
                "created_at": "2026-12-08T08:05:00+00:00" if _seed else ts,
            })
            if ticket_row:
                self._record_obtained_ranges(ticket_row["id"], ranges)
            self.audit("delivery_created", release_id=rid,
                       ticket_id=ticket_row["id"] if ticket_row else None,
                       audience=effective_audience,
                       detail={"delivery_id": delivery_id, "package_kind": package_kind,
                               "ticket_id": ticket_row["id"] if ticket_row else None,
                               "version": rel["version"], "release_no": rel["release_no"],
                               "sha256": sha, "size": len(zip_bytes),
                               "source_body_count": source_body_count,
                               "receipt_token": receipt_token})
            return self._delivery_public(self.store.fetchone(
                "SELECT * FROM h_deliveries WHERE id=?", (delivery_id,)), manifest=manifest)

    @staticmethod
    def _private_ranges(fault: dict) -> list[dict]:
        ranges = []
        loc = fault.get("location") or {}
        if loc:
            ranges.append({"entry_id": loc.get("entry_id"), "path": loc.get("path"),
                           "start_line": loc.get("start_line"), "end_line": loc.get("end_line"),
                           "symbol": loc.get("symbol"), "obtained_via": "private-diagnostic-map"})
        for frame in fault.get("stack", []):
            mapped = frame.get("mapped") or {}
            ranges.append({"entry_id": mapped.get("entry_id"), "path": mapped.get("path"),
                           "start_line": mapped.get("line"), "end_line": mapped.get("line"),
                           "symbol": frame.get("function"), "obtained_via": "stack-mapping"})
        return _dedupe_ranges(ranges)

    @staticmethod
    def _public_ranges(fault: dict, compat: dict | None, ticket_row: dict | None) -> list[dict]:
        ranges = []
        loc = fault.get("location") or {}
        if loc:
            ranges.append({"entry_id": loc.get("entry_id"), "path": loc.get("path"),
                           "start_line": loc.get("start_line"), "end_line": loc.get("end_line"),
                           "symbol": loc.get("symbol"), "obtained_via": "public-projection"})
        if compat and (not ticket_row or ticket_row["flow"] == "maintenance_compat"):
            ranges.append({"entry_id": compat.get("entry_id"), "path": compat.get("path"),
                           "start_line": compat.get("start_line"), "end_line": compat.get("end_line"),
                           "symbol": compat.get("symbol"), "release_no": compat.get("release_no"),
                           "version": compat.get("version"), "obtained_via": "compat-location"})
        return _dedupe_ranges(ranges)

    def _record_obtained_ranges(self, ticket_id: str, ranges: list[dict]) -> None:
        row = self._get_ticket_row(ticket_id)
        existing = jloads(row["obtained_ranges"], [])
        merged = _dedupe_ranges(existing + ranges)
        self.store.execute("UPDATE h_tickets SET obtained_ranges=?, obtained_at=?, updated_at=? WHERE id=?",
                           (json.dumps(merged, ensure_ascii=False), now_iso(), now_iso(), ticket_id))

    def _delivery_public(self, row: dict, manifest: dict | None = None) -> dict:
        rel = self.store.fetchone("SELECT release_no, version FROM h_releases WHERE id=?",
                                 (row["release_id"],))
        result = {
            "id": row["id"], "release_id": row["release_id"],
            "release_no": rel["release_no"] if rel else None,
            "version": rel["version"] if rel else None,
            "ticket_id": row["ticket_id"], "audience": row["audience"],
            "package_kind": row["package_kind"], "filename": row["filename"],
            "sha256": row["sha256"], "size": row["size"],
            "source_body_count": row["source_body_count"], "file_count": row["file_count"],
            "receipt_token": row["receipt_token"], "created_at": row["created_at"],
            "payload": jloads(row["payload"], {}),
            "download_url": f"/api/handoff/deliveries/{row['id']}/download",
            "receipt_download_url": f"/api/handoff/receipts/{row['receipt_token']}/download",
        }
        if manifest is not None:
            result["manifest"] = manifest
        return result

    def list_deliveries(self, release: str | None = None, ticket: str | None = None,
                        audience: str | None = None, kind: str | None = None) -> dict:
        sql = "SELECT * FROM h_deliveries WHERE 1=1"
        params: list[Any] = []
        if release:
            rel = self.resolve_release_row(release)
            sql += " AND release_id=?"
            params.append(rel["id"])
        if ticket:
            sql += " AND ticket_id=?"
            params.append(ticket)
        if audience:
            sql += " AND audience=?"
            params.append(normalize_audience(audience))
        if kind:
            sql += " AND package_kind=?"
            params.append(kind)
        sql += " ORDER BY created_at ASC"
        rows = self.store.fetchall(sql, tuple(params))
        return {"items": [self._delivery_public(r) for r in rows], "total": len(rows)}

    def get_delivery(self, delivery_id: str) -> dict:
        row = self.store.fetchone("SELECT * FROM h_deliveries WHERE id=?", (delivery_id,))
        if not row:
            raise HandoffError(404, "DELIVERY_NOT_FOUND", f"交付 {delivery_id} 不存在")
        return self._delivery_public(row)

    def download_delivery(self, delivery_id: str, token: str | None = None) -> tuple[str, bytes, dict]:
        row = self.store.fetchone("SELECT * FROM h_deliveries WHERE id=?", (delivery_id,))
        if not row:
            raise HandoffError(404, "DELIVERY_NOT_FOUND", f"交付 {delivery_id} 不存在")
        delivery_meta = self._delivery_public(row)
        if row["package_kind"] == "private":
            self.check_private_token(None, token, delivery=delivery_meta)
            self.audit("private_download_granted", release_id=row["release_id"],
                       ticket_id=row["ticket_id"], audience=row["audience"],
                       detail={"delivery_id": row["id"]})
        else:
            self.audit("public_download", release_id=row["release_id"],
                       ticket_id=row["ticket_id"], audience=row["audience"],
                       detail={"delivery_id": row["id"], "scope": "originally-approved-public"})
        return row["filename"], bytes(row["zip"]), delivery_meta

    def download_by_receipt(self, receipt_token: str, token: str | None = None) -> tuple[str, bytes, dict]:
        row = self.store.fetchone("SELECT * FROM h_deliveries WHERE receipt_token=?", (receipt_token,))
        if not row:
            raise HandoffError(404, "RECEIPT_NOT_FOUND", "签收凭证不存在")
        return self.download_delivery(row["id"], token or receipt_token)

    # ------------------------------------------------------------- 支持清单
    def list_support_items(self, audience: str | None = None, release: str | None = None,
                           ticket: str | None = None) -> dict:
        sql = "SELECT * FROM h_support_items WHERE 1=1"
        params: list[Any] = []
        if audience:
            sql += " AND audience=?"
            params.append(normalize_audience(audience))
        if release:
            rel = self.resolve_release_row(release)
            sql += " AND release_id=?"
            params.append(rel["id"])
        if ticket:
            sql += " AND ticket_id=?"
            params.append(ticket)
        sql += " ORDER BY created_at ASC, id ASC"
        rows = self.store.fetchall(sql, tuple(params))
        return {"items": rows, "total": len(rows),
                "note": "支持清单每项交付结果都带独立受众；重复导出按所选受众生成，不混入其它受众文件"}

    def add_support_item(self, data: dict) -> dict:
        with self.lock:
            rel = self.get_release(pick(data, "release", "release_no", "version"))
            item_id = new_id("SUP")
            ts = now_iso()
            self.store.insert("h_support_items", {
                "id": item_id,
                "delivery_id": pick(data, "delivery_id", "deliveryId"),
                "release_id": rel["id"],
                "ticket_id": pick(data, "ticket_id", "ticketId"),
                "audience": normalize_audience(pick(data, "audience", "受众") or "external"),
                "title": pick(data, "title") or "支持清单登记项",
                "version": rel["version"],
                "package_kind": pick(data, "package_kind", "kind"),
                "sha256": pick(data, "sha256", "digest"),
                "created_at": ts,
            })
            return {"ok": True, "item": self.store.fetchone("SELECT * FROM h_support_items WHERE id=?",
                                                           (item_id,))}

    # ------------------------------------------------------------- 完整性
    def integrity_report(self) -> dict:
        canonical = fixtures.canonical_sources()
        report = {"canonical_source_entries": len(canonical), "external_packages_checked": 0,
                  "private_packages": 0, "violations": [], "all_external_zero_source_body": True}
        deliveries = self.store.fetchall(
            "SELECT d.*, r.source_digest AS release_digest FROM h_deliveries d "
            "JOIN h_releases r ON r.id=d.release_id")
        for row in deliveries:
            sources = self.load_sources(row["release_id"])
            if row["package_kind"] == "private":
                report["private_packages"] += 1
                if row["source_body_count"] != len(sources):
                    report["violations"].append({"delivery_id": row["id"], "issue": "private body count mismatch"})
                continue
            report["external_packages_checked"] += 1
            scan = packages.scan_zip_source_bodies(bytes(row["zip"]), sources)
            if not scan["clean"] or row["source_body_count"] != 0:
                report["all_external_zero_source_body"] = False
                report["violations"].append({"delivery_id": row["id"], "scan": scan["leak_hits"][:10]})
        # 现建一份标准外部包做实时扫描。
        rel = self.get_release(fixtures.RELEASE_NO)
        default_bundle = self._load_build_bundle("BUILD-DEFAULT-3.2.0")
        fault = fixtures.build_fault(canonical)
        zip_bytes, _ = packages.build_external_zip(
            release=rel, default_build=default_bundle, sources=canonical, fault=fault,
            audience="external", compat=fixtures.compat_location())
        fresh_scan = packages.scan_zip_source_bodies(zip_bytes, canonical)
        report["fresh_external_scan"] = fresh_scan
        report["all_external_zero_source_body"] = report["all_external_zero_source_body"] and fresh_scan["clean"]
        return report

    def catalog(self) -> dict:
        return {
            "service": "diagnostic-handoff",
            "name": "对外诊断移交与受众协作包",
            "description": "同一源码的默认构建与隐藏映射诊断构建；对外包零源码正文，私有凭据单轮单份、授权实时校验。",
            "canonical_scenario": {
                "release_no": fixtures.RELEASE_NO, "version": fixtures.VERSION,
                "compatible_release_no": fixtures.COMPAT_RELEASE_NO,
                "compatible_version": fixtures.COMPAT_VERSION,
                "source_entries": 14, "round_id": fixtures.ROUND_ID,
                "tickets": [
                    {"id": fixtures.OEM_TICKET_ID, "flow": "oem_stack", "audience": "oem",
                     "auth_token": fixtures.OEM_TOKEN},
                    {"id": fixtures.MAINT_TICKET_ID, "flow": "maintenance_compat", "audience": "maintenance",
                     "auth_token": fixtures.MAINT_TOKEN},
                ],
            },
            "prefixes": ["/api/handoff", "/api/collab", "/api/diagnostic"],
            "key_flows": [
                "GET /api/handoff/releases — 发行记录（按发布号/版本严格解析）",
                "POST /api/handoff/releases/{key}/claims — 协作单领取诊断槽位（带授权令牌）",
                "POST /api/handoff/releases/{key}/arbitrate — 发布服务仲裁，唯一私有凭据归先到单",
                "POST /api/handoff/deliveries — 按受众打包并回写支持清单",
                "GET /api/handoff/deliveries/{id}/download?token= — 下载（私件实时鉴权）",
                "POST /api/handoff/authorizations/{id}/revoke — 收回授权",
                "POST /api/handoff/releases/{key}/rollback — 回滚并保留版本审计",
                "POST /api/handoff/releases/{key}/reopen — 重开两份协作单",
                "GET /api/handoff/support-items — 支持清单（每项独立受众）",
                "GET /api/handoff/audit — 交付版本审计",
            ],
        }


def _dedupe_ranges(ranges: list[dict]) -> list[dict]:
    seen: set[tuple] = set()
    result = []
    for item in ranges:
        key = (item.get("entry_id"), item.get("path"), item.get("start_line"),
               item.get("end_line"), item.get("release_no"), item.get("obtained_via"))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


handoff_service = HandoffService()
