"""从自有构建产物生成受众隔离的协作包。

硬约束：
- 对外包（external / projection）及其嵌套资料中，原始源码正文数量必须为 0；
- 私有诊断包才包含完整诊断映射与 14 个源文件正文，且只能由有效授权下载；
- 资源摘要（sha256）由实际写入包内的产物字节计算，外部接收人可自行核对。
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any, Iterable

from app.handoff import fixtures


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n").encode("utf-8")


def short(hash_value: str, length: int = 8) -> str:
    return hash_value[:length]


# ---------------------------------------------------------------------------
# 构建产物（同一源码 → 默认构建 / 隐藏映射诊断构建）
# ---------------------------------------------------------------------------

def _module_registry_js(sources: list[dict], *, version: str, release_no: str,
                        kind: str, source_digest: str, hidden_map: bool) -> str:
    rows = [
        {"id": item["id"], "path": item["path"], "sha256": item["sha256"],
         "lineCount": item["line_count"]}
        for item in sources
    ]
    return (
        "/* 网络舆情平台前端自有构建产物（"
        f"{kind}） version={version} release={release_no} hiddenMap={int(hidden_map)} */\n"
        f"/* sourceDigest={source_digest} */\n"
        "// 本产物只包含源码条目路径与摘要，不包含原始源码正文。\n"
        "export const BUILD_META = "
        + json.dumps(
            {
                "kind": kind,
                "version": version,
                "releaseNo": release_no,
                "hiddenMap": hidden_map,
                "sourceDigest": source_digest,
                "sourceEntryCount": len(sources),
            },
            ensure_ascii=False,
        )
        + ";\n"
        "export const SOURCE_REGISTRY = "
        + json.dumps(rows, ensure_ascii=False, indent=2)
        + ";\n"
        "export default BUILD_META;\n"
    )


def _styles_css(sources: list[dict], *, version: str) -> str:
    checkout = next((s for s in sources if s["path"].endswith("checkout.css")), None)
    digest_note = checkout["sha256"][:12] if checkout else "n/a"
    return (
        f"/* default styles bundle for release {version}; checkout.css digest {digest_note} */\n"
        ":root{--brand:#166554;--danger:#b42318;--line:#ccdad7;}\n"
        ".app-shell{min-height:100vh;background:#f1f5f1;color:#182d31;}\n"
        ".checkout-view{max-width:720px;margin:0 auto;padding:24px;display:grid;gap:16px;}\n"
        ".checkout-view button{background:var(--brand);color:#fff;border:0;border-radius:8px;padding:10px 22px;}\n"
        ".checkout-view .error{color:var(--danger);font-weight:600;}\n"
    )


def build_default_artifacts(release: dict, sources: list[dict]) -> dict:
    """默认构建：发布资源（HTML/JS/CSS），sourcemap 关闭，不含映射与源码正文。"""
    source_digest = release["source_digest"] or fixtures.source_digest(sources)
    js = _module_registry_js(
        sources, version=release["version"], release_no=release["release_no"],
        kind="default", source_digest=source_digest, hidden_map=False,
    ).encode("utf-8")
    js_hash = sha256_bytes(js)
    js_path = f"assets/index-{short(js_hash)}.js"

    css = _styles_css(sources, version=release["version"]).encode("utf-8")
    css_hash = sha256_bytes(css)
    css_path = f"assets/index-{short(css_hash)}.css"

    html = (
        "<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">\n"
        f"<meta name=\"release-no\" content=\"{release['release_no']}\">\n"
        f"<meta name=\"version\" content=\"{release['version']}\">\n"
        f"<link rel=\"stylesheet\" href=\"./{css_path}\">\n"
        f"<title>网络舆情智能预警平台 {release['version']}</title></head>\n"
        f"<body><div id=\"app\" data-release=\"{release['version']}\"></div>\n"
        f"<script type=\"module\" src=\"./{js_path}\"></script>\n"
        "</body></html>\n"
    ).encode("utf-8")

    artifacts = [
        {"path": "index.html", "role": "release-entry", "data": html, "sha256": sha256_bytes(html)},
        {"path": js_path, "role": "release-script", "data": js, "sha256": js_hash},
        {"path": css_path, "role": "release-style", "data": css, "sha256": css_hash},
    ]
    for item in artifacts:
        item["size"] = len(item["data"])
    return {
        "kind": "default",
        "hidden_map": False,
        "sourcemap": False,
        "source_digest": source_digest,
        "artifacts": artifacts,
        "resources": [
            {"path": a["path"], "size": a["size"], "sha256": a["sha256"], "role": a["role"]}
            for a in artifacts
        ],
    }


def build_diagnostic_artifacts(release: dict, sources: list[dict], fault: dict) -> dict:
    """诊断构建：同一源码 + 开启隐藏映射，产出带完整源码的隐藏映射。"""
    source_digest = release["source_digest"] or fixtures.source_digest(sources)
    js = _module_registry_js(
        sources, version=release["version"], release_no=release["release_no"],
        kind="diagnostic", source_digest=source_digest, hidden_map=True,
    ).encode("utf-8")
    js_hash = sha256_bytes(js)
    js_path = f"assets/index-diagnostic-{short(js_hash)}.js"
    js_with_map = js + f"\n//# sourceMappingURL=diagnostic-map.json\n".encode("utf-8")

    map_sources = []
    for item in sources:
        map_sources.append({
            "id": item["id"],
            "path": item["path"],
            "kind": item["kind"],
            "sha256": item["sha256"],
            "line_count": item["line_count"],
            "content": item["content"],
            "ranges": item.get("ranges", []),
        })

    diagnostic_map = {
        "map_type": "hidden-source-map",
        "hidden": True,
        "build_kind": "diagnostic",
        "release_no": release["release_no"],
        "version": release["version"],
        "formal_version": release.get("formal_version") or release["version"],
        "source_digest": source_digest,
        "source_entry_count": len(sources),
        "generated_artifact": js_path,
        "fault": fault,
        "stack": fault.get("stack", []),
        "sources": map_sources,
        "mappings": [
            {
                "generated": frame["generated"],
                "source": frame["mapped"],
                "symbol": frame.get("function"),
            }
            for frame in fault.get("stack", [])
        ],
    }
    map_data = json_bytes(diagnostic_map)

    artifacts = [
        {"path": js_path, "role": "diagnostic-script", "data": js_with_map,
         "sha256": sha256_bytes(js_with_map), "size": len(js_with_map)},
        {"path": "diagnostic-map.json", "role": "hidden-diagnostic-map", "data": map_data,
         "sha256": sha256_bytes(map_data), "size": len(map_data)},
    ]
    return {
        "kind": "diagnostic",
        "hidden_map": True,
        "sourcemap": "hidden",
        "source_digest": source_digest,
        "artifacts": artifacts,
        "diagnostic_map": diagnostic_map,
        "resources": [
            {"path": a["path"], "size": a["size"], "sha256": a["sha256"], "role": a["role"]}
            for a in artifacts
        ],
    }


# ---------------------------------------------------------------------------
# ZIP 装配
# ---------------------------------------------------------------------------

def _add_bytes(zf: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def _add_json(zf: zipfile.ZipFile, name: str, obj: Any) -> None:
    _add_bytes(zf, name, json_bytes(obj))


def _projection_entries(sources: list[dict]) -> list[dict]:
    """对外的映射投影：只保留定位与摘要，剥离正文。"""
    return [
        {
            "id": item["id"],
            "path": item["path"],
            "kind": item["kind"],
            "sha256": item["sha256"],
            "line_count": item["line_count"],
            "ranges": item.get("ranges", []),
            "source_body_included": False,
        }
        for item in sources
    ]


def _readme_external(release: dict, audience: str, ticket: dict | None) -> bytes:
    lines = [
        "# 对外协作诊断包（不含原始源码正文）",
        "",
        f"- 发布号：{release['release_no']}",
        f"- 正式版本：{release['version']}",
        f"- 源码快照摘要：{release.get('source_digest', '')}",
        f"- 受众：{audience}" + (f"（协作单 {ticket['id']} · {ticket['party']}）" if ticket else ""),
        "",
        "本包由平台自有构建产物生成，用于让外部维护者：",
        "1. 核对发布资源摘要：MANIFEST.json 与包内 release 资源的 SHA-256 一致；",
        "2. 指认故障位置：collaboration/locations.json 给出堆栈到源码条目的映射范围；",
        "3. 对照兼容发布位置：collaboration/compat-location.json（如适用）。",
        "",
        "包内（含嵌套资料）原始源码正文数量为 0；完整源码映射仅向持有效内部授权的",
        "中标协作单发放私有诊断凭据后另行下载。授权收回后，旧签收不得恢复私有副本。",
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def build_external_zip(
    *,
    release: dict,
    default_build: dict,
    sources: list[dict],
    fault: dict,
    audience: str,
    ticket: dict | None = None,
    compat: dict | None = None,
    package_kind: str = "external",
) -> tuple[bytes, dict]:
    """生成对外/公众投影 ZIP。返回 (zip_bytes, manifest)。"""
    buffer = io.BytesIO()
    projection = _projection_entries(sources)
    manifest: dict[str, Any] = {
        "package_type": "external-collaboration",
        "package_kind": package_kind,  # external | projection
        "audience": audience,
        "ticket_id": ticket["id"] if ticket else None,
        "ticket_flow": ticket["flow"] if ticket else None,
        "release_no": release["release_no"],
        "version": release["version"],
        "formal_version": release.get("formal_version") or release["version"],
        "release_status": release.get("status", "released"),
        "source_digest": release.get("source_digest"),
        "build": {
            "build_kind": "default",
            "build_id": default_build.get("id"),
            "hidden_map": False,
            "sourcemap": False,
        },
        "generated_from": "platform-owned build artifacts",
        "resources": default_build["resources"],
        "resource_count": len(default_build["resources"]),
        "fault_location": fault["location"],
        "fault": {
            "id": fault["id"],
            "error_type": fault["error_type"],
            "message": fault["message"],
            "generated_position": fault["generated_position"],
        },
        "stack_locations": fault["stack"],
        "mapping_projection": {
            "map_type": "source-map-projection",
            "entry_count": len(projection),
            "source_body_count": 0,
            "entries": projection,
        },
        "source_body_count": 0,
        "nested_source_body_count": 0,
        "integrity": {"algorithm": "sha256", "note": "资源摘要可对包内资源逐文件复算"},
    }
    if compat:
        manifest["compatible_release"] = {
            "release_no": compat["release_no"],
            "version": compat["version"],
            "same_logical_location": compat["same_logical_location"],
            "location": {
                "entry_id": compat["entry_id"],
                "path": compat["path"],
                "start_line": compat["start_line"],
                "end_line": compat["end_line"],
                "start_column": compat["start_column"],
                "end_column": compat["end_column"],
                "symbol": compat["symbol"],
            },
            "line_shift_vs_current": compat["line_shift_vs_current"],
            "difference": compat["difference"],
        }

    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _add_bytes(zf, "README.md", _readme_external(release, audience, ticket))
        _add_json(zf, "MANIFEST.json", manifest)
        _add_json(zf, "collaboration/locations.json", {
            "release_no": release["release_no"],
            "version": release["version"],
            "fault": fault,
        })
        _add_json(zf, "collaboration/mapping-projection.json", {
            "release_no": release["release_no"],
            "version": release["version"],
            "source_digest": release.get("source_digest"),
            "entry_count": len(projection),
            "source_body_count": 0,
            "entries": projection,
        })
        if compat:
            _add_json(zf, "collaboration/compat-location.json", compat)
        # 把默认构建的自有产物原样打入，接收人可复算摘要。
        for artifact in default_build["artifacts"]:
            _add_bytes(zf, artifact["path"], artifact["data"])

    data = buffer.getvalue()
    scan = scan_zip_source_bodies(data, sources)
    if scan["source_body_count"] != 0:
        raise RuntimeError(f"对外包源码正文泄漏：{scan}")
    manifest["package_sha256"] = sha256_bytes(data)
    return data, manifest


def build_private_zip(
    *,
    release: dict,
    diagnostic_build: dict,
    sources: list[dict],
    fault: dict,
    ticket: dict,
    credential: dict,
    delivery_meta: dict | None = None,
) -> tuple[bytes, dict]:
    """生成私有诊断包：完整隐藏映射 + 14 个原始源文件。仅授权路径调用。"""
    diag_map = diagnostic_build["diagnostic_map"]
    buffer = io.BytesIO()
    manifest = {
        "package_type": "internal-diagnostic",
        "package_kind": "private",
        "audience": ticket["audience"],
        "ticket_id": ticket["id"],
        "ticket_flow": ticket["flow"],
        "credential_id": credential["id"],
        "release_no": release["release_no"],
        "version": release["version"],
        "formal_version": release.get("formal_version") or release["version"],
        "release_status": release.get("status", "released"),
        "source_digest": release.get("source_digest"),
        "build": {
            "build_kind": "diagnostic",
            "build_id": diagnostic_build.get("id"),
            "hidden_map": True,
            "sourcemap": "hidden",
        },
        "resources": diagnostic_build["resources"],
        "source_entry_count": len(sources),
        "source_body_count": len(sources),
        "fault_location": fault["location"],
        "receipt": delivery_meta or {},
    }
    readme = (
        "# 内部诊断包（含完整源码映射）\n\n"
        f"发布号 {release['release_no']} / 正式版本 {release['version']}\n"
        f"协作单 {ticket['id']}（{ticket['party']}）\n"
        f"私有诊断凭据 {credential['id']}\n\n"
        "本包含 14 个源码条目正文与隐藏映射，仅限该协作单在本轮授权内核查使用；\n"
        "授权收回后下载将被拒绝，且不能用中断前签收恢复。\n"
    ).encode("utf-8")

    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _add_bytes(zf, "README-INTERNAL.md", readme)
        _add_json(zf, "MANIFEST.json", manifest)
        _add_json(zf, "diagnostic/diagnostic-map.json", diag_map)
        for item in sources:
            safe_path = item["path"].replace("/", "__").replace("\\", "__")
            _add_bytes(zf, f"diagnostic/sources/{item['id']}__{safe_path}", item["content"].encode("utf-8"))
        for artifact in diagnostic_build["artifacts"]:
            if artifact["path"] == "diagnostic-map.json":
                continue  # 已放在 diagnostic/ 下
            _add_bytes(zf, artifact["path"], artifact["data"])
        if delivery_meta:
            _add_json(zf, "RECEIPT.json", delivery_meta)

    data = buffer.getvalue()
    manifest["package_sha256"] = sha256_bytes(data)
    return data, manifest


# ---------------------------------------------------------------------------
# 零源码正文扫描（递归嵌套 zip）
# ---------------------------------------------------------------------------

def _iter_zip_text_files(zf: zipfile.ZipFile, prefix: str = "") -> Iterable[tuple[str, bytes]]:
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = f"{prefix}{info.filename}"
        data = zf.read(info)
        if info.filename.lower().endswith(".zip") or data[:2] == b"PK":
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as nested:
                    yield from _iter_zip_text_files(nested, prefix=f"{name}!/")
                continue
            except zipfile.BadZipFile:
                pass
        yield name, data


def scan_zip_source_bodies(zip_bytes: bytes, sources: list[dict]) -> dict:
    """扫描包内所有文本/嵌套资料，统计命中的原始源码正文数量。

    判定：任一文本成员包含某个源码条目的完整正文，或包含该条目任意长度 >=16
    的非空行，即记为一次源码正文泄漏。返回明细供审计与测试断言。
    """
    signatures: list[tuple[str, str, list[str]]] = []
    for item in sources:
        lines = [line.strip() for line in item["content"].splitlines() if len(line.strip()) >= 16]
        signatures.append((item["id"], item["path"], lines))

    hits: list[dict] = []
    file_count = 0
    nested_count = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name, data in _iter_zip_text_files(zf):
            file_count += 1
            if "!/" in name:
                nested_count += 1
            # 二进制资源（如压缩产物）也按文本尝试；源码正文都是 UTF-8 文本。
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            for entry_id, path, lines in signatures:
                if path in text and _contains_full_content(text, sources, entry_id):
                    hits.append({"member": name, "entry_id": entry_id, "path": path, "rule": "full-content"})
                    continue
                for line in lines:
                    if line in text:
                        hits.append({
                            "member": name, "entry_id": entry_id, "path": path,
                            "rule": "source-line", "snippet": line[:80],
                        })
                        break
    # 去重（同一成员同一条目只记一次）
    deduped: list[dict] = []
    seen = set()
    for hit in hits:
        key = (hit["member"], hit["entry_id"], hit["rule"])
        if key not in seen:
            seen.add(key)
            deduped.append(hit)
    return {
        "source_body_count": len({(h["member"], h["entry_id"]) for h in deduped}),
        "leak_hits": deduped,
        "text_members_scanned": file_count,
        "nested_members_scanned": nested_count,
        "clean": not deduped,
    }


def _contains_full_content(text: str, sources: list[dict], entry_id: str) -> bool:
    item = next((s for s in sources if s["id"] == entry_id), None)
    return bool(item and item["content"].strip() in text)
