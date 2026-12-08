export type SourceLocator = { kind?: 'pdf' | 'image' | 'docx' | 'pptx' | 'table'; page?: number; page_width?: number; page_height?: number; rotation?: number; width?: number; height?: number; bbox?: number[]; element_id?: string; ordinal?: number; slide?: number; sheet?: string; cell_range?: string; row_start?: number; row_end?: number; line_start?: number; line_end?: number; header_row?: number };
type Size = { width: number; height: number };
export function locatorLabel(locator: SourceLocator | null | undefined): string {
  if (!locator) return '定位不可用';
  if (locator.kind === 'docx') return `DOCX · ${locator.element_id}`;
  if (locator.slide) return `幻灯片 ${locator.slide}${locator.element_id ? ` · ${locator.element_id}` : ''}`;
  if (locator.sheet) return `${locator.sheet} · ${locator.cell_range ?? ''}`;
  if (locator.page) return `第 ${locator.page} 页`;
  if (locator.row_start) return `CSV 第 ${locator.row_start}–${locator.row_end ?? locator.row_start} 行`;
  if (locator.line_start) return `第 ${locator.line_start}–${locator.line_end ?? locator.line_start} 行`;
  if (locator.kind === 'image') return `原图 ${locator.width} × ${locator.height}`;
  return '定位不可用';
}
export function sourceViewport(locator: SourceLocator, imageSize: Size, viewportSize: Size) {
  const width = locator.kind === 'pdf' ? locator.page_width! : locator.width ?? imageSize.width;
  const height = locator.kind === 'pdf' ? locator.page_height! : locator.height ?? imageSize.height;
  const bbox = locator.bbox ?? [0, 0, width, height];
  if (![width, height, viewportSize.width, viewportSize.height, ...bbox].every(Number.isFinite) || Math.min(width, height, viewportSize.width, viewportSize.height) <= 0 || bbox.length !== 4 || !(0 <= bbox[0] && bbox[0] < bbox[2] && bbox[2] <= width && 0 <= bbox[1] && bbox[1] < bbox[3] && bbox[3] <= height)) throw new Error('来源区域超出原图范围');
  const rotation = locator.kind === 'pdf' ? locator.rotation ?? 0 : 0;
  if (![0, 90, 180, 270].includes(rotation)) throw new Error('来源旋转超出支持范围');
  const point = (x: number, y: number) => rotation === 90 ? [height-y, x] : rotation === 180 ? [width-x, height-y] : rotation === 270 ? [y, width-x] : [x,y];
  const corners = [point(bbox[0],bbox[1]), point(bbox[2],bbox[1]), point(bbox[0],bbox[3]), point(bbox[2],bbox[3])];
  const display = rotation % 180 ? { width: height, height: width } : { width, height };
  const scale = Math.min(viewportSize.width/display.width, viewportSize.height/display.height);
  const offsetX = (viewportSize.width-display.width*scale)/2, offsetY = (viewportSize.height-display.height*scale)/2;
  const xs=corners.map(p=>p[0]), ys=corners.map(p=>p[1]);
  return { scale, rotation, region: {left: offsetX+Math.min(...xs)*scale, top: offsetY+Math.min(...ys)*scale,
    width: (Math.max(...xs)-Math.min(...xs))*scale, height: (Math.max(...ys)-Math.min(...ys))*scale} };
}
