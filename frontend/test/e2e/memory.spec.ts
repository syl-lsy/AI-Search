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
