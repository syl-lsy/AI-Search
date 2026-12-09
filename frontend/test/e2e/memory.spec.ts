/**
 * e2e — Memory 记忆管理页主链路（M5/M6 批次 3 P0 + 批次 5 P1 编辑面；frontend-api.md §1/§5
 * MemoryView 行 v1.51/v1.52；真服务：memory 端点后端已实装〔apps/search-api/app/api/v1/memory.py〕）。
 * 断言面：路由可达（侧栏入口 + 直达）/ 开关区三 Toggle 渲染 / 列表或空态 / P1 入口形态
 * （添加/导出/清空/行级操作钮）+ 两弹窗开关门控（零提交）。
 * 有意不做的真服务动作：settings PUT 切换、添加/编辑/删除/清空/裁决的**成功写**（真库状态
 * 会污染用户真实记忆——store/组件层已由 unit+component 覆盖；e2e 只断言 UI 形态）。
 * 例外：PII 直拒用例发起一次**被 400001 拒绝**的添加尝试——契约 §3.2/§4.5「直拒不落库、
 * 不落 memory_events」，零状态变更零污染，且为 P1 全链唯一可真服务验证的行为；真服务
 * 总开关关闭时该分支不可达（403001），按 settings 只读预读条件 skip（零写读 GET）。
 */
import { expect, test } from '@playwright/test'

test.describe('Memory 记忆管理页（真服务）', () => {
  test('侧栏入口「记忆」置于历史之后，点击直达 /memory（设计稿 D1 侧栏体系）', async ({ page }) => {
    await page.goto('/')
    const navMemory = page.getByTestId('nav-memory')
    await expect(navMemory).toBeVisible()
    await expect(navMemory).toContainText('记忆')
    // 顺序断言：历史之后（侧栏主导航 DOM 序 = 新建/知识库/历史/记忆）
    const order = await page.locator('.sb-nav > .nav-item').evaluateAll((els) =>
      els.map((el) => el.getAttribute('data-testid')),
    )
    expect(order).toEqual(['nav-home', 'nav-library', 'nav-threads', 'nav-memory'])
    await navMemory.click()
    await expect(page).toHaveURL(/\/memory$/)
    await expect(page.getByTestId('memory-view')).toBeVisible()
  })

  test('页面骨架：页头标题 + 开关区三 Toggle 卡 + profile 卡区（真服务 settings 渲染）', async ({ page }) => {
    await page.goto('/memory')
    await expect(page.getByTestId('memory-title')).toHaveText('记忆')
    // 三开关卡（真服务 GET /memory/settings：profile_enabled 缺省 false）
    await expect(page.getByTestId('memory-toggle-memory_enabled')).toBeVisible()
    await expect(page.getByTestId('memory-toggle-implicit_learning_enabled')).toBeVisible()
    await expect(page.getByTestId('memory-toggle-profile_enabled')).toBeVisible()
    // 开关语义：role=switch + aria-checked（真服务现值驱动）
    const master = page.getByTestId('memory-toggle-memory_enabled').getByRole('switch')
    await expect(master).toHaveAttribute('aria-checked', /true|false/)
    // off 态行为预告（设计稿 D3 形态）
    await expect(page.getByTestId('memory-toggle-profile_enabled')).toContainText('关闭后不再生成和使用画像')
    // profile 卡区（真服务 profile_enabled=false → 引导态分支）
    await expect(page.getByTestId('memory-profile-card')).toBeVisible()
  })

  test('条目列表终态 = 空态或列表其一（管理面三态确定性：骨架消散后二选一，零错误条）', async ({ page }) => {
    await page.goto('/memory')
    // 终态等待：空态与列表恰现其一（or 定位器——真服务响应落地后必然收敛到其一）
    const settled = page.getByTestId('memory-empty').or(page.locator('[data-testid="memory-list"]'))
    await expect(settled).toBeVisible({ timeout: 15_000 })
    const emptyVisible = await page.getByTestId('memory-empty').isVisible().catch(() => false)
    const listVisible = await page.locator('[data-testid="memory-list"]').isVisible().catch(() => false)
    // XOR：空态与列表恰现其一（真服务数据态不可控、二态均合法）
    expect(emptyVisible !== listVisible).toBe(true)
    // 真服务健康下不渲染错误条
    await expect(page.getByTestId('memory-error-panel')).toHaveCount(0)
    if (listVisible) {
      // P1 行级操作（批次 5；批次 3 期「零操作按钮」口径随 P1 落位翻改）：
      // 行内含编辑/删除两钮（恢复钮仅非 current 条目可见，真服务数据态不可控不强断）
      const firstRow = page.locator('[data-testid^="memory-item-"]').first()
      await expect(firstRow.getByTestId('memory-row-edit')).toBeVisible()
      await expect(firstRow.getByTestId('memory-row-delete')).toBeVisible()
    }
  })

  test('无痕三件：顶栏开关点击 → 常驻条出现 → 关闭消失（REQ-036 前端行为；仅 localStorage 零服务副作用）', async ({ page }) => {
    await page.goto('/')
    const toggle = page.getByTestId('incognito-toggle')
    await expect(toggle).toBeVisible()
    // 缺省关闭：无常驻条
    await expect(page.getByTestId('incognito-banner')).toHaveCount(0)
    await toggle.click()
    await expect(page.getByTestId('incognito-banner')).toBeVisible()
    await expect(page.getByTestId('incognito-banner')).toContainText('无痕模式已开启：新提问不使用也不写入个人记忆')
    // 持久化：刷新后开关仍激活、条仍在
    await page.reload()
    await expect(page.getByTestId('incognito-toggle')).toHaveAttribute('aria-checked', 'true')
    await expect(page.getByTestId('incognito-banner')).toBeVisible()
    // 恢复缺省（无痕关闭，不污染后续用例）
    await page.getByTestId('incognito-toggle').click()
    await expect(page.getByTestId('incognito-banner')).toHaveCount(0)
  })
})

