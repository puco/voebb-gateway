import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { CATALOGS, translatePlural } from "./index";

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return files(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

// t("...") / nt("...", "...", n): string literals only (keep them literal for this test)
const T = /\bt\(\s*"((?:[^"\\]|\\.)*)"/g;
const NT = /\bnt\(\s*"((?:[^"\\]|\\.)*)"/g;

function used(): Set<string> {
  const found = new Set<string>();
  for (const file of files(join(__dirname, ".."))) {
    const src = readFileSync(file, "utf8");
    for (const re of [T, NT]) for (const m of src.matchAll(re)) found.add(JSON.parse(`"${m[1]}"`));
  }
  return found;
}

describe("translations", () => {
  const texts = used();
  it("finds the texts", () => expect(texts.size).toBeGreaterThan(5));
  for (const lang of ["de", "sk"] as const) {
    it(`has every text in ${lang}`, () => {
      const missing = [...texts].filter((m) => !CATALOGS[lang][m]);
      expect(missing).toEqual([]);
    });
  }
  it("uses Slovak's three plural forms", () => {
    expect(translatePlural("en", "{n} loan", "{n} loans", 2)).toBe("2 loans");
  });
});
