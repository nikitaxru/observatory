import { readFileSync } from 'node:fs';
import { assemble } from './assemble.mjs';

const cabinet = 'build/cabinet/';
const encode = file => readFileSync(file).toString('base64');
const items = JSON.parse(readFileSync(cabinet+'layout.json','utf8'));
for (const item of Object.values(items)) {
  if (item.file) item.glb = encode('build/delivery/' + item.file + '.glb');
}
await assemble('cabinet', { items, frame: encode(cabinet+'frame.glb') }, cabinet+'controller.html');
