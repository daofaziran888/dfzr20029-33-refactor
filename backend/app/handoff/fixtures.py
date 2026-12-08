"""对外诊断移交场景的固定素材。

同一套前端源码（14 个源码条目）分别用于：
- 默认构建（只产出发布资源与摘要，不带映射）；
- 开启隐藏映射的诊断构建（产出带完整源码正文的映射，仅内部凭据可下载）。

叙事中的关键故障位置固定在 SRC-07（结算页提交），
原厂流程核查堆栈映射，维护流程对照兼容发布 3.1.4 中的同一位置。
"""
from __future__ import annotations

import hashlib

# ---------------------------------------------------------------------------
# 发布号 / 正式版本
# ---------------------------------------------------------------------------

RELEASE_NO = "REL-2026-1208-01"
VERSION = "3.2.0"
RELEASE_TITLE = "舆情平台前端 3.2.0 正式发布"

COMPAT_RELEASE_NO = "REL-2026-1021-02"
COMPAT_VERSION = "3.1.4"
COMPAT_TITLE = "舆情平台前端 3.1.4 兼容发布"

ROUND_ID = "ROUND-20261208-01"
APPROVED_BY = "user"  # 用户只批准本轮处理

OEM_TICKET_ID = "COLLAB-OEM-20261208-01"
MAINT_TICKET_ID = "COLLAB-MAINT-20261208-01"

OEM_AUTH_ID = "AUTH-OEM-STACK-20261208"
MAINT_AUTH_ID = "AUTH-MAINT-COMPAT-20261208"

# 可验的内部授权令牌（本地演示平台无登录体系，授权是领域内的可校验凭据）。
OEM_TOKEN = "HAT-OEM-STACK-20261208-01"
MAINT_TOKEN = "HAT-MAINT-COMPAT-20261208-01"

OEM_SCOPES = ["diagnostic:claim", "diagnostic:download", "stack:verify"]
MAINT_SCOPES = ["diagnostic:claim", "diagnostic:download", "compat:compare"]

FAULT_ENTRY_ID = "SRC-07"
FAULT_SYMBOL = "submitOrder"
FAULT_MESSAGE = "Cannot read properties of undefined (reading 'trim')"
FAULT_ERROR_TYPE = "TypeError"

# ---------------------------------------------------------------------------
# 14 个源码条目（内部映射中携带完整正文；外部包绝不携带这些正文）
# ---------------------------------------------------------------------------

_SRC_01 = """import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import router from './router'
import './styles/global.css'
import { registerReleaseResources } from './config/release'

// 正式版本启动入口：3.2.0 开启了发布资源摘要校验。
registerReleaseResources()

const app = createApp(App)
app.use(createPinia())
app.use(router)
app.mount('#app')
"""

_SRC_02 = """<script setup lang="ts">
import { RouterView } from 'vue-router'
import AppHeader from './components/AppHeader.vue'
import AppFooter from './components/AppFooter.vue'

// 根组件：承载发布版本号与全局故障边界。
const releaseVersion = '3.2.0'
</script>

<template>
  <div class="app-shell" :data-release="releaseVersion">
    <AppHeader :version="releaseVersion" />
    <main class="app-main">
      <RouterView />
    </main>
    <AppFooter />
  </div>
</template>
"""

_SRC_03 = """import { createRouter, createWebHistory } from 'vue-router'
import ReleaseView from '@/views/ReleaseView.vue'
import CheckoutView from '@/views/CheckoutView.vue'
import { useReleaseGuard } from '@/api/release'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'release', component: ReleaseView },
    { path: '/checkout', name: 'checkout', component: CheckoutView },
  ],
})

// 进入结算页前核对当前发布资源摘要，缺失时不得回退到其它版本。
router.beforeEach(async (to) => {
  if (to.name === 'checkout') {
    await useReleaseGuard().assertResourcesReady()
  }
  return true
})

export default router
"""

_SRC_04 = """/** 统一请求封装：注入发布号与授权头，错误体保留定位信息。 */
const API_BASE = import.meta.env.VITE_API_BASE ?? ''

export interface RequestOptions extends RequestInit {
  releaseNo?: string
  authToken?: string
}

export async function request(path: string, options: RequestOptions = {}): Promise<Response> {
  const { releaseNo, authToken, headers, ...init } = options
  const finalHeaders = new Headers(headers)
  finalHeaders.set('Content-Type', 'application/json')
  if (releaseNo) finalHeaders.set('X-Release-No', releaseNo)
  if (authToken) finalHeaders.set('X-Handoff-Token', authToken)
  return fetch(path.startsWith('http') ? path : `${API_BASE}${path}`, {
    ...init,
    headers: finalHeaders,
  })
}

export async function fetchJson<T>(path: string, options?: RequestOptions): Promise<T> {
  const response = await request(path, options)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body?.detail?.message ?? `请求失败 ${response.status}`)
  }
  return response.json() as Promise<T>
}
"""

