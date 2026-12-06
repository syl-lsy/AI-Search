/**
 * test/component/incognito.test.ts — 无痕三件组件层（frontend-api.md §5 v1.3 行；
 * REQ-036 明确提示面；设计稿 07-memory ⑦/状态板 C-2 照稿形态）。
 * IncognitoToggle（顶栏，prefsStore 挂直连，role=switch + 激活高亮）/ IncognitoBanner
 * （全站常驻条，契约钉文案）/ IncognitoTurnBanner（轮次级，turn.incognito 双源投影）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import IncognitoToggle from '@/components/common/IncognitoToggle.vue'
import IncognitoBanner from '@/components/common/IncognitoBanner.vue'
import IncognitoTurnBanner from '@/components/answer/IncognitoTurnBanner.vue'
import { i18n } from '@/i18n'
import { usePrefsStore } from '@/stores/prefs'

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('IncognitoToggle（顶栏开关，REQ-036 入口侧载体）', () => {
  function mountToggle(): VueWrapper {
    return mount(IncognitoToggle, { global: { plugins: [i18n] } })
  }

  it('缺省关闭：role=switch aria-checked=false，无激活高亮类', () => {
    const w = mountToggle()
    const sw = w.find('[data-testid="incognito-toggle"]')
    expect(sw.exists()).toBe(true)
    expect(sw.attributes('role')).toBe('switch')
    expect(sw.attributes('aria-checked')).toBe('false')
    expect(sw.classes()).not.toContain('on')
    w.unmount()
  })

  it('点击翻转：prefs.incognito 双向 + localStorage `ai-search.incognito` 持久化（对下一轮生效语义的状态侧）', async () => {
    const w = mountToggle()
    await w.find('[data-testid="incognito-toggle"]').trigger('click')
    const prefs = usePrefsStore()
    expect(prefs.incognito).toBe(true)
    expect(localStorage.getItem('ai-search.incognito')).toBe('true')
    expect(w.find('[data-testid="incognito-toggle"]').attributes('aria-checked')).toBe('true')
    expect(w.find('[data-testid="incognito-toggle"]').classes()).toContain('on')

    await w.find('[data-testid="incognito-toggle"]').trigger('click')
    expect(prefs.incognito).toBe(false)
    expect(localStorage.getItem('ai-search.incognito')).toBe('false')
    w.unmount()
  })

  it('可访问名称 = incognito.toggle 词条（无痕模式）', () => {
    const w = mountToggle()
    expect(w.find('[data-testid="incognito-toggle"]').attributes('aria-label')).toBe('无痕模式')
    w.unmount()
  })
})

describe('IncognitoBanner（全站常驻条，契约钉文案）', () => {
  function mountBanner(): VueWrapper {
    return mount(IncognitoBanner, { global: { plugins: [i18n] } })
  }

  it('incognito=false：不渲染（无常驻条）', () => {
    const w = mountBanner()
    expect(w.find('[data-testid="incognito-banner"]').exists()).toBe(false)
    w.unmount()
  })

  it('incognito=true：role=status 常驻条 + 契约文案「无痕模式已开启：新提问不使用也不写入个人记忆」', async () => {
    const prefs = usePrefsStore()
    prefs.toggleIncognito()
    const w = mountBanner()
    const banner = w.find('[data-testid="incognito-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.attributes('role')).toBe('status')
    expect(banner.text()).toBe('无痕模式已开启：新提问不使用也不写入个人记忆')
    w.unmount()
  })

  it('关闭无痕后条消失（响应式联动）', async () => {
    const prefs = usePrefsStore()
    prefs.toggleIncognito()
    const w = mountBanner()
    expect(w.find('[data-testid="incognito-banner"]').exists()).toBe(true)
    prefs.toggleIncognito()
    await w.vm.$nextTick()
    expect(w.find('[data-testid="incognito-banner"]').exists()).toBe(false)
    w.unmount()
  })
})

describe('IncognitoTurnBanner（轮次级，契约钉文案；回看态同渲染）', () => {
  function mountTurnBanner(incognito: boolean): VueWrapper {
    return mount(IncognitoTurnBanner, {
      props: { incognito },
      global: { plugins: [i18n] },
    })
  }

  it('incognito=false：不渲染（正常轮零提示）', () => {
    const w = mountTurnBanner(false)
    expect(w.find('[data-testid="incognito-turn-banner"]').exists()).toBe(false)
    w.unmount()
  })

  it('incognito=true：role=status「本轮无痕：未使用也未写入个人记忆」', () => {
    const w = mountTurnBanner(true)
    const banner = w.find('[data-testid="incognito-turn-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.attributes('role')).toBe('status')
    expect(banner.text()).toBe('本轮无痕：未使用也未写入个人记忆')
    w.unmount()
  })
})
