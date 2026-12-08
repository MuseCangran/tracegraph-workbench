'use client';
// oxlint-disable jsx-a11y/prefer-tag-over-role -- Interactive SVG nodes and relationship paths.
import { useId, useMemo, useRef, useState } from 'react';
import { circleNodeLabel } from '@/lib/graph-node-label';
import { useGraphViewBox } from '@/components/graph-viewport';
import { layoutNetwork, type Point } from '@/lib/graph-exploration';
import type { GraphEdge, GraphPayload } from '@/lib/rag-types';

const relations = new Map<string, string>();
const relationLabel = (e: GraphEdge) => relations.get(e.predicate ?? '') ?? e.predicate ?? e.description;
const scopeLabels: Record<string, string> = {};

export function NetworkCanvas({ graph, anchor, selected, edgeSelected, onSelect, onFocus, onEdge, label, color, nodeColor, labels, inspectable = true }: {
  graph: GraphPayload; anchor: string; selected: string; edgeSelected: string;
  onSelect: (id: string) => void; onFocus: (id: string) => void; onEdge: (id: string) => void;
  label: (type: string) => string; color: (type: string) => string; nodeColor?: (id: string) => string; labels: boolean; inspectable?: boolean;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const marker = useId().replace(/:/g, '');
  const base = useMemo(() => layoutNetwork(graph.nodes, graph.edges, anchor), [graph, anchor]);
  const [dragged, setDragged] = useState<Record<string, Point>>({});
  const [hovered, setHovered] = useState('');
  const drag = useRef<{ id: string; x: number; y: number; start: Point; moved: boolean } | null>(null);
  const positions = new Map([...base].map(([id, point]) => [id, dragged[id] ?? point]));
  const values = [...base.values()];
  const minX = Math.min(-440, ...values.map((p) => p.x - 160)), minY = Math.min(-290, ...values.map((p) => p.y - 110));
  const width = Math.max(880, ...values.map((p) => p.x + 160 - minX)), height = Math.max(580, ...values.map((p) => p.y + 110 - minY));
  const viewBox = useGraphViewBox({ x: minX, y: minY, w: width, h: height });
  const adjacency = new Set([selected]);
  graph.edges.forEach((e) => { if (e.source === selected) adjacency.add(e.target); if (e.target === selected) adjacency.add(e.source); });
  const pairCounts = new Map<string, number>();
  graph.edges.forEach((e) => { const key = [e.source, e.target].sort().join('|'); pairCounts.set(key, (pairCounts.get(key) ?? 0) + 1); });
  const pairSeen = new Map<string, number>();
  function pointer(event: React.PointerEvent): Point {
    const point = svg.current!.createSVGPoint(); point.x = event.clientX; point.y = event.clientY;
    return point.matrixTransform(svg.current!.getScreenCTM()!.inverse());
  }
  return <svg ref={svg} className="kg-network-svg" viewBox={viewBox} aria-label={`当前关联网络，${graph.nodes.length} 个实体，${graph.edges.length} 条关系`}>
    <defs><marker id={marker} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="context-stroke" /></marker></defs>
    {graph.edges.map((edge) => {
      const a = positions.get(edge.source), b = positions.get(edge.target); if (!a || !b) return null;
      const key = [edge.source, edge.target].sort().join('|'), count = pairCounts.get(key)!;
      const order = pairSeen.get(key) ?? 0; pairSeen.set(key, order + 1);
      const dx = b.x - a.x, dy = b.y - a.y, length = Math.max(1, Math.hypot(dx, dy));
      const offset = count > 1 ? (order - (count - 1) / 2) * 46 * (edge.source < edge.target ? 1 : -1) : 0;
      const cx = (a.x + b.x) / 2 - dy / length * offset, cy = (a.y + b.y) / 2 + dx / length * offset;
      const trim = (p: Point, tx: number, ty: number) => { const x = tx - p.x, y = ty - p.y, t = 55 / Math.max(Math.hypot(x, y), 0.001); return { x: p.x + x * t, y: p.y + y * t }; };
      const start = trim(a, cx, cy), end = trim(b, cx, cy);
      const self = edge.source === edge.target;
      const path = self ? `M ${a.x + 32} ${a.y - 41} C ${a.x + 130} ${a.y - 160 - order * 45},${a.x - 160} ${a.y - 160 - order * 45},${a.x - 32} ${a.y - 41}` : `M ${start.x} ${start.y} Q ${cx} ${cy} ${end.x} ${end.y}`;
      const active = edge.id === edgeSelected || edge.source === (hovered || selected) || edge.target === (hovered || selected);
      const show = labels && (graph.edges.length <= 22 || active);
      return <g key={edge.id} className={`kg-link ${active ? 'is-active' : ''} ${edge.id === edgeSelected ? 'is-selected' : ''}`}>
        <path d={path} markerEnd={`url(#${marker})`} className="kg-link-line" />
        <path d={path} className="kg-link-hit" role="button" tabIndex={0} aria-label={`关系：${relationLabel(edge)}，${inspectable ? '查看证据' : '选中关系'}`} onClick={() => onEdge(edge.id)} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onEdge(edge.id); } }}><title>{relationLabel(edge)}{inspectable ? ' · 点击查看原文证据' : ''}</title></path>
        {show && <text x={self ? a.x : (a.x + 2 * cx + b.x) / 4} y={self ? a.y - 120 - order * 30 : (a.y + 2 * cy + b.y) / 4 - 7} className="kg-link-label" textAnchor="middle">{relationLabel(edge)}</text>}
      </g>;
    })}
    {graph.nodes.map((node) => {
      const p = positions.get(node.id)!; const title = circleNodeLabel(node.title, 52);
      return <g key={node.id} transform={`translate(${p.x} ${p.y})`} className={`kg-card-node ${node.id === selected ? 'is-selected' : ''} ${node.id === anchor ? 'is-anchor' : ''} ${selected && !adjacency.has(node.id) ? 'is-dimmed' : ''}`} role="button" tabIndex={0}
        aria-label={`${node.title}，${label(node.type)}，${inspectable ? '点击查看详情，双击展开关联' : '点击选中，双击居中'}`}
        onPointerDown={(event) => { if (event.button !== 0) return; event.stopPropagation(); event.currentTarget.setPointerCapture(event.pointerId); const xy = pointer(event); drag.current = { id: node.id, x: xy.x, y: xy.y, start: p, moved: false }; }}
        onPointerMove={(event) => { if (!drag.current || drag.current.id !== node.id) return; const xy = pointer(event); const dx = xy.x - drag.current.x, dy = xy.y - drag.current.y; if (Math.hypot(dx, dy) > 4) drag.current.moved = true; if (drag.current.moved) { const next = { x: drag.current.start.x + dx, y: drag.current.start.y + dy }; setDragged((previous) => ({ ...previous, [node.id]: next })); } }}
        onPointerUp={(event) => { event.stopPropagation(); if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId); }}
        onPointerCancel={() => { drag.current = null; }}
        onClick={() => { if (!drag.current?.moved) onSelect(node.id); drag.current = null; }} onDoubleClick={() => onFocus(node.id)}
        onMouseEnter={() => setHovered(node.id)} onMouseLeave={() => setHovered('')}
        onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(node.id); } }}>
        <title>{`${node.title}\n${label(node.type)} · ${scopeLabels[node.scope ?? ''] ?? node.scope ?? ''}`}</title>
        <circle r="52" className="kg-card-background" style={{ fill: nodeColor ? nodeColor(node.id) : color(node.type) }} />

        {title.lines.map((text, i) => <text key={i} x="0" textAnchor="middle" dominantBaseline="central" y={title.startY + i * title.lineHeight} className="kg-circle-name" style={{ fontSize: title.fontSize }}>{text}</text>)}
      </g>;
    })}
  </svg>;
}
