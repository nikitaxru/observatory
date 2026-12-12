// All resources become part of a single file. It also works from a file:// URL.
import { build } from 'esbuild';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { checkGeometry } from './geometry.mjs';

const out = 'build/delivery';
const dir = 'scripts/viewer';
const encoded = name => readFileSync(join(out, name)).toString('base64');
const boards = ['Station-E', 'Guard-C'].map((id, i) => {
  const folder = i ? 'guard' : 'station';
  const checks = JSON.parse(readFileSync(join(out, folder, 'checks.json')));
  const rows = readFileSync(join(out, folder, 'bom.csv'), 'utf8').trim().split(/\r?\n/).slice(1);
  // Only the first two columns are needed. Footprint names may contain quoted commas.
  const values = Object.fromEntries(rows.map(row => {
    const pair = /^([A-Z]+\d+),([^",]+),/.exec(row);
    if (!pair) throw Error('Unsupported part reference or value: ' + row);
    return pair.slice(1);
  }));
  return { id, values, ...checks, glb: encoded(id + '.glb'),
    views: ['3D','top','back'].map(view => encoded(id + '-' + view + '.png')) };
});
for (const board of boards) {
  const name = board.id.split('-')[0].toLowerCase();
  await checkGeometry(board, readFileSync(join(out, name, name + '.d356'), 'utf8'));
}
const { outputFiles } = await build({
  entryPoints: [join(dir, 'viewer.js')], bundle: true, minify: true,
  legalComments: 'inline', write: false, target: 'es2020',
});
const license = readFileSync(join(dir, 'node_modules/three/LICENSE'), 'utf8');
const page = readFileSync(join(dir, 'index.html'), 'utf8')
  .replace('/*THREE_LICENSE*/', () => '/*\n' + license + '\n*/')
  .replace('/*BOARDS*/', () => 'const boards=' + JSON.stringify(boards) + ';')
  .replace('/*VIEWER*/', () => outputFiles[0].text);
writeFileSync(join(out, 'boards.html'), page);
