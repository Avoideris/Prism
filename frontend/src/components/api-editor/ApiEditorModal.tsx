"use client";

import { useEffect, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import {
  Button,
  Field,
  Input,
  Modal,
  Select,
  Tabs,
} from "@/components/ui";
import { ApiParamsDual } from "./ApiParamsEditor";
import { ApiBodyEditor } from "./ApiBodyEditor";
import { ApiPreconditionTab } from "./ApiPreconditionTab";
import { ApiDebugTab } from "./ApiDebugTab";
import { AssertionsTab } from "@/components/case-editor/AssertionsTab";
import { ExtractorsTab } from "@/components/case-editor/ExtractorsTab";
import type { Assertion, Extractor } from "@/components/case-editor/types";
import type {
  ApiEditorForm,
  BodyModel,
  KVRow,
  PreconditionModel,
} from "./model";

interface ApiEditorModalProps {
  editApi: { id: number } | null;
  form: ApiEditorForm;
  setForm: Dispatch<SetStateAction<ApiEditorForm>>;
  saving: boolean;
  onSave: () => void;
  onClose: () => void;
  activePid: number | null;
  modules: Array<{ id: number; name: string }> | undefined;
  headerRows: KVRow[];
  setHeaderRows: Dispatch<SetStateAction<KVRow[]>>;
  paramRows: KVRow[];
  setParamRows: Dispatch<SetStateAction<KVRow[]>>;
  bodyModel: BodyModel;
  setBodyModel: Dispatch<SetStateAction<BodyModel>>;
  assertions: Assertion[];
  setAssertions: Dispatch<SetStateAction<Assertion[]>>;
  extractors: Extractor[];
  setExtractors: Dispatch<SetStateAction<Extractor[]>>;
  precondition: PreconditionModel;
  setPrecondition: Dispatch<SetStateAction<PreconditionModel>>;
  apiTab: string;
  setApiTab: (tab: string) => void;
}

export function ApiEditorModal({
  editApi,
  form,
  setForm,
  saving,
  onSave,
  onClose,
  activePid,
  modules,
  headerRows,
  setHeaderRows,
  paramRows,
  setParamRows,
  bodyModel,
  setBodyModel,
  assertions,
  setAssertions,
  extractors,
  setExtractors,
  precondition,
  setPrecondition,
  apiTab,
  setApiTab,
}: ApiEditorModalProps) {
  // 进过调试页签没有：进过就一直挂着（见下面挂载处的说明）
  const [debugVisited, setDebugVisited] = useState(apiTab === "debug");
  // 必填提示显示开关：用户点过保存才显示红字（避免一打开弹框就满屏红），
  // 字段填上后提示随之消失
  const [showErrors, setShowErrors] = useState(false);
  useEffect(() => {
    if (apiTab === "debug") setDebugVisited(true);
  }, [apiTab]);

  return (
    <Modal
      open
      onClose={onClose}
      title={editApi ? "编辑接口" : "新增接口"}
      width="max-w-3xl"
      footer={
        <>
          <Button variant="default" onClick={onClose}>
            取消
          </Button>
          <Button
            onClick={() => {
              // 必填校验前置：缺字段时点亮红字提示，不通过不调 onSave
              if (!form.name.trim() || !form.path.trim()) {
                setShowErrors(true);
                return;
              }
              onSave();
            }}
            disabled={saving}
          >
            {saving ? "保存中…" : "保存"}
          </Button>
        </>
      }
    >
      <div className="max-h-[65vh] space-y-4 overflow-y-auto pr-1">
        <Field label="接口名称" required error={showErrors ? (!form.name.trim() ? "请输入接口名称" : "") : ""}>
          <Input
            className="w-full"
            value={form.name}
            error={showErrors && !form.name.trim()}
            onChange={(event) => setForm((current) => ({ ...current, name: event.target.value }))}
            placeholder="如：用户登录"
          />
        </Field>
        <div className="grid grid-cols-[100px_1fr] gap-3">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">方法</label>
            <Select
              className="w-full"
              value={form.method}
              onChange={(event) => setForm((current) => ({ ...current, method: event.target.value }))}
            >
              <option>GET</option>
              <option>POST</option>
              <option>PUT</option>
              <option>DELETE</option>
              <option>PATCH</option>
            </Select>
          </div>
          <Field label="路径" required error={showErrors ? (!form.path.trim() ? "请输入接口路径" : "") : ""}>
            <Input
              className="w-full font-mono"
              value={form.path}
              error={showErrors && !form.path.trim()}
              onChange={(event) => setForm((current) => ({ ...current, path: event.target.value }))}
              placeholder="/api/xxx"
            />
          </Field>
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">所属模块</label>
          <Select
            className="w-full"
            value={form.module_id}
            onChange={(event) => setForm((current) => ({ ...current, module_id: event.target.value }))}
          >
            <option value="">未分组</option>
            {(modules ?? []).map((module) => (
              <option key={module.id} value={module.id}>
                {module.name}
              </option>
            ))}
          </Select>
        </div>
        <div className="pt-2">
          <Tabs
            tabs={[
              { key: "headers", label: "Headers" },
              { key: "params", label: "Params" },
              { key: "body", label: "Body" },
              { key: "assertions", label: "默认断言" },
              { key: "extractors", label: "提取变量" },
              { key: "precondition", label: "前置条件" },
              { key: "debug", label: "调试" },
            ]}
            active={apiTab}
            onChange={setApiTab}
          />
          <div className="pt-4">
            {apiTab === "headers" && (
              <ApiParamsDual
                label="Headers"
                rows={headerRows}
                onChange={setHeaderRows}
                projectId={activePid}
              />
            )}
            {apiTab === "params" && (
              <ApiParamsDual
                label="Params"
                rows={paramRows}
                onChange={setParamRows}
                projectId={activePid}
              />
            )}
            {apiTab === "body" && (
              <ApiBodyEditor value={bodyModel} onChange={setBodyModel} projectId={activePid} />
            )}
            {apiTab === "assertions" && (
              <AssertionsTab value={assertions} onChange={setAssertions} />
            )}
            {apiTab === "extractors" && (
              <ExtractorsTab value={extractors} onChange={setExtractors} />
            )}
            {apiTab === "precondition" && (
              <ApiPreconditionTab
                value={precondition}
                onChange={(patch) => setPrecondition((current) => ({ ...current, ...patch }))}
                projectId={activePid}
              />
            )}
            {/* 调试页签**进过一次就常驻**（非激活时 hidden）：切去「提取变量」页签看一眼
                再回来，本次响应、树的展开状态、「已加入」条本来会全没了，得重发一次。
                其余页签照旧按需挂载——Body 里的编辑器在 display:none 下量不出宽高，不碰。 */}
            {debugVisited && (
              <div hidden={apiTab !== "debug"}>
                {/* preScript 传的是 `form` 里**当下编辑中**的那份（同 headers/body 口径），
                    不是库里已保存的：不然“改了脚本直接调试”跑的还是旧本子。 */}
                <ApiDebugTab
                  method={form.method}
                  path={form.path}
                  headerRows={headerRows}
                  paramRows={paramRows}
                  bodyModel={bodyModel}
                  projectId={activePid}
                  extractors={extractors}
                  setExtractors={setExtractors}
                  preScript={precondition.pre_script}
                  preLanguage={precondition.pre_language}
                />
              </div>
            )}
          </div>
        </div>
      </div>
    </Modal>
  );
}
