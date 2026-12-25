/**
 * e2e — 轮级「生成文件」区（M7 REQ-077/A63：fast 文件生成轮四态消费面，api.md §7.4 v1.63/v1.64
 * + frontend-api.md §5 GeneratedFileZone 行；设计稿 07-file-gen.html D1~D13）。
 * 断结构不断文案（全部走 data-testid）。
 *
 * ★ 执行编排（单元④-⑥ 编写批——执行留批次 5）：dev 服务与沙箱环境归用户管理，本批不自行
 *   拉起（plan 批次 5「全量门禁+真机活体验收」归口）；本 spec 随 `make test-e2e` 在批次 5
 *   真跑。真跑前置 = Nacos 灰度翻键（file_gen.fast_enabled=true，OQ-66 G3 缺省关=现状逐字节
 *   ——门未开时本套件整组环境性软跳过，非失败）。
 *
 * 用例编排（serial 形态沿 artifact-panel.spec.ts / deep-artifacts.spec.ts——单烧轮纪律：
 *   ① 烧一次 fast 文件生成轮，②③④ 复用 ① 产出线程零重复烧轮）：
 *   ① 正向主链路：首页发起文件生成轮（明确交付意图题面）→ 终态收敛 → 生成文件区渲染
 *      （fgen-zone + 单文件卡 fgen-card + 类型徽标 XLSX）→ §5.3 下载（整卡点击 →
 *      page.waitForEvent('download')，服务端 FileResponse filename 驱动）。
 *      门前置形态分派：fgen-zone 缺席 = 灰度门未开/shadow 态（零 stage(file_gen) 帧）——
 *      整组环境性软跳过（artifact-panel.spec.ts:80-84 软跳过范式）。
 *   ② 失败态：真轮失败需沙箱故障注入（服务端不可控通道）——若本轮恰为失败态（fgen-fail
 *      在场）则断言失败形态（role=status + 原因行 + 安抚行 + 零按钮：无下载无重试 A63⑤）；
 *      否则软跳过（形态已由组件层 generated-file-zone.test.ts 四态用例锁死）。
 *   ③ 互斥：文件轮零 followup-chips（REQ-076/A62④ 双面同时成立——服务端不发 + 前端
 *      !fileGenActive 双保险）+ 生成文件区在场。
 *   ④ reload 回看恢复：reload → 2.5 对账（api.md §2.5 v1.63 artifacts 自 turn_events 重建）
 *      → 生成文件区与单文件卡仍在（§5.2/2.5 重取通道——reconcile 双源，stores/turn.ts M7）。
 */
import { expect, test, type Page } from '@playwright/test'

test.describe.configure({ mode: 'serial' })

/** serial 共享态：① 产出的线程 URL（②③④ 复用同一文件生成轮；前置失败时空串触发 skip） */
let threadUrl = ''

/**
 * 文件生成轮题面（明确交付意图——REQ-076 意图判定面；收敛型单面中文题沿批次 6 先例口径。
 * 批次 5 真跑若 intent 判定未命中，按 REQ-076 对照集调题面后重烧——题面措辞非契约面）
 */
const FILEGEN_QUESTION = '把黑胶唱片和 CD 的音质差异整理成一份 Excel 对比表交给我'

/** 终态状态行正则（completed=已完成 / degraded=研究未完成——i18n zh 双形态均命中） */
const TERMINAL_STATUS = /已完成|研究未完成/

