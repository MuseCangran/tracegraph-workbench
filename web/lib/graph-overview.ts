import type { GraphPayload, GraphNode } from './rag-types';

export type OverviewNode = {
  id: string; title: string; type: string; members: GraphNode[]; hub: boolean;
  x: number; y: number; radius: number;
};
export type OverviewLink = { source: string; target: string; kind: 'relation' | 'classification'; edgeIds: string[]; predicate: string };
export function overviewGraph(graph: GraphPayload, classes: { id: string; labelZh: string; parents: string[] }[], aggregate = true) {
  const groups = new Map<string, OverviewNode>(), memberToGroup = new Map<string, string>();
  for (const node of graph.nodes) {
    // A display-level concept group, never an assertion that source instances are identical.
    const id = aggregate && (graph.metadata?.pipeline_version ?? 0) < 2 ? `concept:${JSON.stringify([node.type, node.title.normalize('NFKC').trim().toLocaleLowerCase()])}` : node.id;
    if (!groups.has(id)) groups.set(id, { id, title: node.title, type: node.type, members: [], hub: false, x: 0, y: 0, radius: 6 });
    groups.get(id)!.members.push(node); memberToGroup.set(node.id, id);
  }
  const definitions = new Map((graph.metadata?.strategy === 'graphrag' ? [] : classes).map((c) => [c.id, c]));
  const hubs = new Map<string, OverviewNode>();
  const links: OverviewLink[] = [];
  function addType(type: string) {
    if (hubs.has(type)) return;
    const definition = definitions.get(type);
    hubs.set(type, { id: `class:${type}`, title: definition?.labelZh ?? type, type, members: [], hub: true, x: 0, y: 0, radius: 16 });
    for (const parent of definition?.parents ?? []) {
      addType(parent);
      links.push({source:`class:${type}`,target:`class:${parent}`,kind:'classification',edgeIds:[],predicate:'上位类别'});
    }
  }
  for (const group of groups.values()) {
    addType(group.type); hubs.get(group.type)!.members.push(...group.members);
    group.radius = 6 + Math.min(9, Math.log2(group.members.length) * 2);
    links.push({source:group.id,target:`class:${group.type}`,kind:'classification',edgeIds:[],predicate:'属于类别'});
  }
  const merged = new Map<string, OverviewLink>();
  for (const edge of graph.edges) {
    const source = memberToGroup.get(edge.source), target = memberToGroup.get(edge.target);
    if (!source || !target) continue;
    const predicate = edge.predicate ?? edge.description;
    const key = JSON.stringify([source,target,predicate]);
    if (!merged.has(key)) merged.set(key,{source,target,predicate,kind:'relation',edgeIds:[]});
    merged.get(key)!.edgeIds.push(edge.id);
  }
  links.push(...merged.values());
  const clusters = [...hubs.values()].sort((a,b)=>b.members.length-a.members.length||a.id.localeCompare(b.id));
  const clusterRadius = new Map(clusters.map(c=>[c.id, 85+Math.sqrt([...groups.values()].filter(g=>g.type===c.type).length)*37]));
  clusters.forEach((c,i)=> { const angle=i*2.399963, r=400*Math.sqrt(i); c.x=Math.cos(angle)*r;c.y=Math.sin(angle)*r; });
  // Layout only category centers quadratically; place thousands of members linearly.
  for(let pass=0;pass<180;pass++) {
    for(let i=0;i<clusters.length;i++) for(let j=i+1;j<clusters.length;j++) {
      const a=clusters[i],b=clusters[j],dx=b.x-a.x||.01,dy=b.y-a.y||.01,d=Math.hypot(dx,dy);
      const overlap=clusterRadius.get(a.id)!+clusterRadius.get(b.id)!+100-d;
      if(overlap>0) {const shift=overlap*.3; a.x-=dx/d*shift;a.y-=dy/d*shift;b.x+=dx/d*shift;b.y+=dy/d*shift;}
    }
  }
  const byType = new Map<string, OverviewNode[]>();
  for(const group of groups.values()) { if(!byType.has(group.type))byType.set(group.type,[]);byType.get(group.type)!.push(group); }
  for(const [type,members] of byType) {
    const center=hubs.get(type)!;
    members.sort((a,b)=>b.members.length-a.members.length||a.id.localeCompare(b.id));
    members.forEach((node,i)=>{const angle=i*2.399963,r=65+36*Math.sqrt(i);node.x=center.x+Math.cos(angle)*r;node.y=center.y+Math.sin(angle)*r;});
  }
  const nodes=[...clusters,...groups.values()];
  return {nodes,links,memberToGroup,groups,nodeById:new Map(nodes.map(n=>[n.id,n])),conceptCount:groups.size,classCount:hubs.size};
}

export function entityOverviewGraph(graph: GraphPayload, classes: {id: string; labelZh: string; parents: string[]; abstractModule?: boolean}[], aggregate = true) {
  const full = overviewGraph(graph, classes, aggregate);
  const broadTypes = new Set(['Component', 'Equipment', 'System', 'Aircraft', 'Configuration']);
  const placeholders = new Set((graph.metadata?.strategy === 'graphrag' ? [] : classes).filter(c => c.abstractModule || broadTypes.has(c.id)).map(c => c.labelZh.trim()));
  // This is a canvas projection only. Ontology definitions and source records remain intact.
  const nodes = full.nodes.filter(n => !n.hub && !placeholders.has(n.title.trim())).map(n => ({...n, radius: 24 + Math.min(8, Math.log2(n.members.length) * 2)}));
  const nodeById = new Map(nodes.map(n => [n.id, n]));
  const links = full.links.filter(e => e.kind === 'relation' && nodeById.has(e.source) && nodeById.has(e.target));
  return {...full, nodes, links, nodeById, groups: nodeById,
    categoryNodes: full.nodes.filter(n => n.hub && n.members.length > 0),
    memberToGroup: new Map([...full.memberToGroup].filter(([, group]) => nodeById.has(group))),
    conceptCount: nodes.length, classCount: 0, hiddenConceptCount: full.conceptCount - nodes.length};
}
