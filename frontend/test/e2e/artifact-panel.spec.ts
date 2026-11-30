/**
 * e2e — 产物面板面（REQ-024/A11：线程级沙箱产物列表与下载，api.md §5.2/§5.3 消费面）。
 * 断结构不断文案（全部走 data-testid）。
 *
 * 用例编排（serial 形态沿 deep-artifacts.spec.ts——deep 正向单烧轮纪律）：
 *   ① fast 负向（真服务可判）：纯 fast 线程终态后零产物区块（A11 第二条 GWT——2.3
 *      has_artifacts=false 门控，artifact-panel testid 整页零出现、无「产物 0」占位）。
 *   ② deep 正向（★2026-11-29 处置批【19】摘牌转活）：后端段 3 已实装
 *      GET /api/v1/threads/{thread_id}/artifacts（活体 curl 200 {"code":"0","data":{total,items}}
 *      形态与 api.md §5.2 冻结 schema 一致；历史线程产物零供给——active+archived 各 50 条
 *      total 全 0 实测，故产物由本用例自建：deep 轮终态 → 「导出报告」（POST §2.8 → artifact
 *      行落库，REQ-024「产物包含…导出报告（REQ-016，同一目录视图）」）→ reload → 2.3
 *      has_artifacts=true → syncThread 门控拉取 → 断言面板在场 + 行三件（文件名/大小/时间）
 *      + 类型徽标 + §5.3 下载锚点线形（download_path 原样）+ 锚点点击下载事件。
 *      空正文 degraded 形态分派沿 deep-artifacts.spec.ts ④ 口径（answer_md 空 → 导出入口
 *      不渲染 → 无产物行，面板缺席为正确行为——环境性软跳过）。store 静默降级路径保留为
 *      防御面（后端 404001 归属校验语义仍在），处置批【19】受理不删。
 */
import { expect, test, type Page } from '@playwright/test'

test.describe.configure({ mode: 'serial' })

/** 收敛型单面中文事实题（fast 负向题面——纯 fast 线程无产物；避开多面压力熔断） */
const FAST_QUESTION = '黑胶唱片和 CD 的音质有什么区别？'

/** deep 轮题面（收敛型单面中文事实题，deep-artifacts.spec.ts 同款口径） */
const DEEP_QUESTION = 'Rust 的所有权机制是什么？'

/** 终态状态行正则（completed=已完成 / degraded=研究未完成——i18n zh 双形态均命中） */
const TERMINAL_STATUS = /已完成|研究未完成/

/** §5.3 下载锚点线形（isArtifactDownloadPath 同款——DOWNLOAD_PATH_PATTERN 家族） */
const DOWNLOAD_HREF_PATTERN = /^\/api\/v1\/threads\/[0-9a-f-]{36}\/artifacts\/[0-9a-f-]{36}\/download$/

