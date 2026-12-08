'use client';

// oxlint-disable jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex -- The diagram region provides keyboard pan/zoom as well as pointer controls.

import {
  createContext,
  useContext,
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { Expand, Focus, Minus, Plus, Shrink } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { vectorViewBox } from '@/lib/graph-camera';

const VectorViewport = createContext({ x: 0, y: 0, scale: 1, w: 800, h: 600 });
export function useGraphViewport() { return useContext(VectorViewport); }
export function useGraphViewBox(bounds: { x: number; y: number; w: number; h: number }) {
  return vectorViewBox(bounds, useContext(VectorViewport));
}

export function GraphViewport({
  children,
  label,
  resetKey,
  vector = false,
}: {
  children: ReactNode;
  label: string;
  resetKey?: string;
  vector?: boolean;
}) {
  const root = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ x: 0, y: 0, scale: 1 });
  const [expanded, setExpanded] = useState(false);
  const [size, setSize] = useState({ w: 800, h: 600 });
  useEffect(() => {
    const element = root.current;
    if (!element || !vector) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width: w, height: h } = entry.contentRect;
      if (w > 0 && h > 0) setSize({ w, h });
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [vector]);
  const gesture = useRef<{
    x: number;
    y: number;
    originX: number;
    originY: number;
    moved: boolean;
    active: boolean;
  } | null>(null);
  const reset = useCallback(() => setView({ x: 0, y: 0, scale: 1 }), []);
  const zoom = useCallback(
    (factor: number, x = 0, y = 0) =>
      setView((previous) => {
        const scale = Math.max(0.35, Math.min(4, previous.scale * factor));
        const ratio = scale / previous.scale;
        return {
          scale,
          x: x - (x - previous.x) * ratio,
          y: y - (y - previous.y) * ratio,
        };
      }),
    [],
  );
  useEffect(() => {
    const frame = requestAnimationFrame(reset);
    return () => cancelAnimationFrame(frame);
  }, [resetKey, reset]);
  useEffect(() => {
    const element = root.current;
    if (!element) return;
    function wheel(event: WheelEvent) {
      if ((event.target as Element).closest('button')) return;
      event.preventDefault();
      const rect = element!.getBoundingClientRect();
      zoom(
        Math.exp(-event.deltaY * 0.0015),
        event.clientX - rect.left - rect.width / 2,
        event.clientY - rect.top - rect.height / 2,
      );
    }
    element.addEventListener('wheel', wheel, { passive: false });
    return () => element.removeEventListener('wheel', wheel);
  }, [zoom]);
  useEffect(() => {
    if (!expanded) return;
    root.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setExpanded(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [expanded]);
  return (
    <section
      ref={root}
      className={`graph-viewport ${expanded ? 'is-expanded' : ''}`}
      aria-label={label}
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.target !== event.currentTarget) return;
        if (event.key === '+' || event.key === '=') {
          event.preventDefault();
          zoom(1.2);
        }
        if (event.key === '-') {
          event.preventDefault();
          zoom(1 / 1.2);
        }
        if (event.key === '0') reset();
        const delta: Record<string, [number, number]> = {
          ArrowLeft: [40, 0],
          ArrowRight: [-40, 0],
          ArrowUp: [0, 40],
          ArrowDown: [0, -40],
        };
        if (delta[event.key]) {
          event.preventDefault();
          const [x, y] = delta[event.key];
          setView((v) => ({ ...v, x: v.x + x, y: v.y + y }));
        }
      }}
      onPointerDown={(event) => {
        if (event.button !== 0 || (event.target as Element).closest('button'))
          return;
        gesture.current = {
          x: event.clientX,
          y: event.clientY,
          originX: view.x,
          originY: view.y,
          moved: false,
          active: true,
        };
      }}
      onPointerMove={(event) => {
        const current = gesture.current;
        if (!current?.active) return;
        const dx = event.clientX - current.x,
          dy = event.clientY - current.y;
        if (Math.hypot(dx, dy) > 4) {
          current.moved = true;
          event.currentTarget.setPointerCapture(event.pointerId);
        }
        if (current.moved)
          setView((v) => ({
            ...v,
            x: current.originX + dx,
            y: current.originY + dy,
          }));
      }}
      onPointerUp={(event) => {
        if (gesture.current) gesture.current.active = false;
        if (event.currentTarget.hasPointerCapture(event.pointerId))
          event.currentTarget.releasePointerCapture(event.pointerId);
      }}
      onPointerLeave={() => {
        if (gesture.current?.active && !gesture.current.moved)
          gesture.current = null;
      }}
      onPointerCancel={() => {
        gesture.current = null;
      }}
      onClickCapture={(event) => {
        if (gesture.current?.moved) {
          event.preventDefault();
          event.stopPropagation();
        }
        gesture.current = null;
      }}
    >
      <div
        className={`graph-transform ${vector ? 'is-vector' : ''}`}
        style={vector ? undefined : {
          transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`,
        }}
      >
        <VectorViewport.Provider value={{ ...view, ...size }}>{children}</VectorViewport.Provider>
      </div>
      <div className="viewport-hint">
        <span className="live-dot" />
        滚轮缩放 · 拖拽漫游
      </div>
      <div
        className="viewport-controls"
        onPointerDown={(event) => event.stopPropagation()}
      >
        <Button
          variant="ghost"
          size="icon"
          aria-label="缩小图谱"
          onClick={() => zoom(1 / 1.2)}
        >
          <Minus />
        </Button>
        <span className="zoom-value">{Math.round(view.scale * 100)}%</span>
        <Button
          variant="ghost"
          size="icon"
          aria-label="放大图谱"
          onClick={() => zoom(1.2)}
        >
          <Plus />
        </Button>
        <i />
        <Button
          variant="ghost"
          size="icon"
          aria-label="图谱居中"
          onClick={reset}
        >
          <Focus />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label={expanded ? '退出全屏' : '全屏图谱'}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? <Shrink /> : <Expand />}
        </Button>
      </div>
    </section>
  );
}
