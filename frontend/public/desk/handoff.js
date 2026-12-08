import { $, notify } from "./client.js";

const API = "/api/handoff";
const state = { releaseKey: "REL-2026-1208-01", tickets: [], release: null };

function log(message, error = false) {
  const box = $("h-log");
  const time = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  const line = `[${time}] ${message}\n`;
  box.textContent = (error ? line.replace(/^/, "✗ ") : line) + box.textContent;
  notify(message, error);
}

async function getJson(path) {
  const resp = await fetch(path, { headers: { Accept: "application/json" } });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const detail = body?.detail;
    const msg = typeof detail === "string" ? detail : detail?.message || `请求失败 ${resp.status}`;
    const err = new Error(msg);
    err.code = typeof detail === "object" ? detail?.code : undefined;
    throw err;
  }
  return body;
}

async function postJson(path, data = {}) {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(data),
  });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const detail = body?.detail;
    const msg = typeof detail === "string" ? detail : detail?.message || `请求失败 ${resp.status}`;
    const err = new Error(msg);
    err.code = typeof detail === "object" ? detail?.code : undefined;
    err.status = resp.status;
    throw err;
  }
  return body;
}

async function download(path, fallbackName) {
  const resp = await fetch(path);
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    const detail = body?.detail;
    throw new Error(typeof detail === "object" ? detail?.message : detail || `下载失败 ${resp.status}`);
  }
  const blob = await resp.blob();
  let name = fallbackName || "handoff-package.zip";
  const disposition = resp.headers.get("Content-Disposition") || "";
  const match = disposition.match(/filename="?([^"]+)"?/);
  if (match) name = match[1];
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  URL.revokeObjectURL(url);
  const bodyCount = resp.headers.get("X-Source-Body-Count");
  log(`已下载 ${name}（源码正文数 ${bodyCount ?? "?"}，${(blob.size / 1024).toFixed(1)} KB）`);
}

