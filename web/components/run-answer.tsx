'use client';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {citationNumber} from '@/lib/run-presentation';

export function RunAnswer({answer,citations,onSource}:{answer:string;citations:string[];onSource:(id:string)=>void}) {
  // Only explicit evidence IDs become citation anchors. No paragraph inference.
  const text=answer.replace(/\[([^\]\n]+)\]/g,(whole,id:string)=>citations.includes(id)?`[${citations.indexOf(id)+1}](#evidence-${id})`:whole);
  return <div className="run-answer-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} components={{a:({href,children})=>{
    const index=citationNumber(href,citations);
    return index>=0?<button className="inline-citation" onClick={()=>onSource(citations[index])} aria-label={`打开来源 ${index+1}`}>{index+1}</button>:<a href={href} rel="noreferrer" target="_blank">{children}</a>;
  }}}>{text}</ReactMarkdown></div>;
}