_SRC_05 = """import { fetchJson } from './client'
import { sha256Text } from '@/utils/digest'

export interface ReleaseResource {
  path: string
  size: number
  sha256: string
  role: string
}

export interface ReleaseRecord {
  releaseNo: string
  version: string
  sourceDigest: string
  status: 'released' | 'rolled_back'
  resources: ReleaseResource[]
}

let cache: ReleaseRecord | null = null

export async function loadRelease(releaseNo: string): Promise<ReleaseRecord> {
  // 严格按发布号取发行记录；资料缺失由后端返回 404，前端不得换版本充数。
  cache = await fetchJson<ReleaseRecord>(`/api/handoff/releases/${encodeURIComponent(releaseNo)}`)
  return cache
}

export function useReleaseGuard() {
  return {
    async assertResourcesReady() {
      if (!cache) throw new Error('发行记录未加载')
      const expected = cache.resources.map((item) => item.sha256)
      if (expected.length === 0) throw new Error('发布资源摘要为空')
      return cache
    },
  }
}

export async function verifyResourceDigest(resource: ReleaseResource, bytes: string): Promise<boolean> {
  return sha256Text(bytes) === resource.sha256
}
"""

_SRC_06 = """<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { loadRelease } from '@/api/release'
import { RELEASE_NO } from '@/config/release'

const release = ref<Awaited<ReturnType<typeof loadRelease>> | null>(null)
const digestOk = ref<Record<string, boolean>>({})

onMounted(async () => {
  release.value = await loadRelease(RELEASE_NO)
})
</script>

<template>
  <section class="release-page" data-testid="release-page">
    <h2>发布资源核对</h2>
    <p v-if="release">正式版本 {{ release.version }} · 发布号 {{ release.releaseNo }}</p>
    <ul>
      <li v-for="item in release?.resources ?? []" :key="item.path">
        <code>{{ item.path }}</code>
        <span class="digest">{{ item.sha256.slice(0, 12) }}</span>
      </li>
    </ul>
    <RouterLink to="/checkout">前往结算页</RouterLink>
  </section>
</template>
"""

# 关键故障条目：注意 submitOrder 中读取 form.coupon.trim()，
# 而 3.2.0 的 CouponInput 在优惠券为空时不再回写 coupon 字段，导致 undefined。
_SRC_07 = """<script setup lang="ts">
import { reactive, ref } from 'vue'
import { submitOrderApi } from '@/api/order'
import { useCartStore } from '@/store/cart'
import CouponInput from '@/components/CouponInput.vue'

const cart = useCartStore()
const submitting = ref(false)
const errorMessage = ref('')

// 结算表单：3.2.0 起优惠券字段改名为 couponCode，
// 但提交逻辑仍读取旧字段 form.coupon，空优惠券时为 undefined。
const form = reactive({
  contact: '',
  address: '',
  coupon: undefined as string | undefined,
})

async function submitOrder() {
  submitting.value = true
  errorMessage.value = ''
  try {
    // 故障点：form.coupon 为 undefined，.trim() 抛出 TypeError，
    // 堆栈经诊断构建映射回当前源码中的故障行（列 24）。
    const couponCode = form.coupon.trim()
    const order = await submitOrderApi({
      contact: form.contact,
      address: form.address,
      couponCode: couponCode || null,
      items: cart.items,
    })
    cart.clear()
    return order
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : '提交失败'
    throw err
  } finally {
    submitting.value = false
  }
}

function onSubmit() {
  // 表单提交入口：未做空值保护，直接进入 submitOrder。
  void submitOrder()
}
</script>

<template>
  <section class="checkout-view" data-testid="checkout-view">
    <h2>订单结算</h2>
    <CouponInput v-model:code="form.couponCode" />
    <label>联系人<input v-model="form.contact" /></label>
    <label>地址<input v-model="form.address" /></label>
    <button data-testid="submit-order" :disabled="submitting" @click="onSubmit">
      提交订单
    </button>
    <p v-if="errorMessage" class="error" data-testid="checkout-error">{{ errorMessage }}</p>
  </section>
</template>
"""

