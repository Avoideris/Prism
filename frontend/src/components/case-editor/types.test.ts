import { describe, expect, it } from "vitest";
import { normalizeApiSteps, parseCase, serializeCase, UI_ACTIONS, type CaseApiPayload } from "./types";

/**
 * 浏览器录制会直接往 ui_steps 里写这些动作
 * （后端 services/codegen_parser.py 的 _ACTION_* 映射，由 test_codegen_parser.py 钉死）。
 * 动作表里少一个，编辑器的 `UI_ACTIONS.find(...) ?? UI_ACTIONS[0]` 会静默把它显示成
 * 「打开页面」、连元素下拉一起藏掉 —— 用户一动这一步就把录制结果改坏了。
 */
const RECORDER_ACTIONS = [
  "goto",
  "click",
  "dblclick",
  "fill",
  "hover",
  "scroll",
  "press",
  "set_checked",
  "select_option",
  "switch_page",
  "expect_visible",
  "expect_hidden",
  "expect_text",
  "expect_text_contains",
  "expect_value",
  "expect_url",
  "expect_title",
  "expect_enabled",
  "expect_disabled",
  "expect_checked",
];

describe("UI 动作表", () => {
  it("覆盖浏览器录制能产出的全部动作", () => {
    const known = new Set(UI_ACTIONS.map((action) => action.value));
    expect(RECORDER_ACTIONS.filter((action) => !known.has(action))).toEqual([]);
  });

  it("值下拉的默认项就是自身选项之一", () => {
    for (const action of UI_ACTIONS) {
      if (!action.valueOptions) continue;
      expect(action.needsValue).toBe(true);
      expect(action.valueOptions.length).toBeGreaterThan(0);
    }
  });
});

describe("case step compatibility", () => {
  it("expands legacy api_ids into one ordered step per API", () => {
    const steps = normalizeApiSteps([
      { title: "登录流程", api_ids: [11, 12], assertions: [] },
    ]);

    expect(steps.map((step) => step.api_id)).toEqual([11, 12]);
    expect(steps.map((step) => step.title)).toEqual(["登录流程 1", "登录流程 2"]);
  });

  it("keeps the new single-api step shape", () => {
    expect(normalizeApiSteps([{ api_id: 7 }])).toEqual([
      { api_id: 7, api_ids: undefined },
    ]);
  });
});

/**
 * 参数化绑定（§3.7）的存取往返。
 *
 * 行 id 是**数据集内部**编号，用例只存"跑哪几行"。这里锁三件容易写错的事：
 * 空数组要写成 null（"不勾 = 全部行"是后端 pick_rows 的口径，写 `[]` 会变成"跑 0 行"）、
 * 解绑数据集时行勾选必须一起清掉、脏数据里的非整数行号要被滤掉。
 */
const PARAM_PAYLOAD: CaseApiPayload = {
  id: 12,
  project_id: 1,
  name: "登录",
  case_type: "api",
  method: "POST",
  url: "/login",
  api_id: null,
  request: null,
  assertions: null,
  ui_steps: null,
  script_source: null,
  api_steps: null,
  pre_language: "python",
  pre_script: null,
  pre_ref_case_id: null,
  pre_dependencies: null,
  post_language: "python",
  post_script: null,
  post_dependencies: null,
  post_db_conn_id: null,
  db_conn_id: null,
  param_dataset_id: null,
  param_row_ids: null,
};

describe("参数化绑定往返", () => {
  it("绑定 + 行勾选原样回写", () => {
    const draft = parseCase({
      ...PARAM_PAYLOAD,
      param_dataset_id: 5,
      param_row_ids: "[1,3]",
    });

    expect(draft.param_dataset_id).toBe(5);
    expect(draft.param_row_ids).toEqual([1, 3]);

    const payload = serializeCase(draft);
    expect(payload.param_dataset_id).toBe(5);
    expect(payload.param_row_ids).toBe("[1,3]");
  });

  it("不勾行时写 null 而不是空数组文本", () => {
    const draft = parseCase({ ...PARAM_PAYLOAD, param_dataset_id: 5, param_row_ids: "[]" });

    expect(draft.param_row_ids).toEqual([]);
    expect(serializeCase(draft).param_row_ids).toBeNull();
  });

  it("没绑数据集时行勾选一律清空", () => {
    // 换绑/解绑后若把上一个数据集的行 id 留着，执行时会指到别的行上
    const payload = serializeCase({
      ...parseCase(PARAM_PAYLOAD),
      param_dataset_id: null,
      param_row_ids: [1, 2, 3],
    });

    expect(payload.param_dataset_id).toBeNull();
    expect(payload.param_row_ids).toBeNull();
  });

  it("行 id 里的脏数据被滤掉", () => {
    const draft = parseCase({
      ...PARAM_PAYLOAD,
      param_dataset_id: 5,
      param_row_ids: '[1,"2",null,3.5,4]',
    });

    expect(draft.param_row_ids).toEqual([1, 4]);
  });

  it("非法 JSON 不炸编辑器", () => {
    const draft = parseCase({ ...PARAM_PAYLOAD, param_dataset_id: 5, param_row_ids: "{坏数据" });

    expect(draft.param_row_ids).toEqual([]);
  });

  it("合法 JSON 但字段形状错误时降级为空集合", () => {
    const draft = parseCase({
      ...PARAM_PAYLOAD,
      request: "[]",
      assertions: '{"type":"status_code"}',
      ui_steps: "[null,1]",
      api_steps: '{"api_id":7}',
      pre_dependencies: "[null]",
      post_dependencies: "{}",
      param_row_ids: '{"row":1}',
    });

    expect(draft.request).toEqual({ headers: {}, params: {}, body: "" });
    expect(draft.assertions).toEqual([]);
    expect(draft.ui_steps).toEqual([]);
    expect(draft.api_steps).toEqual([]);
    expect(draft.pre_dependencies).toEqual([]);
    expect(draft.post_dependencies).toEqual([]);
    expect(draft.param_row_ids).toEqual([]);
  });

  it("老用例（两个字段缺失）解析成不绑定", () => {
    // 后端自愈补列前的历史记录里这两个键可能整个不存在
    const legacy = { ...PARAM_PAYLOAD } as Partial<CaseApiPayload>;
    delete legacy.param_dataset_id;
    delete legacy.param_row_ids;

    const draft = parseCase(legacy as CaseApiPayload);
    expect(draft.param_dataset_id).toBeNull();
    expect(draft.param_row_ids).toEqual([]);
  });
});
