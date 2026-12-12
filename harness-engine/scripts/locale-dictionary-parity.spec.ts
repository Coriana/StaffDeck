/** Check shipped English dictionaries, including those declared inline. */
import type { Dirent } from 'node:fs'
import { readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'

const root = fileURLToPath(new URL('..', import.meta.url))

/** Repo-relative path with `/` separators, so messages and suffix tests match on every OS. */
function relative(file: string): string {
  return file.slice(root.length).replaceAll('\\', '/')
}

/** Every `.ts` source file under each workspace package's `src`, excluding declarations. */
function sourceFiles(): string[] {
  const files: string[] = []
  const packagesRoot = resolve(root, 'packages')
  for (const group of directories(packagesRoot)) {
    for (const pkg of directories(resolve(packagesRoot, group))) {
      walk(resolve(packagesRoot, group, pkg, 'src'), files)
    }
  }
  return files.sort()
}

/** Immediate subdirectory names, or none when the path is not a directory. */
function directories(dir: string): string[] {
  return readEntries(dir).filter(entry => entry.isDirectory()).map(entry => entry.name)
}

/**
 * Directory entries, treating only a genuinely absent directory as empty.
 * Any other failure (`EACCES`, I/O) rethrows: silently reading it as "absent"
 * would narrow the sweep and let the gate pass while checking less.
 * @param dir - absolute directory path.
 * @returns entries, or none when the directory does not exist.
 */
function readEntries(dir: string): Dirent[] {
  try {
    return readdirSync(dir, { withFileTypes: true })
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return []
    throw error
  }
}

function walk(dir: string, out: string[]): void {
  for (const entry of readEntries(dir)) {
    const full = resolve(dir, entry.name)
    if (entry.isDirectory()) walk(full, out)
    else if (entry.name.endsWith('.ts') && !entry.name.endsWith('.d.ts')) out.push(full)
  }
}

describe('shipped GUI dictionaries', () => {
  it('defines nonempty English copy and unique keys in every dictionary', () => {
    const errors: string[] = []
    const owners = new Set<string>()
    for (const file of sourceFiles()) {
      const text = readFileSync(file, 'utf8')
      if (!/\b(?:const en|en:|en\s*=)/.test(text)) continue
      const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true)
      const visit = (node: ts.Node): void => {
        if ((ts.isVariableDeclaration(node) || ts.isPropertyAssignment(node))
          && node.name.getText(source) === 'en' && node.initializer) {
          let value = node.initializer
          while (ts.isAsExpression(value) || ts.isSatisfiesExpression(value)) value = value.expression
          if (ts.isObjectLiteralExpression(value)) {
            const keys = new Set<string>()
            for (const prop of value.properties) {
              if (!ts.isPropertyAssignment(prop) || !ts.isStringLiteralLike(prop.initializer)) continue
              const key = prop.name.getText(source)
              if (keys.has(key) || !prop.initializer.text.trim()) errors.push(`${relative(file)}: ${key}`)
              keys.add(key)
            }
            if (keys.size) owners.add(relative(file))
          }
        }
        ts.forEachChild(node, visit)
      }
      visit(source)
    }
    expect([...owners]).toContain('packages/client/locale/src/locales/en.ts')
    expect(owners.size).toBeGreaterThan(10)
    expect(errors).toEqual([])
  }, 60_000)
})
