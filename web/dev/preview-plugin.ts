import type {Plugin} from 'vite';
import {previewResponse} from './preview-data';

export function previewPlugin(): Plugin {
  return {
    name:'workbench-readonly-preview',apply:'serve',enforce:'pre',
    configureServer(server) {
      server.middlewares.use((request,response,next)=>{
        if(!request.url?.startsWith('/api/')) return next();
        // Consume every API request here; preview must never reach the real proxy.
        const result=previewResponse(request.method??'GET',request.url);
        response.statusCode=result.status;
        response.setHeader('Content-Type','application/json; charset=utf-8');
        response.setHeader('Cache-Control','no-store');
        response.end(JSON.stringify(result.body));
      });
    },
  };
}