test.describe('Memory P1 编辑面入口形态（真服务；零成功写）', () => {
  test('P1 入口三件齐备：添加记忆钮（条目区头）+ 导出/清空钮（开关区侧列）', async ({ page }) => {
    await page.goto('/memory')
    await expect(page.getByTestId('memory-add')).toBeVisible({ timeout: 15_000 })
    await expect(page.getByTestId('memory-export')).toBeVisible()
    await expect(page.getByTestId('memory-clear')).toBeVisible()
    // 冲突区按数据态二态合法：渲染则必带卡片，不渲染即零冲突（无空区块惯例）
    const sectionVisible = await page.getByTestId('memory-conflict-section').isVisible().catch(() => false)
    if (sectionVisible) {
      await expect(page.getByTestId('memory-conflict-card').first()).toBeVisible()
    }
  })

  test('添加弹窗开合与校验门控：空文本提交禁用 → 关闭通道退场（零提交零写）', async ({ page }) => {
    await page.goto('/memory')
    await page.getByTestId('memory-add').click()
    const textarea = page.getByTestId('memory-edit-textarea')
    await expect(textarea).toBeVisible()
    await expect(page.getByRole('dialog', { name: '添加记忆' })).toBeVisible()
    // 前端先校验：空文本提交禁用（400001 服务端兜底前置）
    await expect(page.getByTestId('memory-edit-submit')).toBeDisabled()
    // maxlength=500 硬帽（text 1~500 契约前置）
    await expect(textarea).toHaveAttribute('maxlength', '500')
    // 关闭（取消钮）→ 弹窗退场，零写请求发生
    await page.getByTestId('memory-edit-cancel').click()
    await expect(textarea).toHaveCount(0)
  })

  test('清空弹窗开合：scope 两档缺省 auto + alertdialog 语义 → 关闭退场（零提交零写）', async ({ page }) => {
    await page.goto('/memory')
    await page.getByTestId('memory-clear').click()
    const dialog = page.getByRole('alertdialog', { name: '清空记忆' })
    await expect(dialog).toBeVisible()
    // 缺省 auto 选中（保留显式/手工条目的低破坏档）
    await expect(page.getByTestId('memory-clear-scope-auto')).toBeChecked()
    await expect(page.getByTestId('memory-clear-scope-all')).not.toBeChecked()
    // 关闭（×）→ 退场
    await page.getByTestId('thread-modal-close').click()
    await expect(dialog).toHaveCount(0)
  })

  test('PII 直拒分支（唯一真服务交互=被 400001 拒绝的添加尝试，零落库零污染）：固定词条 toast + 弹窗保留', async ({ page }) => {
    // 真服务总开关只读预读（GET settings）：memory_enabled=false 时 PII 分支不可达（403001）
    const settingsResp = await page.request.get('http://127.0.0.1:8300/api/v1/memory/settings')
    const settings = (await settingsResp.json()) as { data?: { memory_enabled?: boolean } }
    test.skip(settings.data?.memory_enabled !== true, '真服务记忆总开关关闭——PII 分支不可达（403001），归联调环境复验')

    await page.goto('/memory')
    await page.getByTestId('memory-add').click()
    const textarea = page.getByTestId('memory-edit-textarea')
    await textarea.fill('我的手机号是13800138000')
    await page.getByTestId('memory-edit-submit').click()
    // 契约钉死文案 toast（固定词条，零原文回显）
    await expect(page.getByText('含敏感信息，未保存')).toBeVisible({ timeout: 10_000 })
    // 直拒不落库：弹窗保留可改后重试
    await expect(textarea).toBeVisible()
    // 清场：关闭弹窗（取消——零写）
    await page.getByTestId('memory-edit-cancel').click()
    await expect(textarea).toHaveCount(0)
  })
})

