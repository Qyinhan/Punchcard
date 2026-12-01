import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync } from 'node:fs'

const tokens = readFileSync(new URL('../src/styles/tokens.css', import.meta.url), 'utf8')
const readPalette = (selector) => {
  const start = tokens.indexOf(selector + ' {')
  assert.ok(start >= 0)
  return Object.fromEntries(
    [...tokens.slice(start, tokens.indexOf('}', start)).matchAll(/(--c-[\w-]+):\s*(#[\da-f]{6});/gi)]
      .map((match) => [match[1].slice(4), match[2]]),
  )
}

const palettes = [
  ['浅色', readPalette(':root')],
  ['深色', readPalette('html.dark')],
]

const luminance = (hex) => {
  assert.match(hex, /^#[0-9a-f]{6}$/i)
  const components = hex.slice(1).match(/../g).map(c => {
    const value = parseInt(c, 16) / 255
    return value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4
  })
  return components[0] * .2126 + components[1] * .7152 + components[2] * .0722
}
const contrast = (fg, bg) => {
  const a = luminance(fg)
  const b = luminance(bg)
  return (Math.max(a, b) + .05) / (Math.min(a, b) + .05)
}

for (const [theme, palette] of palettes) {
  test(`${theme}主题主要文字、导航、操作和状态标签满足 4.5:1 对比度`, () => {
    const pairs = [
      ...['bg', 'surface', 'surface-2', 'surface-3'].flatMap(bg =>
        ['ink', 'ink-2', 'ink-3'].map(fg => [fg, bg])),
      ['side-ink', 'side'], ['side-ink-2', 'side'], ['side-accent', 'side-active'],
      ...['brand', 'brand-hover', 'brand-active'].map(bg => ['on-brand', bg]),
      ...['ok', 'bad', 'warn', 'info'].map(status => [status, status + '-soft']),
    ]
    for (const [fg, bg] of pairs) {
      const ratio = contrast(palette[fg], palette[bg])
      assert.ok(ratio >= 4.5, `${theme}: ${fg}/${bg} = ${ratio.toFixed(2)}:1`)
    }
  })
}

test('主题首帧与运行时地址栏配色保持一致', () => {
  const entry = readFileSync(new URL('../index.html', import.meta.url), 'utf8')
  const runtime = readFileSync(new URL('../src/composables/useTheme.ts', import.meta.url), 'utf8')
  for (const [, palette] of palettes) {
    assert.ok(entry.includes(palette.bg))
    assert.ok(runtime.includes(palette.bg))
  }
})
