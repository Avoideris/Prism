"use client";

import type { Dispatch, SetStateAction } from "react";
import {
  Button,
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
import type { Assertion } from "@/components/case-editor/types";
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
  precondition,
  setPrecondition,
  apiTab,
  setApiTab,
}: ApiEditorModalProps) {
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
          <Button onClick={onSave} disabled={saving || !form.name.trim()}>
            {saving ? "保存中…" : "保存"}
          </Button>
        </>
      }
    >
      <div className="max-h-[65vh] space-y-4 overflow-y-auto pr-1">
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">接口名称</label>
          <Input
            className="w-full"
            value={form.name}
            onChange={(event) => setForm((current) => ({ ...current, name: event.target.value }))}
            placeholder="如：用户登录"
          />
        </div>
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
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">路径</label>
            <Input
              className="w-full font-mono"
              value={form.path}
              onChange={(event) => setForm((current) => ({ ...current, path: event.target.value }))}
              placeholder="/api/xxx"
            />
          </div>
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
              { key: "precondition", label: "前置条件" },
              { key: "debug", label: "调试" },
            ]}
            active={apiTab}
            onChange={setApiTab}
          />
          <div className="pt-4">
            {apiTab === "headers" && (
              <ApiParamsDual label="Headers" rows={headerRows} onChange={setHeaderRows} />
            )}
            {apiTab === "params" && (
              <ApiParamsDual label="Params" rows={paramRows} onChange={setParamRows} />
            )}
            {apiTab === "body" && <ApiBodyEditor value={bodyModel} onChange={setBodyModel} />}
            {apiTab === "assertions" && (
              <AssertionsTab value={assertions} onChange={setAssertions} />
            )}
            {apiTab === "precondition" && (
              <ApiPreconditionTab
                value={precondition}
                onChange={(patch) => setPrecondition((current) => ({ ...current, ...patch }))}
                projectId={activePid}
              />
            )}
            {apiTab === "debug" && (
              <ApiDebugTab
                method={form.method}
                path={form.path}
                headerRows={headerRows}
                paramRows={paramRows}
                bodyModel={bodyModel}
                projectId={activePid}
              />
            )}
          </div>
        </div>
      </div>
    </Modal>
  );
}
