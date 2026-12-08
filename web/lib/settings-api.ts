import { serviceUrl } from './service';
import type { SettingField, SettingValues, SecretIntents } from './settings-draft';

export type SettingsSchema = {schema_version:number; categories:{id:string;label:string}[]; fields:SettingField[]};
export type SettingsSnapshot = {
  base_revision:string|null; persisted_revision:string|null; effective_revision:string|null; extraction_inherited?:boolean;
  model_setup?:Record<string,{model:string;base_url:string;status:'missing_configuration'|'missing_credentials'|'ready_unverified';inherited:boolean}>;
  values:SettingValues; secrets:Record<string,{is_set:boolean;revision?:string}>;
  field_sources:Record<string,{effective_source:string;locked_reason:string|null}>;
  sync_status:string; apply_status:string; file_label:string;
  services:{name:string;status:string;effective_revision:string|null;loaded_at?:string}[];
  reload_command?:string; last_apply?:{status:string;error:string|null;at:string}|null;
  errors:{key?:string;message:string}[]; capabilities:{probe:boolean;apply:boolean;controlled_cli?:boolean};
};
export type SettingsDiff = {key:string;label:string;before:SettingValueDisplay;after:SettingValueDisplay;sensitive:boolean};
type SettingValueDisplay = string | number | boolean | null | Record<string,unknown>;
export type SettingsValidation = {valid:boolean;errors:{key:string;message:string}[];diff:SettingsDiff[];impact:string[];maintenance_required:boolean;base_revision:string};
export type SettingsChange = {id:string;revision:string;previous_revision:string;created_at:string;actor:string;source:string;status:string;changes:SettingsDiff[]};
export type SettingsPayload = {base_revision:string;request_id:string;patch:SettingValues;secrets:SecretIntents;inherit_extraction?:boolean};
export type RestoreDraft = {base_revision:string;patch:SettingValues;secrets:SecretIntents;warnings:string[]};
export class SettingsApiError extends Error {
  status: number; code?:string; latest?:SettingsSnapshot;
  constructor(message:string,status:number,code?:string,latest?:SettingsSnapshot) {
    super(message); this.status=status;this.code=code;this.latest=latest;
  }
}
export async function settingsRequest<T>(path='', options:RequestInit={}):Promise<T> {
  const headers = new Headers(options.headers);
  headers.set('X-Requested-With','GraphRAG');
  if(options.body) headers.set('Content-Type','application/json');
  const response = await fetch(serviceUrl(`/api/admin/settings${path}`), {...options,headers,credentials:'include',signal:options.signal??AbortSignal.timeout(20000)});
  let result;
  try { result=await response.json(); } catch { throw new SettingsApiError('配置服务暂不可用，请稍后重试',response.status); }
  if(!response.ok) {
    if(response.status===401 && typeof window!=='undefined')window.dispatchEvent(new Event('workbench:session-expired'));
    const detail=result.detail;
    throw new SettingsApiError(typeof detail==='string'?detail:detail?.message??'配置操作未完成，请检查填写内容',response.status,detail?.code,detail?.latest);
  }
  return result as T;
}
