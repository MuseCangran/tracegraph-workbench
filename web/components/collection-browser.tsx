'use client';
import { useEffect, useState } from 'react';
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  FileText,
  Search,
  X,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  NativeSelect,
  NativeSelectOption,
} from '@/components/ui/native-select';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { readService, serviceUrl } from '@/lib/service';

export type DataRecord = Record<string, unknown>;
type Page = {
  fields: string[];
  rows: DataRecord[];
  total: number;
  offset: number;
  limit: number;
};
const fieldLabels: Record<string, string> = {
  id: '记录标识',
  human_readable_id: '序号',
  title: '名称',
  type: '类型',
  description: '描述',
  source: '来源实体',
  target: '目标实体',
  weight: '关系权重',
  degree: '关联数',
  frequency: '出现次数',
  text: '原文内容',
  n_tokens: '文本长度',
  document_id: '文档标识',
  asset_path: '附件路径',
  locator: '文档位置',
  download_url: '附件',
  status: '处理状态',
  summary: '摘要',
  full_content: '报告全文',
  rank: '主题评分',
  findings: '研究发现',
  entity_ids: '关联实体',
  relationship_ids: '关联关系',
  text_unit_ids: '证据片段',
  parent: '上级主题',
  children: '下级主题',
  community: '主题编号',
  level: '层级',
  size: '规模',
  period: '时间范围',
  creation_date: '创建时间',
  labelZh: '概念名称',
  definition: '定义',
  module: '所属模块',
  labelEn: '英文名称',
  sourceIds: '来源依据',
  page_number: 'PDF 页码',
  pdf_pages: '关联页码',
  pages: '文档页数',
  kind: '资料类型',
  clause: '条款',
  source_id: '来源标识',
  review_status: '内容核对状态',
};
function valueText(value: unknown) {
  if (value == null) return '—';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean')
    return String(value);
  return JSON.stringify(value, null, 2) ?? '—';
}
export function CollectionBrowser({
  collection,
  label,
  snapshot,
  onClose,
  sourceLabel = '内置快照',
}: {
  collection: string;
  label: string;
  snapshot?: DataRecord[];
  sourceLabel?: string;
  onClose: () => void;
}) {
  const [page, setPage] = useState<Page | null>(null);
  const [offset, setOffset] = useState(0),
    [limit, setLimit] = useState(20);
  const [draft, setDraft] = useState(''),
    [query, setQuery] = useState('');
  const [busy, setBusy] = useState(true),
    [error, setError] = useState(false),
    [revision, setRevision] = useState(0);
  const [record, setRecord] = useState<DataRecord | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 20000);
    const start = window.setTimeout(() => {
      setBusy(true);
      setError(false);
      if (snapshot) {
        const rows = query
          ? snapshot.filter((item) =>
              JSON.stringify(item).toLowerCase().includes(query.toLowerCase()),
            )
          : snapshot;
        setPage({
          fields: Object.keys(snapshot[0] ?? {}),
          rows: rows.slice(offset, offset + limit),
          total: rows.length,
          offset,
          limit,
        });
        setBusy(false);
        return;
      }
      readService<Page>(
        `/api/database/${encodeURIComponent(collection)}?offset=${offset}&limit=${limit}&query=${encodeURIComponent(query)}`,
        controller.signal,
      )
        .then((result) => {
          if (!controller.signal.aborted) {
            setPage(result);
            setBusy(false);
          }
        })
        .catch(() => {
          if (!disposed) {
            setError(true);
            setBusy(false);
          }
        });
    }, 0);
    let disposed = false;
    return () => {
      disposed = true;
      window.clearTimeout(start);
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [collection, offset, limit, query, revision, snapshot]);
  const fields = page?.fields ?? [];
  const preferred = [
    'human_readable_id',
    'title',
    'labelZh',
    'source',
    'target',
    'type',
    'description',
    'definition',
    'text',
    'summary',
    'degree',
    'weight',
  ];
  const columns = [
    ...preferred.filter((field) => fields.includes(field)),
    ...fields.filter((field) => !preferred.includes(field)),
  ].slice(0, 5);
  return (
    <section className="collection-browser" aria-label={`${label}内容`}>
      <div className="record-heading">
        <div>
          <Button
            variant="ghost"
            size="icon"
            onClick={onClose}
            aria-label="返回数据库概览"
          >
            <ArrowLeft />
          </Button>
          <div>
            <span className="eyebrow">
              {snapshot ? 'KNOWLEDGE SNAPSHOT' : 'COLLECTION EXPLORER'}
            </span>
            <h2>
              {label}
              <small>{snapshot ? sourceLabel : '数据库记录'}</small>
            </h2>
          </div>
        </div>
        <Button
          variant="ghost"
          size="icon"
          aria-label="关闭数据浏览"
          onClick={onClose}
        >
          <X />
        </Button>
      </div>
      <form
        className="record-search"
        onSubmit={(event) => {
          event.preventDefault();
          setOffset(0);
          setQuery(draft.trim());
        }}
      >
        <div className="search-field">
          <Search />
          <Input
            value={draft}
            maxLength={200}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="在记录内容中搜索…"
            aria-label="搜索数据记录"
          />
        </div>
        <Button type="submit" variant="outline">
          搜索记录
        </Button>
        {query && (
          <Button
            variant="ghost"
            onClick={() => {
              setDraft('');
              setQuery('');
              setOffset(0);
            }}
          >
            清除筛选
          </Button>
        )}
        <span>
          {page
            ? `${page.total.toLocaleString()} 条${query ? '匹配' : ''}记录`
            : '正在读取'}
        </span>
      </form>
      <p className="record-help">
        点击“查看详情”展开完整记录，包括长文本与关联标识。
      </p>
      {error ? (
        <div className="record-error" role="alert">
          <strong>数据读取暂时失败</strong>
          <span>请稍后重试，或返回查看其他集合。</span>
          <Button
            variant="outline"
            onClick={() => setRevision((value) => value + 1)}
          >
            重新读取
          </Button>
        </div>
      ) : (
        <div className="database-table-panel record-table" aria-busy={busy}>
          <Table>
            <TableHeader>
              <TableRow>
                {columns.map((field) => (
                  <TableHead key={field}>
                    {fieldLabels[field] ?? field}
                  </TableHead>
                ))}
                <TableHead>操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {!busy &&
                page?.rows.map((row, i) => (
                  <TableRow key={`${offset}-${i}`}>
                    {columns.map((field) => (
                      <TableCell key={field}>
                        <span
                          className={`record-cell ${field === 'text' || field === 'description' || field === 'summary' ? 'is-text' : ''}`}
                        >
                          {valueText(row[field]).slice(0, 200)}
                        </span>
                      </TableCell>
                    ))}
                    <TableCell>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setRecord(row)}
                      >
                        <FileText />
                        查看详情
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              {(busy || !page?.rows.length) && (
                <TableRow>
                  <TableCell colSpan={columns.length + 1}>
                    <div className="table-empty">
                      <Search />
                      <strong>
                        {busy ? '正在读取记录…' : '没有找到匹配记录'}
                      </strong>
                      <span>{busy ? '请稍候' : '试试其他关键词'}</span>
                    </div>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </div>
      )}
      <div className="record-pagination">
        <span>
          {page && !busy && !error
            ? page.total
              ? `${offset + 1}–${Math.min(offset + limit, page.total)} / ${page.total.toLocaleString()}`
              : '0 条记录'
            : '—'}
        </span>
        <div>
          <label htmlFor="page-size">每页</label>
          <NativeSelect
            id="page-size"
            value={limit}
            onChange={(event) => {
              setLimit(Number(event.target.value));
              setOffset(0);
            }}
          >
            {[10, 20, 50].map((size) => (
              <NativeSelectOption key={size} value={size}>
                {size} 条
              </NativeSelectOption>
            ))}
          </NativeSelect>
          <Button
            variant="outline"
            size="icon"
            disabled={busy || offset === 0}
            aria-label="上一页"
            onClick={() => setOffset((value) => Math.max(0, value - limit))}
          >
            <ChevronLeft />
          </Button>
          <Button
            variant="outline"
            size="icon"
            disabled={busy || error || !page || offset + limit >= page.total}
            aria-label="下一页"
            onClick={() => setOffset((value) => value + limit)}
          >
            <ChevronRight />
          </Button>
        </div>
      </div>
      <Dialog
        open={record !== null}
        onOpenChange={(open) => {
          if (!open) setRecord(null);
        }}
      >
        <DialogContent className="record-dialog">
          {typeof record?.download_url === 'string' && record.download_url.startsWith('/api/graphs/') && (
            <a href={serviceUrl(record.download_url)} target="_blank" rel="noreferrer" className="text-sm underline">打开原始图片或图表数据</a>
          )}
          <DialogHeader>
            <DialogTitle>
              {valueText(record?.title ?? record?.labelZh ?? '记录详情')}
            </DialogTitle>
            <DialogDescription>{label} · 完整字段与内容</DialogDescription>
          </DialogHeader>
          <dl className="record-fields">
            {record &&
              Object.entries(record).map(([field, value]) => (
                <div key={field}>
                  <dt>
                    {fieldLabels[field] ?? field}
                    <small>{field}</small>
                  </dt>
                  <dd>{valueText(value)}</dd>
                </div>
              ))}
          </dl>
        </DialogContent>
      </Dialog>
    </section>
  );
}
