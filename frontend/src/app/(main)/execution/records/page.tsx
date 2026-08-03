"use client";

import { useEffect, useRef, useState } from "react";
import { Play, Trash2, Loader2, CheckCircle2, XCircle, Activity, Square, AlertCircle, MinusCircle } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Modal,
  Select,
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
  runTests,
  deleteExecRecord,
  subscribeExecStream,
  mutate,
  type ExecRecord,
  type ExecStreamEvent,
} from "@/lib/hooks";

interface StepResult {
  name: string;
  status: string;
  duration_ms: number;
  error?: string;
}
interface CaseResult {
  case_id: number;
  name: string;
  status: string;
  duration_ms: number;
  steps: StepResult[];
  error?: string;
}
interface LiveStep {
  index: number;
  case_id?: number;
  name?: string;
  status?: string;
}
interface LiveSummary {
  total?: number;
  passed?: number;
  failed?: number;
  skipped?: number;
  status?: string;
  duration_ms?: number;
}

export default function ExecutionRecordsPage() {
  const { data: records, isLoading } = useExecRecords();
  const { data: projects } = useProjects();

  const [runOpen, setRunOpen] = useState(false);
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;
  const { data: cases } = useCases(activeProject);
  const { data: envs } = useEnvironments(activeProject);

  const [selectedCases, setSelectedCases] = useState<number[]>([]);
  const [envId, setEnvId] = useState<number | null>(null);
  const [runName, setRunName] = useState("");
  const [running, setRunning] = useState(false);

  const [resultOpen, setResultOpen] = useState(false);
  const [lastResult, setLastResult] = useState<{
    status: string;
    total: number;
    passed: number;
    failed: number;
    results: CaseResult[];
  } | null>(null);

  // —— 实时日志侧栏（SSE）：订阅 /execution/records/{id}/stream ——
  const [liveOpen, setLiveOpen] = useState(false);
  const [liveRecordId, setLiveRecordId] = useState<number | null>(null);
  const [liveSteps, setLiveSteps] = useState<LiveStep[]>([]);
  const [liveSummary, setLiveSummary] = useState<LiveSummary | null>(null);
  const [liveError, setLiveError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  function openLiveLog(recordId: number) {
    // 先关掉旧订阅
    abortRef.current?.abort();
    setLiveRecordId(recordId);
    setLiveSteps([]);
    setLiveSummary(null);
    setLiveError(null);
    setLiveOpen(true);
    abortRef.current = subscribeExecStream(recordId, {
      onEvent: (evt: ExecStreamEvent) => {
        if (evt.event === "step" && evt.case) {
          setLiveSteps((prev) => [
            ...prev,
            {
              index: evt.index ?? prev.length + 1,
              case_id: evt.case?.case_id,
              name: evt.case?.name,
              status: evt.case?.status,
            },
          ]);
        } else if (evt.event === "done") {
          setLiveSummary({
            total: evt.total,
            passed: evt.passed,
            failed: evt.failed,
            skipped: evt.skipped,
            status: evt.status,
            duration_ms: evt.duration_ms,
          });
        }
      },
      onError: (e) => setLiveError(e),
      onDone: () => {
        // 流结束后刷新记录列表，让状态/统计对齐
        mutate("/execution/records");
      },
    });
  }

  function stopLiveLog() {
    abortRef.current?.abort();
    abortRef.current = null;
  }

  function closeLiveLog() {
    stopLiveLog();
    setLiveOpen(false);
  }

  // 组件卸载时停止订阅，避免泄漏
  useEffect(() => () => abortRef.current?.abort(), []);

  function toggleCase(id: number) {
    setSelectedCases((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  async function handleRun() {
    if (selectedCases.length === 0) return;
    setRunning(true);
    try {
      const res = await runTests({
        name: runName || undefined,
        case_ids: selectedCases,
        env_id: envId ?? undefined,
      });
      setLastResult(res as never);
      setRunOpen(false);
      setSelectedCases([]);
      setRunName("");
      // 打开实时日志侧栏：对刚跑的记录订阅流。
      // run 阻塞返回时执行已结束，stream 会回放历史 step + done 收尾，
      // 用户能看到逐条进度轨迹与汇总；对仍 running 的记录则实时追加。
      if (res?.record_id) openLiveLog(res.record_id);
      else setResultOpen(true);
    } catch (e) {
      alert("执行失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setRunning(false);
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
    { key: "status", title: "状态", width: "90px", render: (r) => <StatusBadge status={r.status} /> },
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
          <Button
            size="sm"
            variant="ghost"
            title="实时日志"
            onClick={() => openLiveLog(r.id)}
          >
            <Activity className="h-3.5 w-3.5 text-muted-foreground" />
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
            <Button onClick={handleRun} disabled={running || selectedCases.length === 0}>
              {running ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" /> 执行中…
                </>
              ) : (
                <>
                  <Play className="h-4 w-4" /> 执行 ({selectedCases.length})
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
            <label className="mb-1.5 block text-small text-muted-foreground">
              选择用例（已选 {selectedCases.length}）
            </label>
            <div className="max-h-56 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
              {!cases || cases.length === 0 ? (
                <div className="py-6 text-center text-small text-muted-foreground">该项目暂无用例</div>
              ) : (
                cases.map((c) => (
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
                    {c.method && (
                      <span className="ml-auto font-mono text-caption text-muted-foreground">
                        {c.method} {c.url}
                      </span>
                    )}
                  </label>
                ))
              )}
            </div>
          </div>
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
            </div>            <div className="max-h-72 space-y-2 overflow-y-auto">
              {lastResult.results.map((r) => (
                <div key={r.case_id} className="rounded-lg border border-border p-3">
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
                    </div>
                  ))}
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      {/* 实时日志侧栏（SSE） */}
      <Modal
        open={liveOpen}
        onClose={closeLiveLog}
        title={`实时日志 #${liveRecordId ?? ""}`}
        width="max-w-2xl"
        footer={
          <div className="flex items-center gap-2">
            <span className="mr-auto text-caption text-muted-foreground">
              {liveSummary
                ? "执行已结束"
                : liveRecordId
                ? "正在订阅执行进度…"
                : ""}
            </span>
            <Button
              variant="default"
              onClick={closeLiveLog}
            >
              关闭
            </Button>
            {!liveSummary && (
              <Button variant="ghost" onClick={stopLiveLog}>
                <Square className="h-3.5 w-3.5" /> 停止订阅
              </Button>
            )}
          </div>
        }
      >
        <div className="space-y-4">
          {liveError && (
            <div className="flex items-center gap-2 rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-small text-destructive">
              <AlertCircle className="h-4 w-4" /> {liveError}
            </div>
          )}
          {liveSummary && (
            <div className="flex flex-wrap items-center gap-4 rounded-lg bg-muted/50 p-3 text-body">
              {liveSummary.status && <StatusBadge status={liveSummary.status} />}
              <span className="tnum text-success">{liveSummary.passed ?? 0} 通过</span>
              <span className="tnum text-destructive">{liveSummary.failed ?? 0} 失败</span>
              <span className="tnum text-muted-foreground">{liveSummary.skipped ?? 0} 跳过</span>
              <span className="tnum text-muted-foreground">/ 共 {liveSummary.total ?? 0}</span>
            </div>
          )}
          <div className="max-h-80 space-y-1.5 overflow-y-auto">
            {liveSteps.length === 0 && !liveSummary && (
              <div className="py-6 text-center text-small text-muted-foreground">
                <Loader2 className="mx-auto mb-2 h-4 w-4 animate-spin" />
                等待执行进度…
              </div>
            )}
            {liveSteps.map((s, i) => (
              <div
                key={i}
                className="flex items-center gap-2 rounded px-2 py-1.5 text-small"
              >
                <span className="tnum w-6 text-caption text-muted-foreground">
                  {s.index}.
                </span>
                {s.status === "passed" ? (
                  <CheckCircle2 className="h-3.5 w-3.5 text-success" />
                ) : s.status === "skipped" ? (
                  <MinusCircle className="h-3.5 w-3.5 text-muted-foreground" />
                ) : (
                  <XCircle className="h-3.5 w-3.5 text-destructive" />
                )}
                <span className="text-foreground">{s.name ?? `用例 #${s.case_id ?? ""}`}</span>
                <span className="ml-auto font-mono text-caption text-muted-foreground">
                  {s.status}
                </span>
              </div>
            ))}
          </div>
        </div>
      </Modal>
    </div>
  );
}
