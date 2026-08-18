"use client";

import { useState } from "react";
import { Play, Loader2 } from "lucide-react";
import { Button, Select } from "@/components/ui";
import { useEnvironments, debugApi, type ApiDebugResult } from "@/lib/hooks";
import {
  serializeBody,
  serializeKV,
  type BodyModel,
  type KVRow,
} from "@/components/api-editor/model";

/** 接口调试 Tab：发一次真实请求（不落库、不做断言），查看响应与耗时。 */
export function ApiDebugTab({
  method,
  path,
  headerRows,
  paramRows,
  bodyModel,
  projectId,
}: {
  method: string;
  path: string;
  headerRows: KVRow[];
  paramRows: KVRow[];
  bodyModel: BodyModel;
  projectId: number | null;
}) {
  const { data: envs } = useEnvironments(projectId);
  const [envId, setEnvId] = useState<number | null>(null);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<ApiDebugResult | null>(null);

  async function handleRun() {
    if (!path.trim()) {
      alert("请填写接口路径");
      return;
    }
    setRunning(true);
    setResult(null);
    try {
      const res = await debugApi({
        method,
        path,
        headers: serializeKV(headerRows),
        params: serializeKV(paramRows),
        body: serializeBody(bodyModel),
        env_id: envId,
      });
      setResult(res);
    } catch (e) {
      setResult({
        ok: false,
        status: null,
        headers: {},
        body: null,
        elapsed_ms: 0,
        error: e instanceof Error ? e.message : "未知错误",
      });
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <div className="flex items-center gap-2">
          <span className="shrink-0 text-small text-muted-foreground">环境</span>
          <Select
            className="w-48"
            value={envId ?? ""}
            onChange={(e) => setEnvId(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">无（需完整 URL）</option>
            {(envs ?? []).map((env) => (
              <option key={env.id} value={env.id}>
                {env.name}
              </option>
            ))}
          </Select>
        </div>
        <Button onClick={handleRun} disabled={running || !path.trim()}>
          {running ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              发送中
            </>
          ) : (
            <>
              <Play className="h-4 w-4" />
              发送
            </>
          )}
        </Button>
      </div>

      {result && (
        <div className="space-y-3">
          <div className="flex items-center gap-4 text-small">
            <span
              className={`font-medium ${
                result.ok && result.status && result.status < 400
                  ? "text-success"
                  : "text-destructive"
              }`}
            >
              {result.ok ? `状态码: ${result.status}` : "请求失败"}
            </span>
            <span className="text-muted-foreground">耗时: {result.elapsed_ms} ms</span>
          </div>

          {result.error && (
            <div className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
              {result.error}
            </div>
          )}

          {result.ok && (
            <>
              <div>
                <div className="mb-1.5 text-small font-medium text-muted-foreground">
                  响应头
                </div>
                <div className="max-h-32 overflow-auto rounded-md border border-border bg-muted/30 p-2 font-mono text-xs">
                  {Object.keys(result.headers).length === 0 ? (
                    <span className="text-faint-foreground">无</span>
                  ) : (
                    Object.entries(result.headers).map(([k, v]) => (
                      <div key={k} className="text-foreground">
                        <span className="text-muted-foreground">{k}:</span> {v}
                      </div>
                    ))
                  )}
                </div>
              </div>

              <div>
                <div className="mb-1.5 text-small font-medium text-muted-foreground">
                  响应体
                </div>
                <div className="max-h-80 overflow-auto rounded-md border border-border bg-muted/30 p-3 font-mono text-xs">
                  <pre className="whitespace-pre-wrap break-words text-foreground">
                    {typeof result.body === "object"
                      ? JSON.stringify(result.body, null, 2)
                      : String(result.body ?? "")}
                  </pre>
                </div>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
