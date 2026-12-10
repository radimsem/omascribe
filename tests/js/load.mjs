import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const libDir = path.resolve(here, '../../lib');

export function load(filename) {
  const fullPath = path.join(libDir, filename);
  const src = fs.readFileSync(fullPath, 'utf8').replace(/^\s*\.pragma\s+library\s*\n/, '');
  const context = vm.createContext({ Math, Number, String, Array, JSON, isFinite, Date });
  vm.runInContext(src, context, { filename: fullPath });
  return context;
}
