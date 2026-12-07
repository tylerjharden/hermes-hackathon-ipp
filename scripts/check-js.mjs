import { execFileSync } from "node:child_process"
import { readdirSync, readFileSync, statSync } from "node:fs"
import { join, relative } from "node:path"

const ROOT = new URL("..", import.meta.url).pathname

function walk(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    if (entry === "node_modules" || entry === ".git" || entry === "stage") continue
    const full = join(dir, entry)
    const stat = statSync(full)
    if (stat.isDirectory()) {
      walk(full, out)
    } else if (full.endsWith(".js") || full.endsWith(".mjs")) {
      out.push(full)
    }
  }
  return out
}

function findUnusedImports(filePath) {
  const source = readFileSync(filePath, "utf8")
  const importRe = /^import\s+([^;\n]+?)\s+from\s+["'][^"']+["']/gm
  const unused = []
  let match
  while ((match = importRe.exec(source)) !== null) {
    const clause = match[1].trim()
    const bodyWithoutImport = source.slice(0, match.index) + source.slice(match.index + match[0].length)
    const names = []
    const namedMatch = clause.match(/\{([^}]+)\}/)
    if (namedMatch) {
      for (const part of namedMatch[1].split(",")) {
        const cleaned = part.trim()
        if (!cleaned) continue
        const alias = cleaned.split(/\s+as\s+/)
        names.push((alias[1] || alias[0]).trim())
      }
    }
    const defaultPart = clause.replace(/\{[^}]*\}/, "").replace(/,/g, "").trim()
    if (defaultPart && !defaultPart.startsWith("*")) {
      names.push(defaultPart)
    }
    for (const name of names) {
      const refRe = new RegExp(`\\b${name}\\b`)
      if (!refRe.test(bodyWithoutImport)) {
        unused.push(name)
      }
    }
  }
  return unused
}

const files = [
  ...walk(join(ROOT, "scripts")),
  ...walk(join(ROOT, "plugins")),
].sort()

const errors = []
for (const file of files) {
  const rel = relative(ROOT, file)
  execFileSync(process.execPath, ["--check", file], { stdio: "pipe" })
  const unused = findUnusedImports(file)
  for (const name of unused) {
    errors.push(`${rel}: unused import '${name}'`)
  }
}

const desktopPlugins = files.filter((file) => relative(ROOT, file).endsWith("/desktop/plugin.js"))
for (const plugin of desktopPlugins) {
  execFileSync(
    process.execPath,
    [
      "--import",
      join(ROOT, "scripts/register-desktop-loader.mjs"),
      join(ROOT, "scripts/check-desktop.mjs"),
      plugin,
    ],
    { stdio: "pipe" },
  )
}

if (errors.length > 0) {
  for (const err of errors) {
    console.error(err)
  }
  process.exit(1)
}

console.log(`Checked ${files.length} JS/MJS files and ${desktopPlugins.length} desktop plugins.`)
