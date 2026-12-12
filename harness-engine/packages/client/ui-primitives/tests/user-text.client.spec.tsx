// @vitest-environment jsdom
/**
 * Inline projection of sent user text: decoration never breaks a single-line
 * message (bubble regression), and wire session forms fold to their label
 * (queue-row readability).
 */
import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { projectUserText } from '../src/user-text.tsx'

const project = (text: string, labels: readonly string[] = []) =>
  render(<div data-host>{projectUserText(text, labels)}</div>).container.querySelector('[data-host]')!

describe('projectUserText', () => {
  it('keeps a decorated single-line message on one line: every part is inline', () => {
    const host = project('Again and again /dsh-acp-test @Several command tests performed', ['Several command tests performed'])
    expect(host.querySelectorAll('div').length).toBe(0)
    expect(host.textContent).toBe('Again and again /dsh-acp-test Several command tests performed')
    const chips = host.querySelectorAll('[data-ref-chip]')
    expect([...chips].map(c => c.getAttribute('data-ref-chip'))).toEqual(['skill', 'session'])
    // The whitespace between tokens survives as its own inline run.
    const runs = [...host.querySelectorAll('span')].filter(s => !s.hasAttribute('data-ref-chip') && s.closest('[data-ref-chip]') === null)
    expect(runs.map(r => r.textContent)).toEqual(['Again and again ', ' '])
  })

  it('folds the wire session form to its label with the session glyph', () => {
    const host = project('Look at that @[View and analyse pictures](dsh-session:InNlc3Npb24tNDM0) Conclusions')
    const chip = host.querySelector('[data-ref-chip="session"]')!
    expect(chip.textContent).toBe('View and analyse pictures')
    expect(chip.getAttribute('title')).toBe('@[View and analyse pictures](dsh-session:InNlc3Npb24tNDM0)')
    expect(chip.querySelector('svg')).not.toBeNull()
    expect(host.textContent).toBe('Look at that View and analyse pictures Conclusions')
  })

  it('prefers the wire fold over the bare-token scan on the same range', () => {
    const host = project('@[a](dsh-session:x)', [])
    expect(host.querySelectorAll('[data-ref-chip]').length).toBe(1)
    expect(host.querySelector('[data-ref-chip="session"]')!.textContent).toBe('a')
  })

  it('decorates recall-associated labels, files, folders, and quoted paths', () => {
    const host = project('@Session I Say it @src/deep/file.txt and @dir/ and @"a b.md"', ['Session I'])
    const kinds = [...host.querySelectorAll('[data-ref-chip]')].map(c =>
      [c.getAttribute('data-ref-chip'), c.textContent])
    expect(kinds).toEqual([
      ['session', 'Session I'],
      ['file', 'file.txt'],
      ['folder', 'dir'],
      ['file', 'a b.md'],
    ])
  })

  it('repeated recall labels decorate every occurrence once', () => {
    const host = project('@Look again Previously @Look again', ['Look again', 'Look again'])
    expect(host.querySelectorAll('[data-ref-chip="session"]').length).toBe(2)
  })

  it('strips trailing punctuation and skips degenerate tokens', () => {
    const host = project('Use it /plan. Try it @.')
    const chips = [...host.querySelectorAll('[data-ref-chip]')]
    expect(chips.map(c => c.textContent)).toEqual(['/plan'])
    expect(host.textContent).toBe('Use it /plan. Try it @.')
  })

  it('prefers the longer recall label when one nests inside another', () => {
    const host = project('@Session I End', ['Sessions', 'Session I'])
    const chips = [...host.querySelectorAll('[data-ref-chip="session"]')]
    expect(chips.map(c => c.textContent)).toEqual(['Session I'])
    expect(host.textContent).toBe('Session I End')
  })

  it('falls back to the raw quoted label when the path has no basename', () => {
    const host = project('Look @"/" Down there')
    const chip = host.querySelector('[data-ref-chip="file"]')!
    expect(chip.textContent).toBe('"/"')
  })

  it('renders undecorated text as one inline run', () => {
    const host = project('Plain Text, No Reference')
    expect(host.querySelectorAll('div').length).toBe(0)
    expect(host.querySelectorAll('[data-ref-chip]').length).toBe(0)
    expect(host.textContent).toBe('Plain Text, No Reference')
  })
})

it('projects long punctuation tokens and unterminated wire prefixes without backtracking', () => {
  const punctuation = '!'.repeat(50000) + 'x'
  expect(project('@' + punctuation).textContent).toBe(punctuation)
  expect(project('@['.repeat(50000)).querySelectorAll('[data-ref-chip]').length).toBe(1)
})
