"use client";

import { useState } from "react";
import { FileBarChart, Plus, Trash2, Eye, ExternalLink, CheckCircle2, AlertCircle } from "lucide-react";
import {
  Button,
  Card,
  Column,
  EmptyState,
  Modal,
  PageHeader,
  Select,
  StatusBadge,
  Table,
} from "@/components/ui";
import {
  ReportItem,
  deleteReport,
  generateAllure,
  type AllureInfo,
  generateReport,
  getReportDetail,
  useExecRecords,
  useReports,
} from "@/lib/hooks";

interface FailedCase {
  case_id?: number;
  name?: string;
  status?: string;
  error?: string;
}

/** 报告管理：基于执行记录生成报告摘要，查看通过率与失败明细。 */
export default function ReportsPage() {
  const { data: reports, isLoading } = useReports();
  const { data: records } = useExecRecords();

  const [genOpen, setGenOpen] = useState(false);
  const [recordId, setRecordId] = useState<number>(0);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");

  const [detailOpen, setDetailOpen] = useState(false);
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);

  // Allure 报告生成结果（含可访问 HTML 链接 / 降级说明）
  const [allureResult, setAllureResult] = useState<{
    info: AllureInfo;
    message: string;
  } | null>(null);

  async function handleGenerateAllure() {
    if (!recordId) return;
    setSaving(true);
    setErr("");
    try {
      const res = await generateAllure(recordId);
      const msg =
        res.allure?.html_generated
          ? "Allure HTML 报告已生成"
          : "Allure 结果已生成（未安装 allure CLI/Java，仅产出 results）";
      setAllureResult({ info: res.allure, message: msg });
      setGenOpen(false);
      setRecordId(0);
    } catch (e) {
      setErr((e as { detail?: string })?.detail ?? "生成 Allure 失败");
    } finally {
      setSaving(false);
    }
  }

  function allureUrl(r: ReportItem): string | null {
    // report_path 由后端落库为 html_url（/allure-reports/record-N/html/index.html）
    // 或降级时的 results_dir（本地文件路径，前端不可访问）。
    if (r.report_type !== "allure" || !r.report_path) return null;
    return r.report_path.startsWith("/allure-reports/") ? r.report_path : null;
  }

  async function handleGenerate() {
    if (!recordId) return;
    setSaving(true);
    setErr("");
    try {
      await generateReport(recordId);
      setGenOpen(false);
      setRecordId(0);
    } catch (e) {
      setErr((e as { detail?: string })?.detail ?? "生成失败");
    } finally {
      setSaving(false);
    }
  }

  async function openDetail(id: number) {
    try {
      const res = await getReportDetail(id);
      setDetail(res.data.summary);
      setDetailOpen(true);
    } catch {
      setErr("获取报告详情失败");
    }
  }

  const columns: Column<ReportItem>[] = [
    {
      key: "name",
      title: "报告名称",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <FileBarChart className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="font-medium text-foreground">{r.name ?? `报告 #${r.id}`}</span>
        </div>
      ),
    },
    {
      key: "status",
      title: "状态",
      render: (r) => <StatusBadge status={r.status ?? "—"} />,
    },
    {
      key: "pass_rate",
      title: "通过率",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <div className="h-1 w-16 overflow-hidden rounded-full bg-muted">
            <div
              className={
                r.pass_rate >= 90
                  ? "h-full rounded-full bg-success"
                  : r.pass_rate >= 60
                  ? "h-full rounded-full bg-warning"
                  : "h-full rounded-full bg-destructive"
              }
              style={{ width: `${r.pass_rate}%` }}
            />
          </div>
          <span className="tnum text-small font-medium text-foreground">{r.pass_rate}%</span>
        </div>
      ),
    },
    {
      key: "counts",
      title: "用例数",
      render: (r) => (
        <span className="tnum text-small">
          <span className="text-success">{r.passed}</span>
          <span className="text-muted-foreground"> / </span>
          <span className="text-destructive">{r.failed}</span>
          <span className="text-muted-foreground"> / </span>
          <span className="text-muted-foreground">{r.total}</span>
        </span>
      ),
    },
    {
      key: "duration_ms",
      title: "耗时",
      render: (r) => <span className="tnum text-small text-muted-foreground">{(r.duration_ms / 1000).toFixed(2)}s</span>,
    },
    {
      key: "created_at",
      title: "生成时间",
      render: (r) => (
        <span className="text-caption text-muted-foreground">
          {r.created_at ? new Date(r.created_at).toLocaleString("zh-CN") : "—"}
        </span>
      ),
    },
    {
      key: "actions",
      title: "操作",
      render: (r) => (
        <div className="flex items-center gap-3">
          {allureUrl(r) && (
            <a
              href={allureUrl(r) ?? "#"}
              target="_blank"
              rel="noreferrer"
              title="打开 Allure 报告"
              className="text-muted-foreground transition-colors hover:text-foreground"
            >
              <ExternalLink className="h-4 w-4" />
            </a>
          )}
          <button
            onClick={() => openDetail(r.id)}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="查看详情"
          >
            <Eye className="h-4 w-4" />
          </button>
          <button
            onClick={async () => {
              if (confirm("删除该报告？")) await deleteReport(r.id);
            }}
            className="text-muted-foreground transition-colors hover:text-destructive"
            aria-label="删除"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      ),
    },
  ];

  const failedCases = (detail?.failed_cases as FailedCase[] | undefined) ?? [];

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="报告管理"
        description="基于执行记录生成测试报告，查看通过率与失败用例明细"
        actions={
          <Button
            onClick={() => {
              setErr("");
              setGenOpen(true);
            }}
          >
            <Plus className="h-4 w-4" />
            生成报告
          </Button>
        }
      />

      {err && (
        <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
          {err}
        </div>
      )}

      {isLoading ? (
        <div className="py-16 text-center text-small text-muted-foreground">加载中…</div>
      ) : !reports || reports.length === 0 ? (
        <EmptyState title="暂无报告，先执行测试后点击右上角生成" />
      ) : (
        <Table columns={columns} data={reports} />
      )}

      {/* 生成报告弹窗 */}
      <Modal
        open={genOpen}
        onClose={() => setGenOpen(false)}
        title="生成测试报告"
        footer={
          <>
            <Button variant="default" onClick={() => setGenOpen(false)}>
              取消
            </Button>
            <Button onClick={handleGenerate} disabled={saving || !recordId}>
              {saving ? "生成中…" : "生成摘要"}
            </Button>
            <Button onClick={handleGenerateAllure} disabled={saving || !recordId}>
              {saving ? "生成中…" : "生成 Allure"}
            </Button>
          </>
        }
      >
        <label className="mb-1.5 block text-small text-muted-foreground">选择执行记录</label>
        <Select
          className="w-full"
          value={String(recordId || "")}
          onChange={(e) => setRecordId(Number(e.target.value))}
        >
          <option value="">请选择…</option>
          {(records ?? []).map((r) => (
            <option key={r.id} value={r.id}>
              #{r.id} {r.name}（{r.passed}/{r.total} 通过）
            </option>
          ))}
        </Select>
      </Modal>

      {/* 报告详情弹窗 */}
      <Modal
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
        title="报告详情"
        width="max-w-2xl"
        footer={
          <Button variant="default" onClick={() => setDetailOpen(false)}>
            关闭
          </Button>
        }
      >
        {detail && (
          <div className="space-y-5">
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              {[
                { label: "总用例", value: detail.total, cls: "text-foreground" },
                { label: "通过", value: detail.passed, cls: "text-success" },
                { label: "失败", value: detail.failed, cls: "text-destructive" },
                { label: "通过率", value: `${detail.pass_rate}%`, cls: "text-accent" },
              ].map((s) => (
                <Card key={s.label} className="p-4">
                  <div className={`text-h2 tnum font-semibold ${s.cls}`}>{String(s.value)}</div>
                  <div className="mt-1 text-caption text-muted-foreground">{s.label}</div>
                </Card>
              ))}
            </div>

            <div className="grid grid-cols-1 gap-3 rounded-lg bg-muted/50 p-4 text-body sm:grid-cols-3">
              <div>
                <span className="text-muted-foreground">总耗时 </span>
                <span className="tnum font-medium text-foreground">
                  {((detail.duration_ms as number) / 1000).toFixed(2)}s
                </span>
              </div>
              <div>
                <span className="text-muted-foreground">平均用例 </span>
                <span className="tnum font-medium text-foreground">{String(detail.avg_case_ms)}ms</span>
              </div>
              <div>
                <span className="text-muted-foreground">最慢用例 </span>
                <span className="tnum font-medium text-foreground">{String(detail.max_case_ms)}ms</span>
              </div>
            </div>

            {failedCases.length > 0 && (
              <div>
                <h4 className="mb-2 text-body font-medium text-foreground">
                  失败用例（{failedCases.length}）
                </h4>
                <div className="max-h-64 space-y-2 overflow-y-auto">
                  {failedCases.map((c, i) => (
                    <div
                      key={i}
                      className="rounded-lg border border-destructive/20 bg-destructive/5 px-3 py-2"
                    >
                      <div className="flex items-center gap-2">
                        <StatusBadge status={c.status ?? "failed"} />
                        <span className="text-body font-medium text-foreground">
                          {c.name ?? `用例 #${c.case_id}`}
                        </span>
                      </div>
                      {c.error && (
                        <p className="mt-1.5 font-mono text-small text-destructive">{c.error}</p>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </Modal>

      {/* Allure 生成结果 */}
      <Modal
        open={!!allureResult}
        onClose={() => setAllureResult(null)}
        title="Allure 报告"
        footer={<Button variant="default" onClick={() => setAllureResult(null)}>关闭</Button>}
      >
        {allureResult && (
          <div className="space-y-4">
            <div className="flex items-start gap-2.5">
              {allureResult.info.html_generated ? (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" />
              ) : (
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
              )}
              <div className="space-y-1">
                <div className="text-body text-foreground">{allureResult.message}</div>
                {!allureResult.info.html_generated && (
                  <div className="text-small text-muted-foreground">
                    {allureResult.info.html_reason ?? "未检测到 allure CLI / Java 运行环境"}
                    ；已写出 allure-results JSON（{allureResult.info.result_count ?? 0}
                    条），安装 allure CLI 后再次生成即可查看 HTML 报告。
                  </div>
                )}
              </div>
            </div>
            {allureResult.info.html_generated && allureResult.info.html_url && (
              <a
                href={allureResult.info.html_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1.5 rounded-md border border-border px-3 py-2 text-body text-foreground transition-colors hover:bg-muted/50"
              >
                <ExternalLink className="h-4 w-4" /> 打开 Allure 报告
              </a>
            )}
          </div>
        )}
      </Modal>
    </div>
  );
}
