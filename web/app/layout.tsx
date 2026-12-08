import type { Metadata } from 'next';
import './globals.css';
import './workbench.css';
import './knowledge.css';
import './rag.css';
import './product.css';
export const metadata: Metadata = {
  title: 'TraceGraph Workbench',
  description: '管理企业知识库、文档版本与解析任务，追溯原件和处理过程。',
  icons: { icon: '/favicon.svg' },
};
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="zh-CN"><body><script src="/runtime-config.js" />{children}</body></html>;
}
