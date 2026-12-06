/**
 * e2e — Memory 记忆管理页主链路（M5/M6 批次 3；frontend-api.md §1/§5 MemoryView 行 v1.51；
 * 真服务：memory 五端点后端已实装〔apps/search-api/app/api/v1/memory.py〕）。
 * 断言面（工作项 ⑦）：路由可达（侧栏入口 + 直达）/ 开关区三 Toggle 渲染 / 列表或空态。
 * 有意不做的真服务动作：settings PUT 切换（toggle 真库状态会污染用户真实记忆配置——
 * store/组件层已由 unit+component 覆盖；e2e 只断言 UI 形态，零写操作）。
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

  test('条目列表终态 = 空态或只读列表其一（管理面三态确定性：骨架消散后二选一，零错误条）', async ({ page }) => {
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
      // 只读约束（A16 GWT#4）：列表行内零操作按钮
      const rowButtons = await page
        .locator('[data-testid^="memory-item-"]')
        .first()
        .locator('button')
        .count()
        .catch(() => 0)
      expect(rowButtons).toBe(0)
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
