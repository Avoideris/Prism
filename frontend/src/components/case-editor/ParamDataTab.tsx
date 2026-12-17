"use client";

import { Database, ExternalLink, Table2 } from "lucide-react";
import Link from "next/link";
import { Button, Card, Select } from "@/components/ui";
import { useParamDataset, useParamDatasets, PARAM_MAX_ROWS } from "@/lib/hooks";
import type { CaseDraft } from "./types";

/**
 * 参数化数据（§3.7）——把用例显式绑定到一个数据集，并勾选要跑的行。
 *
 * 绑定后一行数据 = 一个 pytest 测试项（`pytest.param` + 原生 id），行级开关直接
 * 编译成 mark：不启用 → `mark.skip`，预期失败 → `mark.xfail(strict=False)`。
 *
 * 不绑定则退回隐式兜底：用例里出现 `${某个 param 变量名}` 时仍会被那份数据驱动，
 * 老项目的行为不变。
 */
export function ParamDataTab({
  draft,
  onChange,
  projectId,
}: {
  draft: CaseDraft;
  onChange: (patch: Partial<CaseDraft>) => void;
  projectId: number;
}) {
  const { data: datasets } = useParamDatasets(projectId);
  const { data: dataset } = useParamDataset(draft.param_dataset_id);

  const bound = draft.param_dataset_id !== null;
  const isSql = (dataset?.source ?? "manual") === "sql";
  const rows = dataset?.rows ?? [];
  const picked = draft.param_row_ids;
  // 空勾选 = 全部行（与后端 param_data.pick_rows 的口径一致）
  const effectiveRows = picked.length === 0 ? rows : rows.filter((r) => r.id !== null && picked.includes(r.id));
  const limit = Math.min(dataset?.max_rows ?? PARAM_MAX_ROWS, PARAM_MAX_ROWS);
  const willRun = Math.min(effectiveRows.length, limit);

  function bindDataset(value: string) {
    const id = value ? Number(value) : null;
    // 换绑必须清空行勾选：行 id 是数据集内部编号，跨集复用会指到别的行
    onChange({ param_dataset_id: id, param_row_ids: [] });
  }

  function toggleRow(rowId: number) {
    // 从「全选（空数组）」点掉一行时，要先把全部行铺开再去掉这一行，
    // 否则会变成"只勾了这一行"，与用户的意图正好相反。
    const base =
      picked.length === 0
        ? rows.map((r) => r.id).filter((id): id is number => id !== null)
        : picked;
    const next = base.includes(rowId) ? base.filter((id) => id !== rowId) : [...base, rowId];
    onChange({ param_row_ids: next.length === rows.length ? [] : next });
  }

  return (
    <div className="space-y-4">
      {/* 绑定 */}
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-3">
          <span className="shrink-0 text-small text-muted-foreground">参数化数据集</span>
          <Select
            className="w-64"
            value={String(draft.param_dataset_id ?? "")}
            onChange={(e) => bindDataset(e.target.value)}
          >
            <option value="">{"不绑定（走 ${} 隐式匹配）"}</option>
            {(datasets ?? []).map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}（{d.column_names.length} 列 ·{" "}
                {d.source === "sql" ? "SQL 取数" : `${d.row_count} 行`}）
              </option>
            ))}
          </Select>
          <Link href="/project/data" className="shrink-0">
            <Button variant="ghost" size="sm">
              <ExternalLink className="h-3.5 w-3.5" />
              去数据管理维护
            </Button>
          </Link>
        </div>

        {!bound ? (
          <p className="text-small text-faint-foreground">
            未绑定。用例里写 <code className="font-mono">{"${变量名}"}</code>{" "}
            且数据管理里存在同名参数化变量时，执行仍会按行展开（隐式兜底）；
            绑定数据集则改走显式路径，能勾选行、能标注不启用与预期失败。
          </p>
        ) : (
          <div className="flex flex-wrap items-center gap-2 text-small">
            {isSql ? (
              <Database className="h-4 w-4 text-foreground" />
            ) : (
              <Table2 className="h-4 w-4 text-muted-foreground" />
            )}
            <span className="text-foreground">
              本用例将展开 <b className="tnum">{isSql ? "取数行数" : willRun}</b> 个 pytest 测试项
            </span>
            {dataset && dataset.columns.length > 0 && (
              <span className="text-muted-foreground">
                · 可引用：
                {dataset.columns.map((c) => (
                  <code key={c.name} className="ml-1 font-mono text-foreground">
                    {"${" + c.name + "}"}
                  </code>
                ))}
              </span>
            )}
          </div>
        )}
      </Card>

      {/* 行勾选 */}
      {bound && isSql && (
        <Card className="p-4">
          <p className="text-small text-muted-foreground">
            <b className="text-foreground">SQL 取数</b>{" "}
            的数据行在每次执行时才从被测库现取，因此无法预先勾选——本用例会跑取到的全部行
            （上限 {limit} 行）。行的「不启用 / 预期失败」也不适用于 SQL 来源。
          </p>
        </Card>
      )}

      {bound && !isSql && (
        <Card className="space-y-3 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-small font-medium text-foreground">
              数据行 · 勾选要跑的行（不勾 = 全部 {rows.length} 行）
            </span>
            <div className="flex items-center gap-1.5">
              <Button variant="ghost" size="sm" onClick={() => onChange({ param_row_ids: [] })}>
                全选
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() =>
                  onChange({
                    param_row_ids: rows
                      .filter((r) => r.enabled)
                      .map((r) => r.id)
                      .filter((id): id is number => id !== null),
                  })
                }
                disabled={rows.length === 0}
              >
                只选已启用
              </Button>
            </div>
          </div>

          {rows.length === 0 ? (
            <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
              该数据集还没有数据行。绑定了空数据集的用例执行时会整体记为跳过（并写明原因），
              不会当成普通用例跑一次——请先去数据管理补行。
            </p>
          ) : (
            <div className="scrollbar-hover max-h-80 overflow-auto rounded-lg border border-border">
              <table className="w-full text-small">
                <thead>
                  <tr className="border-b border-border bg-muted/60 text-left">
                    <th className="w-10 px-2 py-2" />
                    <th className="w-10 px-2 py-2 text-center">#</th>
                    {(dataset?.columns ?? []).map((c) => (
                      <th key={c.name} className="px-3 py-2 font-mono font-medium">
                        {c.name}
                      </th>
                    ))}
                    <th className="px-3 py-2">备注 / 行标签</th>
                    <th className="w-28 px-3 py-2">标记</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row, i) => {
                    const checked = picked.length === 0 || (row.id !== null && picked.includes(row.id));
                    return (
                      <tr
                        key={row.id ?? i}
                        className="border-b border-border last:border-0 hover:bg-muted/40"
                      >
                        <td className="px-2 py-1.5">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => row.id !== null && toggleRow(row.id)}
                            aria-label={`选择第 ${i + 1} 行`}
                            className="h-3.5 w-3.5 accent-[var(--primary)]"
                          />
                        </td>
                        <td className="px-2 py-1.5 text-center text-caption text-faint-foreground">
                          {i + 1}
                        </td>
                        {(dataset?.columns ?? []).map((c) => (
                          <td key={c.name} className="px-3 py-1.5 font-mono text-muted-foreground">
                            {row.values?.[c.name] || "—"}
                          </td>
                        ))}
                        <td className="px-3 py-1.5 text-muted-foreground">{row.note || "—"}</td>
                        <td className="px-3 py-1.5">
                          <div className="flex flex-wrap gap-1">
                            {!row.enabled && (
                              <span
                                className="inline-flex rounded bg-muted px-1.5 py-0.5 text-caption text-muted-foreground"
                                title="pytest.mark.skip：该行不执行，但仍作为测试项出现在报告里"
                              >
                                未启用
                              </span>
                            )}
                            {row.expect_fail && (
                              <span
                                className="inline-flex rounded bg-warning/15 px-1.5 py-0.5 text-caption text-warning"
                                title="pytest.mark.xfail(strict=False)：该行照常执行，失败不计失败"
                              >
                                预期失败
                              </span>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          <p className="text-caption text-faint-foreground">
            行标签会进 pytest 测试项 id（形如{" "}
            <code className="font-mono">test_atp_case[用例名#{draft.id}-row1]</code>）与执行结果名，
            便于在报告里定位是哪一行数据失败。单次最多驱动 {limit} 行。
          </p>
        </Card>
      )}
    </div>
  );
}
