import { build } from 'esbuild';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const dir = 'scripts/viewer';
export async function assemble(name, payload, file) {
  const { outputFiles } = await build({
    entryPoints: [join(dir, name + '.js')], bundle: true, minify: true,
    legalComments: 'inline', write: false, target: 'es2020',
  });
  const license = readFileSync(join(dir, 'node_modules/three/LICENSE'), 'utf8');
  const page = readFileSync(join(dir, name === 'viewer' ? 'index.html' : name+'.html'), 'utf8')
    .replace('/*THREE_LICENSE*/', () => '/*\n' + license + '\n*/')
    .replace('/*BOARDS*/', () => 'const boards=' + JSON.stringify(payload).replaceAll('<','\\u003c') + ';')
    .replace('/*VIEWER*/', () => outputFiles[0].text);
  writeFileSync(file, page);
}