/** ① 通用段：首页发起 deep 轮并跳线程页（沿 deep-artifacts.spec.ts askDeepFromHome 形态） */
async function askDeepFromHome(page: Page): Promise<void> {
  await page.goto('/')
  await page.locator('[data-testid="home-search-card"] textarea').fill(DEEP_QUESTION)
  await page.getByTestId('mode-deep').click()
  await page.locator('[data-testid="home-search-card"] [data-testid="submit-btn"]').click()
  await page.waitForURL(/\/thread\//, { timeout: 15_000 })
}

test.describe('产物面板（真服务）', () => {
  test('fast 负向：纯 fast 线程终态后零产物区块（A11 第二条 GWT——has_artifacts=false 门控）', async ({ page }) => {
    await page.goto('/')
    await page.locator('[data-testid="home-search-card"] textarea').fill(FAST_QUESTION)
    await page.locator('[data-testid="home-search-card"] [data-testid="submit-btn"]').click()
    await page.waitForURL(/\/thread\//, { timeout: 15_000 })

    // 终态收敛（answer.spec.ts 先例：答案区或降级横幅任一出现即终态收敛形态分派——
    // 负向断言在终态后压，避免流式中途误判）
    await expect
      .poll(
        async () =>
          (await page.locator('[data-testid="turn-answer"]').count()) > 0 ||
          (await page.getByTestId('degraded-banner').count()) > 0,
        { timeout: 90_000, intervals: [2_000] },
      )
      .toBe(true)

    // 纯 fast 线程零产物区块（非空壳门控：整页零 artifact-panel、零占位）
    expect(await page.getByTestId('artifact-panel').count()).toBe(0)
  })

  test('deep 正向：导出报告产物 → 面板在场 + 行三件 + §5.3 下载锚点线形（api.md §5.2/§5.3 消费面）', async ({ page }) => {
    // deep 轮总时长不可控（deepagents 子代理并行研究 + writer 120s 包络），单用例放宽到 10min
    test.setTimeout(600_000)
    await askDeepFromHome(page)

    // 终态收敛（A2：completed / degraded 兜底收束同为合法终态——形态分派沿 main-flow 先例）
    await expect(page.getByTestId('turn-status').first()).toContainText(TERMINAL_STATUS, {
      timeout: 480_000,
    })

    // 空正文 degraded 形态分派（deep-artifacts.spec.ts ④ 同款）：answer_md 空 → AnswerActions
    // 整行不渲染 + export_available=false（§2.5 判据）→ 无法导出报告 → 无产物行——面板缺席为
    // 正确行为，环境性软跳过（正向由非空答案轮覆盖）
    if ((await page.getByTestId('answer-actions').count()) === 0) {
      await expect(page.getByTestId('degraded-banner').first()).toBeVisible()
      await expect(page.getByTestId('act-export-report')).toHaveCount(0)
      test.skip(true, 'deep 轮为空正文 degraded 终态（环境性）：answer_md 空 → 导出入口不渲染 → 无产物行（面板缺席为正确行为）')
    }
    await expect(page.getByTestId('answer-actions').first()).toBeVisible({ timeout: 15_000 })

    // 自建产物：更多菜单「导出报告」（门控 = mode=deep ∧ exportAvailable，§2.5 判据对账回写）
    // → POST §2.8 → artifact 行落库 + download_path 锚点跳转下载（deep-artifacts ④ 同链路）
    await page.getByTestId('act-more').first().click()
    const exportReport = page.getByTestId('act-export-report')
    await expect(exportReport).toBeVisible({ timeout: 15_000 })
    const exportDownload = page.waitForEvent('download')
    await exportReport.click()
    const exported = await exportDownload
    // 文件名形态 = report_{YYYYMMDD_HHmm}.md（api.md §2.8 filename 契约，分钟精度）
    expect(exported.suggestedFilename()).toMatch(/^report_\d{8}_\d{4}\.md$/)

    // reload → 2.3 has_artifacts=true → syncThread 门控拉取 §5.2 → 面板在场（默认收起、非空壳）
    await page.reload()
    const panel = page.getByTestId('artifact-panel')
    await expect(panel).toBeVisible({ timeout: 15_000 })
    const toggle = page.getByTestId('artifact-panel-toggle')
    await expect(toggle).toContainText('产物')

    // 展开产物列表（A11 第一条 GWT「展开产物列表」）→ 行三件 + 类型徽标
    await toggle.click()
    const rows = page.getByTestId('artifact-row')
    await expect(rows.first()).toBeVisible()
    // 文件名（导出报告行形态）+ 大小（人类可读）+ 生成时间（本地时区 YYYY-MM-DD HH:mm）
    await expect(rows.first()).toContainText(/report_\d{8}_\d{4}\.md/)
    await expect(rows.first().getByTestId('artifact-size')).toContainText(/[\d.]+ (B|KB|MB|GB|TB)$/)
    await expect(rows.first().getByTestId('artifact-time')).toHaveText(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/)
    // 类型徽标（report=报告）
    await expect(rows.first().getByTestId('artifact-type')).toHaveText('报告')

    // §5.3 下载锚点线形（download_path 原样——零改写零拼接）
    const href = await rows.first().getByTestId('artifact-download').getAttribute('href')
    expect(href).toMatch(DOWNLOAD_HREF_PATTERN)

    // 锚点点击 = §5.3 原样请求（服务端 FileResponse/302 驱动下载，前端不经 blob）
    const panelDownload = page.waitForEvent('download')
    await rows.first().getByTestId('artifact-download').click()
    expect((await panelDownload).suggestedFilename()).toMatch(/^report_\d{8}_\d{4}\.md$/)
  })
})