_SRC_08 = """<script setup lang="ts">
import { ref } from 'vue'

// 优惠券输入组件：3.2.0 对外暴露的是 code（couponCode），
// 不再向旧的 coupon 字段回写任何值。
const code = defineModel<string>('code', { default: '' })
const validating = ref(false)

async function validateCoupon() {
  validating.value = true
  try {
    // 仅校验新字段 couponCode；空串表示未使用优惠券。
    return (code.value ?? '').trim().length === 0 || code.value.length <= 32
  } finally {
    validating.value = false
  }
}

defineExpose({ validateCoupon })
</script>

<template>
  <div class="coupon-input">
    <label>优惠券码
      <input v-model="code" maxlength="32" placeholder="无优惠券可留空" />
    </label>
    <button type="button" :disabled="validating" @click="validateCoupon">校验</button>
  </div>
</template>
"""

_SRC_09 = """import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { formatMoney } from '@/utils/format'

interface CartItem {
  sku: string
  title: string
  priceCents: number
  quantity: number
}

export const useCartStore = defineStore('cart', () => {
  const items = ref<CartItem[]>([])
  const totalCents = computed(() =>
    items.value.reduce((sum, item) => sum + item.priceCents * item.quantity, 0),
  )
  const totalText = computed(() => formatMoney(totalCents.value))

  function add(item: CartItem) {
    const existing = items.value.find((row) => row.sku === item.sku)
    if (existing) existing.quantity += item.quantity
    else items.value.push({ ...item })
  }

  function clear() {
    items.value = []
  }

  return { items, totalCents, totalText, add, clear }
})
"""

_SRC_10 = """/** 金额与文本格式化工具：结算页展示与提交共用。 */
export function formatMoney(cents: number): string {
  if (!Number.isFinite(cents) || cents < 0) return '¥0.00'
  return `¥${(cents / 100).toFixed(2)}`
}

export function truncate(text: string, max = 48): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text
}

export function normalizeWhitespace(text: string): string {
  return text.replace(/\\s+/g, ' ').trim()
}
"""

_SRC_11 = """/** 资源摘要工具：用 Web Crypto 计算发布资源 SHA-256。 */
export async function sha256Bytes(data: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', data)
  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, '0'))
    .join('')
}

export async function sha256Text(text: string): Promise<string> {
  return sha256Bytes(new TextEncoder().encode(text))
}

export function shortDigest(digest: string, length = 12): string {
  return digest.slice(0, length)
}
"""

_SRC_12 = """// 发布配置：同一源码树在同一正式版本下产出默认构建与诊断构建。
export const RELEASE_NO = 'REL-2026-1208-01'
export const APP_VERSION = '3.2.0'
export const COMPAT_RELEASE_NO = 'REL-2026-1021-02'
export const COMPAT_VERSION = '3.1.4'

// 诊断构建开启隐藏映射（hidden source map），仅内部授权凭据可下载完整映射。
export const DIAGNOSTIC_BUILD = {
  kind: 'diagnostic',
  hiddenMap: true,
  mapFile: 'diagnostic-map.json',
  sourceEntryCount: 14,
} as const

export const DEFAULT_BUILD = {
  kind: 'default',
  hiddenMap: false,
  sourcemap: false,
} as const
"""

_SRC_13 = """:root {
  --checkout-accent: #166554;
  --checkout-danger: #b42318;
  --checkout-line: #ccdad7;
}

.checkout-view {
  max-width: 720px;
  margin: 0 auto;
  padding: 24px;
  display: grid;
  gap: 16px;
}

.checkout-view label {
  display: grid;
  gap: 6px;
  font-weight: 600;
}

.checkout-view input {
  padding: 10px 12px;
  border: 1px solid var(--checkout-line);
  border-radius: 8px;
  font: inherit;
}

.checkout-view button {
  justify-self: start;
  padding: 10px 22px;
  border: 0;
  border-radius: 8px;
  background: var(--checkout-accent);
  color: #fff;
  font-size: 15px;
  cursor: pointer;
}

.checkout-view .error {
  color: var(--checkout-danger);
  font-weight: 600;
}
"""

_SRC_14 = """// 发布类型定义：发行记录、构建产物与协作受众。
export type BuildKind = 'default' | 'diagnostic'
export type Audience = 'external' | 'oem' | 'maintenance' | 'internal'
export type TicketFlow = 'oem_stack' | 'maintenance_compat'

export interface SourceEntry {
  id: string
  path: string
  kind: string
  sha256: string
  lineCount: number
  // 仅诊断构建映射携带正文；对外包中该字段必须缺省。
  content?: string
}

export interface LocationRange {
  entryId: string
  path: string
  startLine: number
  endLine: number
  startColumn?: number
  endColumn?: number
  symbol?: string
}

export interface CollaborationTicket {
  id: string
  releaseNo: string
  flow: TicketFlow
  audience: Audience
  status: 'open' | 'claimed' | 'awaiting_countersign' | 'reopened' | 'revoked'
}
"""