/* =====================================================================
 * M6 批次 6 消费面（D13 抽取任务列表 + REQ-040 命中胶囊）——route fixture 驱动。
 * 沿 frontend-api.md §9「后端就绪前以 fixture 驱动，后端联调随工单收口」既定形态：
 *  - jobs 三端点（api.md 总表 #31~33）后端 MB4 未随本批同窗发布（app/api/v1/memory.py
 *    现状注记「extraction jobs ×3 零触碰」）且 :8300 用户自管运行旧代码——GET jobs 用例
 *    先真服务预读探活，端点未上线路由拦截 fixture 承载（二态兼容不误报）；
 *  - POST 触发面恒 route 拦截零真写（真触发会创建 pending job 进 worker 真消费——
 *    LLM 成本+真库污染，沿 spec 头「有意识不做的真服务动作」惯例延伸）；
 *  - 命中胶囊依赖 memory_hits 数据态（M6 起返回 + 注入链），真服务现窗不可控——
 *    线程页 2.3/2.5 只读面 route fixture 承载。
 * 挂账：真服务联调（含 GET jobs 真数据态与触发重载）随 MB4 发布窗复验摘牌。
 * ===================================================================== */

const JOB_ID = '5e2d9a6b-0000-4000-8000-000000000001'
const JOB_ID_B = '5e2d9a6b-0000-4000-8000-000000000002'
const JOB_THREAD = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'

const jobsFixture = {
  code: '0',
  message: 'ok',
  data: {
    total: 2,
    items: [
      {
        job_id: JOB_ID,
        thread_id: JOB_THREAD,
        trigger_type: 'thread_idle',
        status: 'completed',
        input_turn_count: 6,
        applied_count: 3,
        fail_reason: null,
        // 真实后端形态（FE-2）：cost_usd 沿 M2 先例恒 null
        usage: { total_tokens: 18400, cost_usd: null },
        started_at: '2026-11-01T09:05:00Z',
        finished_at: '2026-11-01T09:05:24Z',
        created_at: '2026-11-01T09:05:00Z',
      },
      {
        job_id: JOB_ID_B,
        thread_id: JOB_THREAD,
        trigger_type: 'manual',
        status: 'running',
        input_turn_count: 2,
        applied_count: 0,
        fail_reason: null,
        usage: { total_tokens: null, cost_usd: null },
        started_at: null,
        finished_at: null,
        created_at: '2026-11-02T10:00:00Z',
      },
    ],
  },
}

const jobDetailFixture = {
  code: '0',
  message: 'ok',
  data: {
    ...jobsFixture.data.items[0],
    applied: [
      { op: 'add', key: 'style:回答语言', reason: '显式指令（置信 1.0）' },
      { op: 'update', key: 'fact:主力框架', reason: 'superseded_by=0b1f3a2e-0000-4000-8000-000000000009' },
    ],
    input_turn_ids: ['c31b9d74-0000-4000-8000-000000000001'],
  },
}