function esc(value) {
  return String(value ?? "—").replace(/[&<>"]/g, (ch) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
}

function statusTag(status) {
  const cls = ["revoked", "awaiting_countersign"].includes(status) ? "warn"
    : ["rolled_back", "revoked"].includes(status) ? "bad" : "good";
  return `<span class="tag ${cls}">${esc(status)}</span>`;
}

async function loadRelease() {
  const key = $("release-key").value.trim() || state.releaseKey;
  state.releaseKey = key;
  try {
    const d = await getJson(`${API}/releases/${encodeURIComponent(key)}`);
    state.release = d;
    const c = d.correlation || {};
    $("release-summary").textContent =
      `${d.release_no} / 正式版本 ${d.version} · 状态 ${d.status} · 源码条目 ${d.source_entries?.count ?? 0}` +
      ` · 同源码双构建 ${c.same_source ? "✓" : "✗"}`;
    const loc = d.fault?.location || {};
    const compat = d.compat?.location || {};
    const fu = d.follow_up || {};
    $("release-detail").innerHTML = `
      <div><b>故障位置：</b><code>${esc(loc.path)}:${esc(loc.start_line)}</code>
        （${esc(loc.symbol)}，${esc(d.fault?.error_type)}：${esc(d.fault?.message)}）</div>
      <div style="margin-top:6px"><b>兼容发布：</b>${esc(d.compat?.release_no || "—")} / ${esc(d.compat?.version || "—")}
        同一位置 <code>${esc(compat.path)}:${esc(compat.start_line)}</code>
        （行差 ${esc(compat.line_shift_vs_current)}）</div>
      <div style="margin-top:6px"><b>构建关联：</b>默认 <code>${esc(c.default_build_id)}</code>
        ｜诊断(隐藏映射) <code>${esc(c.diagnostic_build_id)}</code>
        ｜源码摘要 <code>${esc((c.source_digest || "").slice(0, 16))}…</code></div>
      <div style="margin-top:6px"><b>继续补核：</b><span class="tag warn">${esc(fu.continuation_ticket_id || "—")}</span></div>`;
    log(`发行记录已加载：${d.release_no}@${d.version}，14 源码条目，双构建同源=${c.same_source}`);
  } catch (err) {
    $("release-detail").textContent = `加载失败：${err.message}`;
    log(err.message, true);
  }
}

async function loadTickets() {
  try {
    const d = await getJson(`${API}/tickets?release=${encodeURIComponent(state.releaseKey)}`);
    state.tickets = d.items;
    const body = $("tickets-body");
    body.innerHTML = d.items.map((t) => {
      const ranges = t.obtained_ranges || [];
      const rangeText = ranges.length
        ? ranges.map((r) => `${esc(r.path?.split("/").pop())}:${esc(r.start_line)}${r.version ? `@${esc(r.version)}` : ""}`).join("、")
        : "暂无";
      const token = t.authorization?.token || "";
      const authStatus = t.authorization?.status || "—";
      const authCls = authStatus === "active" ? "good" : "bad";
      return `
      <tr data-ticket="${esc(t.id)}">
        <td><b>${esc(t.title)}</b><br><span class="muted">${esc(t.id)}<br>${esc(t.flow)} · ${esc(t.party)}</span></td>
        <td><span class="tag">${esc(t.audience)}</span></td>
        <td>${statusTag(t.status)}<br><span class="muted">服务：${esc(t.service_state)}</span>
          ${t.credential ? `<br><span class="tag good">私凭据 ${esc(t.credential.id)}</span>` : ""}</td>
        <td><code data-testid="auth-token">${esc(token)}</code><br>
          <span class="tag ${authCls}">${esc(authStatus)}</span></td>
        <td><span data-testid="ranges">${rangeText}</span><br>
          <span class="muted">补核：${esc(t.continuation || "—")}</span></td>
        <td><div class="row-actions">
          <button class="hbtn" data-action="claim" data-testid="claim-btn">领取/仲裁</button>
          <button class="hbtn secondary" data-action="export-public">导出公众投影</button>
          <button class="hbtn" data-action="export-private" data-testid="export-private-btn">导出私有诊断包</button>
          <button class="hbtn secondary" data-action="stop">停服务</button>
          <button class="hbtn secondary" data-action="start">恢复服务</button>
          <button class="hbtn secondary" data-action="countersign">候补签</button>
          <button class="hbtn secondary" data-action="reopen">重开单</button>
          <button class="hbtn danger" data-action="revoke-auth">撤授权</button>
        </div></td>
      </tr>`;
    }).join("");
    log(`协作单已加载：${d.total} 份`);
  } catch (err) {
    log(`协作单加载失败：${err.message}`, true);
  }
}

async function loadSupport() {
  const audience = $("support-audience").value;
  const qs = new URLSearchParams({ release: state.releaseKey });
  if (audience) qs.set("audience", audience);
  try {
    const d = await getJson(`${API}/support-items?${qs}`);
    const ticketToken = (ticketId) => state.tickets.find((t) => t.id === ticketId)?.authorization?.token || "";
    $("support-body").innerHTML = d.items.map((i) => {
      const privateKind = i.package_kind === "private";
      const token = privateKind ? ticketToken(i.ticket_id) : "";
      const url = `/api/handoff/deliveries/${encodeURIComponent(i.delivery_id)}/download${token ? `?token=${encodeURIComponent(token)}` : ""}`;
      return `<tr>
        <td class="muted">${esc((i.created_at || "").replace("T", " ").slice(0, 19))}</td>
        <td><span class="tag ${i.audience === "external" ? "" : "warn"}">${esc(i.audience)}</span></td>
        <td>${esc(i.package_kind)}</td>
        <td>${esc(i.version)}</td>
        <td><code>${esc((i.sha256 || "").slice(0, 10))}</code>
            <a class="dl" href="#" data-download="${esc(url)}" data-name="${esc(i.package_kind + "-" + i.audience + ".zip")}">下载</a></td>
      </tr>`;
    }).join("") || `<tr><td colspan="5" class="muted">暂无交付记录</td></tr>`;
    log(`支持清单已加载：${d.total} 项（每项独立受众）`);
  } catch (err) {
    log(`支持清单加载失败：${err.message}`, true);
  }
}

async function loadAudit() {
  try {
    const d = await getJson(`${API}/audit?release=${encodeURIComponent(state.releaseKey)}&limit=120`);
    $("h-log").textContent = d.items
      .map((e) => `${e.ts?.replace("T", " ").slice(0, 19)}  ${e.action}  ${e.audience || ""}  ${e.ticket_id || ""}  ${JSON.stringify(e.detail || {})}`)
      .join("\n");
  } catch (err) {
    $("h-log").textContent = `审计加载失败：${err.message}`;
  }
}

async function runIntegrity() {
  try {
    const r = await getJson(`${API}/integrity`);
    $("integrity-result").innerHTML =
      `标准源码条目 <b>${r.canonical_source_entries}</b>，已检对外包 <b>${r.external_packages_checked}</b>，` +
      `对外包源码正文为零：<b class="${r.all_external_zero_source_body ? "" : "bad"}">${r.all_external_zero_source_body ? "是 ✓" : "否 ✗"}</b>`;
    log(`零源码自检：${r.all_external_zero_source_body ? "通过" : `违规 ${JSON.stringify(r.violations)}`}`);
  } catch (err) {
    log(`自检失败：${err.message}`, true);
  }
}

// 事件委托：协作单行操作
$("tickets-body").addEventListener("click", async (event) => {
  const btn = event.target.closest("button[data-action]");
  if (!btn) return;
  const tr = btn.closest("tr[data-ticket]");
  const ticketId = tr.dataset.ticket;
  const ticket = state.tickets.find((t) => t.id === ticketId);
  const action = btn.dataset.action;
  btn.disabled = true;
  try {
    if (action === "claim") {
      const r = await postJson(`${API}/releases/${encodeURIComponent(state.releaseKey)}/claims`, {
        ticket_id: ticketId, token: ticket.authorization?.token,
      });
      const w = r.allocation?.winner;
      log(`领取完成：${ticketId} → ${r.claim.status}；仲裁胜者=${w?.ticket_id ?? "—"}`);
    } else if (action === "export-public") {
      const d = await postJson(`${API}/deliveries`, {
        release: state.releaseKey, ticket_id: ticketId, audience: ticket.audience,
        token: ticket.authorization?.token,
      });
      await download(d.download_url, d.filename);
      log(`${ticketId} 取得 ${d.package_kind}（source_body_count=${d.source_body_count}）`);
    } else if (action === "export-private") {
      const d = await postJson(`${API}/deliveries`, {
        release: state.releaseKey, ticket_id: ticketId, audience: ticket.audience,
        token: ticket.authorization?.token,
      });
      if (d.package_kind === "private") {
        const credToken = ticket.credential?.token || ticket.authorization?.token;
        await download(`${d.download_url}?token=${encodeURIComponent(credToken)}`, d.filename);
        log(`${ticketId} 取得私有诊断包（14 条源码正文）`);
      } else {
        await download(d.download_url, d.filename);
        log(`${ticketId} 本轮未获唯一私凭据，仅取得公众投影（${d.package_kind}）`);
      }
    } else if (action === "stop") {
      await postJson(`${API}/tickets/${encodeURIComponent(ticketId)}/stop`, { side: ticket.audience });
      log(`已停止 ${ticketId} 一侧服务`);
    } else if (action === "start") {
      await postJson(`${API}/tickets/${encodeURIComponent(ticketId)}/start`, { side: ticket.audience });
      log(`已恢复 ${ticketId} 服务`);
    } else if (action === "countersign") {
      await postJson(`${API}/tickets/${encodeURIComponent(ticketId)}/countersign`, { note: "控制台候补签" });
      log(`${ticketId} 已候补签（不增发私凭据）`);
    } else if (action === "reopen") {
      await postJson(`${API}/tickets/${encodeURIComponent(ticketId)}/reopen`, {});
      log(`${ticketId} 已重开`);
    } else if (action === "revoke-auth") {
      await postJson(`${API}/authorizations/${encodeURIComponent(ticket.authorization.id)}/revoke`,
        { reason: "控制台撤销领取权/授权" });
      log(`已收回 ${ticketId} 的授权；旧签收无法恢复私件`);
    }
    await Promise.all([loadTickets(), loadSupport(), loadAudit(), loadRelease()]);
  } catch (err) {
    log(`操作失败[${action}]：${err.message}${err.code ? `（${err.code}）` : ""}`, true);
  } finally {
    btn.disabled = false;
  }
});

// 支持清单下载委托（私有链接已带令牌）
$("support-body").addEventListener("click", (event) => {
  const link = event.target.closest("a[data-download]");
  if (!link) return;
  event.preventDefault();
  download(link.dataset.download, link.dataset.name).catch((err) => log(err.message, true));
});

$("load-release").addEventListener("click", loadRelease);
$("refresh-tickets").addEventListener("click", loadTickets);
$("refresh-support").addEventListener("click", loadSupport);
$("refresh-audit").addEventListener("click", loadAudit);
$("support-audience").addEventListener("change", loadSupport);
$("integrity").addEventListener("click", runIntegrity);

$("reset-scenario").addEventListener("click", async () => {
  await postJson(`${API}/reset`, {});
  log("标准场景已重置");
  await refreshAll();
});

$("arbitrate").addEventListener("click", async () => {
  try {
    const r = await postJson(`${API}/releases/${encodeURIComponent(state.releaseKey)}/arbitrate`, {});
    log(`仲裁完成：胜者=${r.winner?.ticket_id ?? "已有胜者"}；顺延=${(r.deferred || []).map((d) => d.ticket_id).join("、") || "无"}`);
    await refreshAll();
  } catch (err) {
    log(`仲裁失败：${err.message}`, true);
  }
});

$("reopen-all").addEventListener("click", async () => {
  try {
    const r = await postJson(`${API}/releases/${encodeURIComponent(state.releaseKey)}/reopen`, {});
    log(`两单已重开；继续补核=${r.follow_up?.continuation_ticket_id}`);
    await refreshAll();
  } catch (err) {
    log(`重开失败：${err.message}`, true);
  }
});

$("rollback").addEventListener("click", async () => {
  try {
    const r = await postJson(`${API}/releases/${encodeURIComponent(state.releaseKey)}/rollback`,
      { to: "REL-2026-1021-02", reason: "控制台回滚到兼容发布 3.1.4" });
    log(`已回滚：${r.release_no} → ${r.rollback_to}（交付版本仍可审计）`);
    await refreshAll();
  } catch (err) {
    log(`回滚失败：${err.message}`, true);
  }
});

$("export-external").addEventListener("click", async () => {
  try {
    const d = await postJson(`${API}/deliveries`, { release: state.releaseKey, audience: "external" });
    await download(d.download_url, d.filename);
    await loadSupport();
  } catch (err) {
    log(`对外包导出失败：${err.message}`, true);
  }
});

async function refreshAll() {
  await loadRelease();
  await loadTickets();
  await loadSupport();
  await loadAudit();
  runIntegrity();
}

refreshAll().catch((err) => log(`初始化失败：${err.message}`, true));
