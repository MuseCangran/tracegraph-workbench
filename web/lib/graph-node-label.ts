const segmenter = new Intl.Segmenter('zh-CN', { granularity: 'grapheme' });
const characters = (value: string) => Array.from(segmenter.segment(value), segment => segment.segment);

// Keep the complete name in tooltips/details; fit a readable excerpt inside the node.
export function circleNodeLabel(text: string, radius: number, maxFont = 16, measure?: (text: string, font: number) => number) {
  const width = Math.max(1, radius * 1.45), maxLines = 3;
  const fontSize = Math.min(maxFont, Math.max(8, radius * .42));
  const lineHeight = fontSize * 1.2;
  const availableLines = Math.max(1, Math.min(maxLines, Math.floor(radius * 1.3 / lineHeight)));
  const textWidth = measure ?? ((value: string, font: number) => characters(value).reduce((sum, char) => sum + (/[MW@]/.test(char) ? .95 : /[il.,' ]/.test(char) ? .3 : char.codePointAt(0)! <= 127 ? .62 : 1), 0) * font);
  const rows: string[] = []; let row = '';
  for (const char of characters(text.trim())) {
    if (row && textWidth(row + char, fontSize) > width) { rows.push(row); row = ''; }
    row += char;
  }
  if (row) rows.push(row);
  const lines = rows.slice(0, availableLines);
  if (rows.length > availableLines) {
    let last = lines[lines.length - 1] ?? '';
    while (last && textWidth(last + '…', fontSize) > width) last = characters(last).slice(0, -1).join('');
    lines[lines.length - 1] = last + '…';
  }
  return { lines, fontSize, lineHeight, startY: -(lines.length - 1) * lineHeight / 2 };
}
