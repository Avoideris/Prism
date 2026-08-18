"use client";

import { useState } from "react";
import { Play, Trash2, Loader2, CheckCircle2, XCircle, Eye, ZoomIn } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Modal,
  Select,
  Segmented,
  Input,
  Table,
  StatusBadge,
  EmptyState,
  type Column,
} from "@/components/ui";
import {
  useExecRecords,
  useProjects,
  useCases,
  useEnvironments,
  useSuites,
  runTests,
  deleteExecRecord,
  getExecRecord,
  type ExecRecord,
  type SuiteItem,
} from "@/lib/hooks";

interface StepResult {
  name: string;
  status: string;
  duration_ms: number;
  error?: string;
  artifacts?: Array<{ type: string; name: string; url: string }>;
}
interface CaseResult {
  case_id: number;
  name: string;
  status: string;
  duration_ms: number;
  steps: StepResult[];
  error?: string;
}

function resolveArtifactUrl(url: string): string {
  try {
    // URL 构造器会把历史截图中的中文文件名正确转成 percent-encoding，
    // 同时保留 /uploads 的 Next 代理路径。
    return new URL(url, window.location.origin).toString();
  } catch {
    return url;
  }
}
export default function ExecutionRecordsPage() {
  const { data: records, isLoading } = useExecRecords();
  const { data: projects } = useProjects();

  const [runOpen, setRunOpen] = useState(false);
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;
  const [runMode, setRunMode] = useState<"case" | "suite">("case");
  const { data: cases } = useCases(activeProject);
  const { data: envs } = useEnvironments(activeProject);
  const { data: suites } = useSuites(activeProject);

  const [selectedCases, setSelectedCases] = useState<number[]>([]);
  const [selectedSuite, setSelectedSuite] = useState<number | null>(null);
  // 选用例时的二级类型过滤：接口用例 / UI 用例（需求 §3.13 分类选择器）
  const [caseFilter, setCaseFilter] = useState<"api" | "ui">("api");
  const [envId, setEnvId] = useState<number | null>(null);
  const [runName, setRunName] = useState("");
  const [workers, setWorkers] = useState(1);
  const [running, setRunning] = useState(false);

  const [resultOpen, setResultOpen] = useState(false);
  const [previewImage, setPreviewImage] = useState<string | null>(null);
  const [lastResult, setLastResult] = useState<{
    status: string;
    total: number;
    passed: number;
    failed: number;
    results: CaseResult[];
    // 参数化数据集展开/截断提示（§3.7）；历史记录回看时后端不返回，故可选
    notes?: string[];
  } | null>(null);

  function toggleCase(id: number) {
    setSelectedCases((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  async function handleRun() {
    if (runMode === "suite" ? !selectedSuite : selectedCases.length === 0) return;
    setRunning(true);
    try {
      const res = await runTests({
        name: runName || undefined,
        case_ids: runMode === "case" ? selectedCases : undefined,
        suite_id: runMode === "suite" ? selectedSuite ?? undefined : undefined,
        env_id: envId ?? undefined,
        workers,
      });
      setLastResult(res as never);
      setRunOpen(false);
      setSelectedCases([]);
      setSelectedSuite(null);
      setRunName("");
      // 接口返回的就是最终执行结果，直接展示，不再打开会无限等待的 SSE 日志。
      setResultOpen(true);
    } catch (e) {
      alert("执行失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setRunning(false);
    }
  }

  async function openResult(recordId: number) {
    try {
      const detail = await getExecRecord(recordId);
      setLastResult(detail as unknown as typeof lastResult);
      setResultOpen(true);
    } catch (error) {
      alert("读取执行结果失败：" + (error instanceof Error ? error.message : "未知错误"));
    }
  }

  const columns: Column<ExecRecord>[] = [
    {
      key: "name",
      title: "执行名称",
      render: (r) => <span className="font-medium text-foreground">{r.name}</span>,
    },
    {
      key: "target_type",
      title: "类型",
      width: "80px",
      render: (r) => (
        <span className="rounded bg-muted px-2 py-0.5 text-small text-muted-foreground">
          {r.target_type === "suite" ? "套件" : "用例"}
        </span>
      ),
    },
    { key: "status", title: "状态", width: "110px", render: (r) => <StatusBadge status={r.status} /> },
    {
      key: "result",
      title: "结果",
      render: (r) => (
        <span className="text-small tnum">
          <span className="text-success">{r.passed} 通过</span>
          {r.failed > 0 && <span className="ml-2 text-destructive">{r.failed} 失败</span>}
          {r.skipped > 0 && <span className="ml-2 text-muted-foreground">{r.skipped} 跳过</span>}
          <span className="ml-2 text-muted-foreground">/ 共 {r.total}</span>
        </span>
      ),
    },
    {
      key: "duration_ms",
      title: "耗时",
      width: "90px",
      render: (r) => <span className="tnum text-muted-foreground">{(r.duration_ms / 1000).toFixed(2)}s</span>,
    },
    { key: "triggered_by", title: "触发", width: "80px" },
    {
      key: "actions",
      title: "操作",
      width: "120px",
      render: (r) => (
        <div className="flex items-center gap-1">
          <Button size="sm" variant="ghost" title="查看结果" onClick={() => openResult(r.id)}>
            <Eye className="h-3.5 w-3.5 text-muted-foreground" />
          </Button>
          <Button size="sm" variant="ghost" onClick={() => deleteExecRecord(r.id)}>
            <Trash2 className="h-3.5 w-3.5 text-destructive" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="执行记录"
        description="选择用例真实执行，查看执行历史与结果"
        actions={
          <Button onClick={() => setRunOpen(true)}>
            <Play className="h-4 w-4" /> 新建执行
          </Button>
        }
      />

      {isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : !records || records.length === 0 ? (
        <EmptyState
          title="还没有执行记录"
          action={
            <Button onClick={() => setRunOpen(true)}>
              <Play className="h-4 w-4" /> 新建执行
            </Button>
          }
        />
      ) : (
        <Table columns={columns} data={records} />
      )}

      {/* 新建执行 */}
      <Modal
        open={runOpen}
        onClose={() => setRunOpen(false)}
        title="新建执行"
        width="max-w-2xl"
        footer={
          <>
            <Button variant="default" onClick={() => setRunOpen(false)}>
              取消
            </Button>
            <Button
              onClick={handleRun}
              disabled={running || (runMode === "suite" ? !selectedSuite : selectedCases.length === 0)}
            >
              {running ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" /> 执行中…
                </>
              ) : (
                <>
                  <Play className="h-4 w-4" />{" "}
                  {runMode === "suite"
                    ? selectedSuite
                      ? "执行套件"
                      : "选择套件"
                    : `执行 (${selectedCases.length})`}
                </>
              )}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">执行名称</label>
            <Input
              className="w-full"
              value={runName}
              onChange={(e) => setRunName(e.target.value)}
              placeholder="可选，默认自动命名"
            />
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">项目</label>
              <Select
                className="w-full"
                value={activeProject ?? ""}
                onChange={(e) => {
                  setProjectId(Number(e.target.value));
                  setSelectedCases([]);
                  setSelectedSuite(null);
                }}
              >
                {projects?.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">环境</label>
              <Select
                className="w-full"
                value={envId ?? ""}
                onChange={(e) => setEnvId(e.target.value ? Number(e.target.value) : null)}
              >
                <option value="">不指定</option>
                {envs?.map((en) => (
                  <option key={en.id} value={en.id}>
                    {en.name}
                  </option>
                ))}
              </Select>
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">并发线程</label>
            <Select className="w-full" value={workers} onChange={(e) => setWorkers(Number(e.target.value))}>
              {[1, 2, 4, 8, 16].map((count) => (
                <option key={count} value={count}>{count} {count === 1 ? "（顺序执行）" : "个 worker"}</option>
              ))}
            </Select>
            <p className="mt-1 text-caption text-faint-foreground">
              跨用例传递全局变量时请选择 1；并发模式适用于相互独立的用例，单个用例内部步骤仍按顺序执行。
            </p>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">执行对象</label>
            <Segmented
              className="w-full"
              options={[
                { value: "case", label: "用例（可多选）" },
                { value: "suite", label: "用例套件" },
              ]}
              value={runMode}
              onChange={(v) => {
                setRunMode(v);
                setSelectedCases([]);
                setSelectedSuite(null);
              }}
            />
          </div>
          {runMode === "case" ? (
            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <label className="text-small text-muted-foreground">
                  选择用例（已选 {selectedCases.length}）
                </label>
              </div>
              {/* 二级类型选择器：按用例类型分桶（接口用例 / UI 用例） */}
              <div className="mb-2">
                <Segmented
                  className="w-full"
                  options={[
                    { value: "api", label: "接口用例" },
                    { value: "ui", label: "UI 用例" },
                  ]}
                  value={caseFilter}
                  onChange={(v) => setCaseFilter(v as "api" | "ui")}
                />
              </div>
              <div className="max-h-56 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
                {(() => {
                  const filtered = (cases ?? []).filter((c) =>
                    caseFilter === "ui" ? c.case_type === "ui" : c.case_type !== "ui",
                  );
                  if ((cases ?? []).length === 0) {
                    return <div className="py-6 text-center text-small text-muted-foreground">该项目暂无用例</div>;
                  }
                  if (filtered.length === 0) {
                    return (
                      <div className="py-6 text-center text-small text-muted-foreground">
                        该项目下无{caseFilter === "ui" ? "UI" : "接口"}用例
                      </div>
                    );
                  }
                  return filtered.map((c) => (
                    <label
                      key={c.id}
                      className="flex cursor-pointer items-center gap-2.5 rounded px-2 py-1.5 transition-colors hover:bg-muted/50"
                    >
                      <input
                        type="checkbox"
                        checked={selectedCases.includes(c.id)}
                        onChange={() => toggleCase(c.id)}
                        className="accent-foreground"
                      />
                      <span className="text-body text-foreground">{c.name}</span>
                      <span className="rounded bg-muted px-1.5 py-0.5 text-caption text-muted-foreground">
                        {c.case_type === "ui" ? "UI" : "API"}
                      </span>
                      {c.method && (
                        <span className="ml-auto font-mono text-caption text-muted-foreground">
                          {c.method} {c.url}
                        </span>
                      )}
                    </label>
                  ));
                })()}
              </div>
            </div>
          ) : (
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">选择套件</label>
              <div className="max-h-56 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
                {!suites || suites.length === 0 ? (
                  <div className="py-6 text-center text-small text-muted-foreground">该项目暂无套件</div>
                ) : (
                  suites.map((s: SuiteItem) => (
                    <label
                      key={s.id}
                      className="flex cursor-pointer items-center gap-2.5 rounded px-2 py-1.5 transition-colors hover:bg-muted/50"
                    >
                      <input
                        type="radio"
                        name="suite"
                        checked={selectedSuite === s.id}
                        onChange={() => setSelectedSuite(s.id)}
                        className="accent-foreground"
                      />
                      <span className="text-body text-foreground">{s.name}</span>
                      <span className="ml-auto text-caption text-muted-foreground">{s.case_count} 用例</span>
                    </label>
                  ))
                )}
              </div>
            </div>
          )}
        </div>
      </Modal>

      {/* 结果详情 */}
      <Modal
        open={resultOpen}
        onClose={() => setResultOpen(false)}
        title="执行结果"
        width="max-w-2xl"
        footer={<Button onClick={() => setResultOpen(false)}>关闭</Button>}
      >
        {lastResult && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-4 rounded-lg bg-muted/50 p-3 text-body">
              <StatusBadge status={lastResult.status} />
              <span className="tnum text-success">{lastResult.passed} 通过</span>
              <span className="tnum text-destructive">{lastResult.failed} 失败</span>
              <span className="tnum text-muted-foreground">共 {lastResult.total}</span>
            </div>
            {/* 参数化数据驱动提示：展开条数 / 数据集截断，不静默 */}
            {lastResult.notes && lastResult.notes.length > 0 && (
              <ul className="space-y-1 rounded-lg border border-border bg-muted/30 p-3 text-small text-muted-foreground">
                {lastResult.notes.map((n, i) => (
                  <li key={i}>· {n}</li>
                ))}
              </ul>
            )}
            <div className="max-h-72 space-y-2 overflow-y-auto">
              {lastResult.results.map((r, ri) => (
                // 参数化展开后同一 case_id 会出现多条，key 必须带序号
                <div key={`${r.case_id}-${ri}`} className="rounded-lg border border-border p-3">
                  <div className="flex items-center gap-2">
                    {r.status === "passed" ? (
                      <CheckCircle2 className="h-4 w-4 text-success" />
                    ) : (
                      <XCircle className="h-4 w-4 text-destructive" />
                    )}
                    <span className="font-medium text-foreground">{r.name}</span>
                    <span className="ml-auto tnum text-caption text-muted-foreground">
                      {(r.duration_ms / 1000).toFixed(2)}s
                    </span>
                  </div>
                  {r.error && <div className="mt-1.5 text-small text-destructive">{r.error}</div>}
                  {r.steps?.map((s, i) => (
                    <div key={i} className="mt-1 pl-6 text-small text-muted-foreground">
                      {s.status === "passed" ? "✓" : "✗"} {s.name}
                      {s.error && <span className="text-destructive"> — {s.error}</span>}
                      {s.artifacts?.filter((artifact) => artifact.type === "screenshot").map((artifact) => (
                        <button
                          key={artifact.url}
                          type="button"
                          onClick={() => setPreviewImage(resolveArtifactUrl(artifact.url))}
                          className="group relative ml-6 mt-2 block h-20 w-32 overflow-hidden rounded-md border border-border bg-muted focus:outline-none focus:ring-2 focus:ring-ring"
                          aria-label="放大执行截图"
                          title="点击放大"
                        >
                          <img
                            src={resolveArtifactUrl(artifact.url)}
                            alt="执行截图缩略图"
                            className="h-full w-full object-cover transition-transform group-hover:scale-105"
                          />
                          <span className="absolute inset-0 flex items-center justify-center bg-black/0 text-white opacity-0 transition group-hover:bg-black/30 group-hover:opacity-100">
                            <ZoomIn className="h-4 w-4" />
                          </span>
                        </button>
                      ))}
                    </div>
                  ))}
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={!!previewImage}
        onClose={() => setPreviewImage(null)}
        title="执行截图预览"
        width="max-w-6xl"
        footer={<Button onClick={() => setPreviewImage(null)}>关闭</Button>}
      >
        {previewImage ? (
          <div className="flex max-h-[72vh] items-center justify-center overflow-auto rounded-lg bg-black/90 p-3">
            <img
              src={previewImage}
              alt="放大的执行截图"
              className="max-h-[68vh] max-w-full object-contain"
            />
          </div>
        ) : null}
      </Modal>

    </div>
  );
}