def _entry(entry_id: str, path: str, kind: str, content: str, ranges: list[dict] | None = None) -> dict:
    lines = content.splitlines()
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return {
        "id": entry_id,
        "path": path,
        "kind": kind,
        "language": "vue" if path.endswith(".vue") else ("css" if path.endswith(".css") else "typescript"),
        "content": content,
        "sha256": digest,
        "line_count": len(lines),
        "ranges": ranges or [],
    }


def _line_of(content: str, needle: str, occurrence: int = 1) -> int:
    count = 0
    for index, line in enumerate(content.splitlines(), start=1):
        if needle in line:
            count += 1
            if count == occurrence:
                return index
    raise RuntimeError(f"锚点行未找到：{needle}")


def _checkout_ranges(content: str) -> list[dict]:
    fault_line = _line_of(content, "form.coupon.trim()")
    caller_line = _line_of(content, "void submitOrder()")
    click_line = _line_of(content, '@click="onSubmit"')
    return [
        {"entry_id": "SRC-07", "path": "src/views/CheckoutView.vue",
         "start_line": fault_line, "end_line": fault_line, "start_column": 24, "end_column": 40,
         "symbol": "submitOrder", "role": "fault"},
        {"entry_id": "SRC-07", "path": "src/views/CheckoutView.vue",
         "start_line": caller_line, "end_line": caller_line, "start_column": 9, "end_column": 23,
         "symbol": "onSubmit", "role": "caller"},
        {"entry_id": "SRC-07", "path": "src/views/CheckoutView.vue",
         "start_line": click_line, "end_line": click_line, "start_column": 0, "end_column": 24,
         "symbol": "handleClick", "role": "template-handler"},
    ]


def canonical_sources() -> list[dict]:
    """返回固定的 14 个源码条目（顺序即映射中的条目顺序）。"""
    sources = [
        _entry("SRC-01", "src/main.ts", "typescript", _SRC_01),
        _entry("SRC-02", "src/App.vue", "vue", _SRC_02),
        _entry("SRC-03", "src/router/index.ts", "typescript", _SRC_03),
        _entry("SRC-04", "src/api/client.ts", "typescript", _SRC_04),
        _entry("SRC-05", "src/api/release.ts", "typescript", _SRC_05),
        _entry("SRC-06", "src/views/ReleaseView.vue", "vue", _SRC_06),
        _entry("SRC-07", "src/views/CheckoutView.vue", "vue", _SRC_07,
               _checkout_ranges(_SRC_07)),
        _entry("SRC-08", "src/components/CouponInput.vue", "vue", _SRC_08),
        _entry("SRC-09", "src/store/cart.ts", "typescript", _SRC_09),
        _entry("SRC-10", "src/utils/format.ts", "typescript", _SRC_10),
        _entry("SRC-11", "src/utils/digest.ts", "typescript", _SRC_11),
        _entry("SRC-12", "src/config/release.ts", "typescript", _SRC_12),
        _entry("SRC-13", "src/styles/checkout.css", "css", _SRC_13),
        _entry("SRC-14", "src/types/release.ts", "typescript", _SRC_14),
    ]
    return sources


def fault_line_number(sources: list[dict] | None = None) -> int:
    sources = sources or canonical_sources()
    entry = next(item for item in sources if item["id"] == FAULT_ENTRY_ID)
    return _line_of(entry["content"], "form.coupon.trim()")


