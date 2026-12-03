// 从 lib/hooks.ts 拆分（2026-09-06）：共享类型。


// ==================== 类型 ====================
export interface Project {
  id: number;
  name: string;
  description: string | null;
  owner_id: number | null;
  /** 归属部门；null = 未分配（公共可见）。非超管看不见别的部门的项目。 */
  department_id: number | null;
  created_at?: string;
  env_count: number;
  case_count: number;
}

export interface Environment {
  id: number;
  project_id: number;
  name: string;
  base_url: string;
  headers: string | null;
}

export interface ApiItem {
  id: number;
  project_id: number;
  module_id: number | null;
  name: string;
  method: string;
  path: string;
  headers: string | null;
  params: string | null;
  body: string | null;
  assertions: string | null;
  /** 响应提取器（§5.35），JSON 数组文本，每元素 {name, source, expr, scope}。
      **提取只在接口资产上维护**：用例步骤不再各配一份，否则两处都有时判不清用哪个。 */
  extractors: string | null;
  /** 接口级前置：纯脚本 setup，每次本接口被步骤引用时执行。无引用用例项——
      资产反向依赖编排会成环，「先跑另一个用例」属用例级前置（§3.11）。 */
  pre_language: string;
  pre_script: string | null;
  pre_dependencies: string | null;
}

/** 用例（后端 CaseOut 全字段）。列表页只读前几个字段，详情页读全部。 */
export interface TestCaseItem {
  id: number;
  project_id: number;
  folder_id: number | null;
  name: string;
  case_type: string;
  method: string | null;
  url: string | null;
  api_id: number | null;
  request: string | null;
  assertions: string | null;
  // extractors 不在这里：提取器只在接口资产上（ApiItem.extractors，§5.35 单源）
  ui_steps: string | null;
  script_source: string | null;
  api_steps: string | null;
  source?: "manual" | "ai" | string;
  source_ref?: string | null;
  pre_language: string;
  pre_script: string | null;
  pre_ref_case_id: number | null;
  pre_dependencies: string | null;
  post_language: string;
  post_script: string | null;
  post_dependencies: string | null;
  post_db_conn_id: number | null;
  /** SQL 用例绑定的数据库连接；后端 TestCaseOut 一直返回它，此处漏声明导致
      parseCase(data) 类型不匹配（CaseApiPayload 要求该字段）。 */
  db_conn_id: number | null;
  /** 显式绑定的参数化数据集（§3.7）；null = 不绑定，走 `${}` 隐式兜底 */
  param_dataset_id: number | null;
  /** 要跑的数据行 id（JSON 数组文本）；null/空 = 该数据集全部行 */
  param_row_ids: string | null;
  created_at?: string;
}

export interface DashboardStats {
  project_total: number;
  case_total: number;
  exec_total: number;
  pass_rate: number;
}

