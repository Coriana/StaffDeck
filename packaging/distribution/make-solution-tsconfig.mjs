// Convert the host or client tsconfig into a solution that builds its project
// references in dependency order. The noEmit root includes upstream-only files
// such as website/**/*.ts. Drop those globs and exclude optional packages whose
// paths match any extra command-line arguments.
import { readFileSync, writeFileSync } from 'node:fs'

const [, , input, output, ...dropPatterns] = process.argv
if (!input || !output) {
  console.error('usage: make-solution-tsconfig.mjs <in.json> <out.json> [drop-substring...]')
  process.exit(2)
}

// Strip full-line comments and trailing commas before parsing the engine configs.
const raw = readFileSync(input, 'utf8')
  .replace(/^\s*\/\/.*$/gm, '')
  .replace(/,(\s*[}\]])/g, '$1')

const config = JSON.parse(raw)
delete config.include
delete config.exclude
config.files = []

const before = (config.references ?? []).length
if (dropPatterns.length > 0) {
  config.references = (config.references ?? []).filter(
    (ref) => !dropPatterns.some((pattern) => ref.path.includes(pattern)),
  )
}

writeFileSync(output, JSON.stringify(config, null, 2))
console.log(
  `[make-solution-tsconfig] ${input} -> ${output}, references ${before} -> ${config.references.length}`,
)