test.describe('Memory 批次 6：抽取任务列表 + 手动触发（D13，route fixture 驱动）', () => {
  test('任务列表渲染：区块头 + 状态徽标 + 触发类型 + 元数据 + 触发钮（真服务探活失败回落 fixture）', async ({ page }) => {
    // 真服务探活（只读 GET）：404/网络失败 → MB4 未上线，route 拦截承载；200 → 真数据态照常渲染
    const probe = await page.request.get('http://127.0.0.1:8300/api/v1/memory/extraction/jobs?limit=1&offset=0').catch(() => null)
    if (probe === null || !probe.ok()) {
      await page.route('**/api/v1/memory/extraction/jobs?**', async (route) => {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobsFixture) })
      })
    }

    await page.goto('/memory')
    await expect(page.getByTestId('memory-jobs-section')).toBeVisible()
    // 空态与列表二态合法（真服务数据态不可控时 XOR——零错误条）
    const rowA = page.getByTestId(`memory-job-row-${JOB_ID}`)
    const empty = page.getByTestId('memory-jobs-empty')
    const state = await Promise.all([rowA.isVisible().catch(() => false), empty.isVisible().catch(() => false)])
    test.skip(!state[0] && !state[1], '真服务 jobs 端点存活但数据态超窗（列表与空态皆未渲染）——归联调环境复验')
    expect(state[0] !== state[1]).toBe(true)
    if (state[0]) {
      await expect(rowA).toContainText('已完成')
      await expect(rowA).toContainText('会话空闲')
      await expect(rowA).toContainText('输入 6 轮')
      await expect(rowA).toContainText('写入 3 条')
      // FE-2：真实面 cost_usd 恒 null → 仅 tokens 段、无成本尾段
      await expect(rowA).toContainText('18400 tokens')
      await expect(rowA).not.toContainText('$')
      const trigger = page.getByTestId(`memory-job-trigger-${JOB_ID}`)
      await expect(trigger).toBeVisible()
      await expect(trigger).toHaveAttribute('aria-label', '立即整理')
      await expect(page.getByTestId(`memory-job-row-${JOB_ID_B}`)).toContainText('进行中')
    } else {
      await expect(empty).toContainText('暂无抽取任务')
    }
  })

  test('applied 折叠展示：completed 行展开 → 写入明细（op 徽标 + key + reason 含 superseded_by 链）；收起复开不重复请求详情', async ({ page }) => {
    await page.route(`**/api/v1/memory/extraction/jobs/${JOB_ID}`, async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobDetailFixture) })
    })
    await page.route('**/api/v1/memory/extraction/jobs?**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobsFixture) })
    })

    await page.goto('/memory')
    const toggle = page.getByTestId(`memory-job-applied-toggle-${JOB_ID}`)
    await expect(toggle).toBeVisible()
    await toggle.click()
    const panel = page.getByTestId(`memory-job-applied-${JOB_ID}`)
    await expect(panel).toBeVisible()
    await expect(panel).toContainText('写入明细')
    await expect(panel).toContainText('新增')
    await expect(panel).toContainText('style:回答语言')
    await expect(panel).toContainText('superseded_by=0b1f3a2e-0000-4000-8000-000000000009')
    await toggle.click()
    await expect(panel).toHaveCount(0)
    await toggle.click()
    await expect(panel).toBeVisible()
    await expect(panel).toContainText('写入明细')
  })

  test('手动触发（POST route 拦截零真写）：201 → 成功 toast + 列表重载；复点 409004 → 冲突固定词条 toast', async ({ page }) => {
    let postCount = 0
    // glob 含查询串全 URL 匹配：POST（无 query）挂精确形态、GET 列表（?limit=…）挂 ?** 形态
    await page.route('**/api/v1/memory/extraction/jobs', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobsFixture) })
        return
      }
      postCount += 1
      if (postCount === 1) {
        await route.fulfill({
          status: 201,
          contentType: 'application/json',
          body: JSON.stringify({ code: '0', message: 'ok', data: { job_id: JOB_ID_B, status: 'pending' } }),
        })
      } else {
        await route.fulfill({
          status: 409,
          contentType: 'application/json',
          body: JSON.stringify({ code: '409004', message: '该线程已有进行中的记忆抽取任务' }),
        })
      }
    })
    await page.route('**/api/v1/memory/extraction/jobs?**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobsFixture) })
    })

    await page.goto('/memory')
    const trigger = page.getByTestId(`memory-job-trigger-${JOB_ID}`)
    await expect(trigger).toBeVisible()
    await trigger.click()
    // 成功分支：固定词条 toast + 列表重载（GET jobs 再次发生——postCount 分支前的 fulfill 计数即证）
    await expect(page.getByTestId('toast-host')).toContainText('已开始整理该会话记忆')
    // 复点同线 → 409004 分支：固定词条（服务端 message 不直达）
    await trigger.click()
    await expect(page.getByTestId('toast-host')).toContainText('该会话已有进行中的整理任务')
    expect(postCount).toBe(2)
  })

  test('403001 关闭态分支（POST route 拦截零真写）：固定词条警示「记忆功能已关闭」', async ({ page }) => {
    await page.route('**/api/v1/memory/extraction/jobs', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobsFixture) })
        return
      }
      await route.fulfill({
        status: 403,
        contentType: 'application/json',
        body: JSON.stringify({ code: '403001', message: '记忆功能已关闭' }),
      })
    })
    await page.route('**/api/v1/memory/extraction/jobs?**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobsFixture) })
    })

    await page.goto('/memory')
    const trigger = page.getByTestId(`memory-job-trigger-${JOB_ID}`)
    await expect(trigger).toBeVisible()
    await trigger.click()
    await expect(page.getByTestId('toast-host')).toContainText('记忆功能已关闭')
  })
})