def build_fault(sources: list[dict] | None = None) -> dict:
    """构造堆栈核查用的故障定位（生成位置 → 源码映射位置）。"""
    sources = sources or canonical_sources()
    entry = next(item for item in sources if item["id"] == FAULT_ENTRY_ID)
    content = entry["content"]
    line = _line_of(content, "form.coupon.trim()")
    caller_line = _line_of(content, "void submitOrder()")
    click_line = _line_of(content, '@click="onSubmit"')
    return {
        "id": "FAULT-320-01",
        "title": "结算页未使用优惠券时提交触发 TypeError",
        "error_type": FAULT_ERROR_TYPE,
        "message": FAULT_MESSAGE,
        "release_no": RELEASE_NO,
        "version": VERSION,
        "source_digest": source_digest(sources),
        "generated_artifact": "assets/index-7f3c9a1e.js",
        "generated_position": {"line": 1, "column": 18423},
        "location": {
            "entry_id": FAULT_ENTRY_ID,
            "path": "src/views/CheckoutView.vue",
            "start_line": line,
            "end_line": line,
            "start_column": 24,
            "end_column": 40,
            "symbol": FAULT_SYMBOL,
        },
        "stack": [
            {
                "frame": 0,
                "function": FAULT_SYMBOL,
                "generated": {"artifact": "assets/index-7f3c9a1e.js", "line": 1, "column": 18423},
                "mapped": {"entry_id": "SRC-07", "path": "src/views/CheckoutView.vue",
                           "line": line, "column": 24},
            },
            {
                "frame": 1,
                "function": "onSubmit",
                "generated": {"artifact": "assets/index-7f3c9a1e.js", "line": 1, "column": 18310},
                "mapped": {"entry_id": "SRC-07", "path": "src/views/CheckoutView.vue",
                           "line": caller_line, "column": 9},
            },
            {
                "frame": 2,
                "function": "handleClick",
                "generated": {"artifact": "assets/index-7f3c9a1e.js", "line": 1, "column": 9120},
                "mapped": {"entry_id": "SRC-07", "path": "src/views/CheckoutView.vue",
                           "line": click_line, "column": 12},
            },
        ],
    }


# ---------------------------------------------------------------------------
# 兼容发布 3.1.4 的同一位置（维护流程对照）
# ---------------------------------------------------------------------------

_COMPAT_SRC_07 = """<script setup lang="ts">
import { reactive, ref } from 'vue'
import { submitOrderApi } from '@/api/order'
import { useCartStore } from '@/store/cart'

const cart = useCartStore()
const submitting = ref(false)

// 兼容发布 3.1.4：优惠券字段仍叫 coupon，且提交前做空值保护。
const form = reactive({
  contact: '',
  address: '',
  coupon: '',
})

async function submitOrder() {
  submitting.value = true
  try {
    // 同一逻辑位置：旧版本对空优惠券做了兜底，不会抛 TypeError。
    const couponCode = (form.coupon || '').trim()
    const order = await submitOrderApi({
      contact: form.contact,
      address: form.address,
      couponCode: couponCode || null,
      items: cart.items,
    })
    cart.clear()
    return order
  } finally {
    submitting.value = false
  }
}

function onSubmit() {
  void submitOrder()
}
</script>

<template>
  <section class="checkout-view" data-testid="checkout-view">
    <h2>订单结算（兼容版）</h2>
    <label>联系人<input v-model="form.contact" /></label>
    <label>地址<input v-model="form.address" /></label>
    <button data-testid="submit-order" :disabled="submitting" @click="onSubmit">提交订单</button>
  </section>
</template>
"""


def compat_sources() -> list[dict]:
    """兼容发布源码：与当前发布共享同一批路径，故障同位置有保护写法。"""
    sources = canonical_sources()
    compat = []
    for item in sources:
        if item["id"] == "SRC-07":
            content = _COMPAT_SRC_07
            compat.append(_entry("SRC-07", item["path"], "vue", content, [
                {"entry_id": "SRC-07", "path": item["path"],
                 "start_line": 20, "end_line": 20, "start_column": 24, "end_column": 46,
                 "symbol": "submitOrder", "role": "compat-same-location"},
            ]))
        else:
            # 兼容版其余条目沿用同一路径与摘要口径（内容为版本对应快照）。
            compat.append(_entry(item["id"], item["path"], item["kind"], item["content"], item.get("ranges", [])))
    return compat


def compat_location() -> dict:
    sources = compat_sources()
    entry = next(item for item in sources if item["id"] == "SRC-07")
    line = next(
        index for index, line_text in enumerate(entry["content"].splitlines(), start=1)
        if "(form.coupon || '').trim()" in line_text
    )
    return {
        "release_no": COMPAT_RELEASE_NO,
        "version": COMPAT_VERSION,
        "title": COMPAT_TITLE,
        "entry_id": "SRC-07",
        "path": "src/views/CheckoutView.vue",
        "start_line": line,
        "end_line": line,
        "start_column": 24,
        "end_column": 46,
        "symbol": "submitOrder",
        "same_logical_location": True,
        "line_shift_vs_current": fault_line_number() - line,
        "difference": "兼容版使用 (form.coupon || '').trim() 空值兜底；3.2.0 改名 couponCode 后旧字段为 undefined。",
        "source_sha256": entry["sha256"],
    }


def source_digest(sources: list[dict]) -> str:
    """同一源码树的确定性摘要：两个构建必须一致。"""
    h = hashlib.sha256()
    for item in sorted(sources, key= lambda x: x["path"]):
        h.update(item["path"].encode("utf-8"))
        h.update(b"\0")
        h.update(item["content"].encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()