/** ① 通用段：首页发起文件生成轮并跳线程页（沿 artifact-panel.spec.ts ask 形态） */
async function askFileGenFromHome(page: Page): Promise<void> {
  await page.goto('/')
  await page.locator('[data-testid="home-search-card"] textarea').fill(FILEGEN_QUESTION)
  await page.locator('[data-testid="home-search-card"] [data-testid="submit-btn"]').click()
  await page.waitForURL(/\/thread\//, { timeout: 15_000 })
}

test.describe('轮级生成文件区（真服务，serial 单烧轮）', () => {
  test('① fast 正向主链路：终态后生成文件区渲染 + 单文件卡 + §5.3 整卡点击下载', async ({ page }) => {
    // fast 轮 + 沙箱文件生成段（file_gen 节点追加包络），单用例放宽（fast P50 + 沙箱首拉余量）
    test.setTimeout(300_000)
    await askFileGenFromHome(page)
    threadUrl = page.url()

    // 终态收敛（answer.spec.ts 先例：状态行 completed/degraded 任一形态即收敛——正向断言在终态后压）
    await expect(page.getByTestId('turn-status').first()).toContainText(TERMINAL_STATUS, {
      timeout: 240_000,
    })

    // 门前置形态分派（artifact-panel.spec.ts:80-84 软跳过范式）：灰度门未开（OQ-66 G3 缺省关）
    // 或 shadow 态（intent 留痕但零 stage(file_gen) 帧）→ fgen-zone 整页零出现 = 环境性整组跳过
    const zoneCount = await page.getByTestId('fgen-zone').count()
    if (zoneCount === 0) {
      test.skip(
        true,
        '文件生成区未出现（环境性）：file_gen 灰度门未开（fast_enabled 缺省关，OQ-66 G3）或本轮 shadow 态——批次 5 真跑前置 = Nacos 翻键',
      )
    }
    const zone = page.getByTestId('fgen-zone')
    await expect(zone).toBeVisible()

    // 单文件卡（D4 整卡=单一交互目标 button 语义）+ 专属文字徽标（D3 XLSX）+ 文件名可读
    const card = page.getByTestId('fgen-card')
    await expect(card).toBeVisible()
    await expect(card).toHaveAttribute('aria-label', /.+/) // a11y（D10：完整文件名·类型·大小）
    await expect(page.getByTestId('fgen-type').first()).toHaveText('XLSX')
    await expect(page.getByTestId('fgen-name').first()).toContainText('.xlsx')

    // §5.3 下载：整卡点击 → 下载事件（服务端 FileResponse + Content-Disposition attachment 驱动，
    // 前端零 blob/createObjectURL；文件名 = 服务端净化身 {内容简述}_{时间戳}.xlsx，OQ-56/D9）
    const downloadPromise = page.waitForEvent('download')
    await card.click()
    const downloaded = await downloadPromise
    expect(downloaded.suggestedFilename()).toMatch(/\.xlsx$/)
  })

  test('② 失败态形态分派：fgen-fail 在场则压失败形态（零按钮无重试）；健康成功轮软跳过', async ({ page }) => {
    test.skip(threadUrl === '', '前置 ① 未产出线程（serial 前置失败整组跳过）')
    await page.goto(threadUrl)
    await expect(page.getByTestId('turn-status').first()).toContainText(TERMINAL_STATUS, {
      timeout: 30_000,
    })

    // 真轮失败需沙箱故障注入（服务端不可控通道）——形态分派：本轮恰失败则压结构面，
    // 否则环境性软跳过（组件层 generated-file-zone.test.ts 已锁死四态形态）
    if ((await page.getByTestId('fgen-fail').count()) === 0) {
      test.skip(true, '本轮文件生成成功（沙箱健康，环境性）：失败态需服务端故障注入通道——形态已由组件层用例锁死')
    }
    const fail = page.getByTestId('fgen-fail')
    await expect(fail).toBeVisible()
    await expect(fail).toHaveAttribute('role', 'status') // 终态告知非紧急 alert（D10）
    await expect(page.getByTestId('fgen-fail-title')).toContainText('文件生成失败')
    await expect(page.getByTestId('fgen-fail-desc')).toContainText('正文不受影响')
    // 无下载钮、无重试钮（A63⑤——一期重试=重问）
    expect(await page.getByTestId('fgen-card').count()).toBe(0)
    expect(await page.getByTestId('fgen-row').count()).toBe(0)
    expect(await fail.locator('button').count()).toBe(0)
  })

  test('③ 互斥：文件轮零 followup-chips（REQ-076/A62④——服务端不发 + !fileGenActive 双保险同面成立）', async ({ page }) => {
    test.skip(threadUrl === '', '前置 ① 未产出线程（serial 前置失败整组跳过）')
    await page.goto(threadUrl)
    await expect(page.getByTestId('turn-status').first()).toContainText(TERMINAL_STATUS, {
      timeout: 30_000,
    })
    // 文件轮（区在场——门未开环境由 ① 整组跳过兜底）终态后追问区零渲染
    await expect(page.getByTestId('fgen-zone').first()).toBeVisible()
    await expect(page.getByTestId('followup-chips')).toHaveCount(0)
  })

  test('④ reload 回看恢复：2.5 对账 artifacts 重建 → 生成文件区与单文件卡仍在（§5.2/2.5 重取通道）', async ({ page }) => {
    test.skip(threadUrl === '', '前置 ① 未产出线程（serial 前置失败整组跳过）')
    await page.goto(threadUrl)
    await expect(page.getByTestId('turn-status').first()).toContainText(TERMINAL_STATUS, {
      timeout: 30_000,
    })
    // 回看态重建（reconcile 读 2.5 artifacts/stages[]——stores/turn.ts M7 双源；失败回看分派：
    // fgen-fail 形态为合法回看终态，正向断言仅在成功卡在场时压）
    await page.reload()
    // 数据加载窗口：reload 后 2.3→§5.2→reconcile 异步链才渲染区（时序竞态防护——
    // 区先落地（成功/失败形态共用容器），再派发卡/失败态）
    await expect(page.getByTestId('fgen-zone').first()).toBeVisible({ timeout: 20_000 })
    const card = page.getByTestId('fgen-card')
    if ((await card.count()) === 0) {
      const fail = page.getByTestId('fgen-fail')
      await expect(fail).toBeVisible()
      test.skip(true, '回看态为失败形态（环境性分派——正向回看由成功轮覆盖，失败形态结构面已由 ②/组件层承载）')
    }
    await expect(page.getByTestId('fgen-zone').first()).toBeVisible()
    await expect(card.first()).toBeVisible()
    await expect(page.getByTestId('fgen-name').first()).toContainText('.xlsx')
  })
})