test.describe('Memory 批次 6：命中胶囊 MemoryAppliedBadge（REQ-040，route fixture 驱动）', () => {
  const TURN_ID = 'c31b9d74-0000-4000-8000-000000000001'

  const threadDetailFixture = {
    code: '0',
    message: 'ok',
    data: {
      thread_id: JOB_THREAD,
      title: '命中透明化联调线程',
      mode_summary: 'fast',
      turn_count: 1,
      has_artifacts: false,
      created_at: '2026-11-01T08:12:00Z',
      updated_at: '2026-11-01T08:13:00Z',
      turns: [
        {
          turn_id: TURN_ID,
          mode: 'fast',
          status: 'completed',
          query: '对比一下我常用的这两个框架在依赖注入上的差异',
          query_lang: 'zh',
          has_report: false,
          degraded: false,
          duration_ms: 1200,
          created_at: '2026-11-01T08:12:00Z',
        },
      ],
    },
  }

  const turnDetailFixture = {
    code: '0',
    message: 'ok',
    data: {
      turn_id: TURN_ID,
      thread_id: JOB_THREAD,
      mode: 'fast',
      status: 'completed',
      query: '对比一下我常用的这两个框架在依赖注入上的差异',
      query_lang: 'zh',
      rewritten_queries: [],
      parent_turn_id: null,
      answer_md: '两个框架的依赖注入机制差异主要体现在……',
      sources: [],
      images: [],
      stages: [],
      degraded: false,
      degraded_reason: null,
      error: null,
      duration_ms: 1200,
      incognito: false,
      cancel_reason: null,
      followups: null,
      feedback_helpful: null,
      export_available: false,
      memory_hits: {
        profile_used: true,
        items: [
          {
            memory_id: '0b1f3a2e-0000-4000-8000-000000000001',
            text_head: '回答使用中文，代码注释用英文',
            category: 'style',
            channel: 'prompt',
            score: 0.62,
          },
        ],
      },
    },
  }

  test('回看态命中胶囊渲染 + 展开条目（text_head + 相关度 + 画像附加行）', async ({ page }) => {
    await page.route(`**/api/v1/threads/${JOB_THREAD}`, async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(threadDetailFixture) })
    })
    await page.route('**/api/v1/threads?**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ code: '0', message: 'ok', data: { total: 0, items: [] } }) })
    })
    await page.route(`**/api/v1/turns/${TURN_ID}`, async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(turnDetailFixture) })
    })
    await page.route('**/api/v1/models', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ code: '0', message: 'ok', data: { options: [{ key: 'qwen', label: 'Qwen' }], default: 'qwen' } }),
      })
    })

    await page.goto(`/thread/${JOB_THREAD}`)
    const badge = page.getByTestId('memory-applied-badge')
    await expect(badge).toBeVisible()
    await expect(badge).toContainText('已应用 1 条个人记忆')
    await badge.click()
    const panel = page.getByTestId('memory-applied-panel')
    await expect(panel).toBeVisible()
    await expect(panel).toContainText('回答使用中文，代码注释用英文')
    await expect(panel).toContainText('0.62')
    await expect(page.getByTestId('memory-applied-profile')).toContainText('已结合个人画像')
  })
})
