"use client";

/**
 * 新增/编辑线程组弹框（性能测试）：加压模式（简单/阶梯）、接口引用与权重、
 * 目标 RPS、参数化数据集、SLA 无此面板——本组件是**受控视图**：表单状态由父层
 * 持有（form/setForm），保存走 onSave，父层负责 create/update 与列表刷新。
 * apis/datasets/maxUsers/maxDuration/rampSec 是父层算好的数据与限额。
 */
import type { Dispatch, SetStateAction } from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button, Field, Input, Modal, Segmented, Select, Slider } from "@/components/ui";

export interface GroupFormValue {
  name: string;
  users: number;
  spawn_rate: number;
  duration_sec: number;
  api_ids: number[];
  // 接口权重（api_id → weight），没填的默认 1；全部为 1 时后端存旧形状
  api_weights: Record<number, number>;
  // 目标 RPS：空串 = 不限速全速压
  rps: string;
  param_dataset_id: number | null;
  // SLA 门限：空串 = 不设该门槛（传 null 给后端）
  sla_tps: string;
  sla_p95_ms: string;
  sla_error_rate: string;
  pre_mode: "on_start" | "per_request";
  mode: "simple" | "stepping";
  stages: { users: string; ramp_sec: string; hold_sec: string }[];
  preset: { start: string; step: string; ramp: string; hold: string; steps: string; tailHold: string };
}

export interface GroupFormModalProps {
  open: boolean;
  editing: boolean;
  form: GroupFormValue;
  setForm: Dispatch<SetStateAction<GroupFormValue>>;
  errors: { name?: string; apis?: string };
  apis: Array<{ id: number; name: string; method: string; path: string }> | undefined;
  datasets: Array<{ id: number; name: string; source: string; column_names: string[]; row_count: number }> | undefined;
  maxUsers: number;
  maxDuration: number;
  rampSec: number;
  onClose: () => void;
  onSave: () => void;
}

export function GroupFormModal({
  open,
  editing,
  form,
  setForm,
  errors,
  apis,
  datasets,
  maxUsers,
  maxDuration,
  rampSec,
  onClose,
  onSave,
}: GroupFormModalProps) {
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={editing ? "编辑线程组" : "新增线程组"}
      width="max-w-2xl"
      footer={
        <>
          <Button variant="default" onClick={onClose}>
            取消
          </Button>
          <Button onClick={onSave}>保存</Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="线程组名称" required error={errors.name}>
          <Input
            className="w-full"
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="如：基准压测"
          />
        </Field>
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">加压模式</label>
            <Segmented
              value={form.mode}
              onChange={(v) => setForm({ ...form, mode: v })}
              options={[
                { value: "simple", label: "简单模式" },
                { value: "stepping", label: "阶梯模式（JMeter 风格）" },
              ]}
            />
          </div>

          {form.mode === "simple" ? (
            <>
              <Slider
                label={maxUsers ? `并发数（≤${maxUsers}）` : "并发数（无限制）"}
                min={1}
                max={maxUsers || 10000}
                step={1}
                value={form.users}
                onChange={(users) =>
                  setForm({
                    ...form,
                    users,
                    spawn_rate: Math.max(1, Math.min(form.spawn_rate, users)),
                  })
                }
                suffix=" 并发"
              />
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">每秒启动</label>
                  <Input
                    type="number"
                    min={1}
                    max={form.users}
                    className="w-full"
                    value={form.spawn_rate}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        spawn_rate: Math.max(1, Math.min(Number(e.target.value) || 1, form.users)),
                      })
                    }
                  />
                </div>
                <Slider
                  label={maxDuration ? `持续时间（≤${maxDuration}s）` : "持续时间（无限制）"}
                  min={5}
                  max={maxDuration || 3600}
                  step={5}
                  value={form.duration_sec}
                  onChange={(duration_sec) => setForm({ ...form, duration_sec })}
                  suffix="s"
                />
              </div>
            </>
          ) : (
            <>
              <div className="rounded-lg border border-border p-3">
                <label className="mb-2 block text-small font-medium text-foreground">
                  阶梯预设（JMeter Stepping Thread Group 心智，一键生成阶段表）
                </label>
                <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
                  {([
                    ["start", "初始并发"],
                    ["step", "每阶增加"],
                    ["ramp", "爬坡秒"],
                    ["hold", "阶持住秒"],
                    ["steps", "阶数"],
                    ["tailHold", "结尾保持"],
                  ] as const).map(([key, label]) => (
                    <div key={key}>
                      <span className="mb-1 block text-caption text-muted-foreground">{label}</span>
                      <Input
                        type="number"
                        min={0}
                        className="w-full"
                        value={form.preset[key]}
                        onChange={(e) =>
                          setForm({
                            ...form,
                            preset: { ...form.preset, [key]: e.target.value },
                          })
                        }
                      />
                    </div>
                  ))}
                </div>
                <Button
                  size="sm"
                  variant="default"
                  className="mt-2"
                  onClick={() => {
                    const start = Math.max(0, Number(form.preset.start) || 0);
                    const step = Math.max(0, Number(form.preset.step) || 0);
                    const ramp = Math.max(0, Number(form.preset.ramp) || 0);
                    const hold = Math.max(0, Number(form.preset.hold) || 0);
                    const steps = Math.max(1, Number(form.preset.steps) || 1);
                    const tail = Math.max(0, Number(form.preset.tailHold) || 0);
                    const rows: { users: string; ramp_sec: string; hold_sec: string }[] = [];
                    for (let i = 0; i < steps; i++) {
                      rows.push({
                        users: String(start + step * i),
                        ramp_sec: String(i === 0 ? 0 : ramp),
                        hold_sec: String(i === steps - 1 ? hold + tail : hold),
                      });
                    }
                    setForm({ ...form, stages: rows });
                  }}
                >
                  生成阶段表
                </Button>
              </div>

              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <label className="text-small text-muted-foreground">
                    阶段表（累计并发：阶段 i 从上一阶段的值爬到目标值，再持住）
                  </label>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      setForm({
                        ...form,
                        stages: [...form.stages, { users: "10", ramp_sec: "0", hold_sec: "30" }],
                      })
                    }
                  >
                    <Plus className="h-3.5 w-3.5" /> 加一段
                  </Button>
                </div>
                <div className="space-y-1.5">
                  {form.stages.length === 0 && (
                    <p className="text-caption text-muted-foreground">
                      还没有阶段：用上方预设生成，或手动「加一段」。
                    </p>
                  )}
                  {form.stages.map((s, i) => (
                    <div key={i} className="flex items-center gap-2">
                      <span className="w-8 shrink-0 text-caption text-muted-foreground tnum">{i + 1}.</span>
                      <Input
                        type="number"
                        min={0}
                        className="w-24"
                        value={s.users}
                        onChange={(e) => {
                          const stages = [...form.stages];
                          stages[i] = { ...stages[i], users: e.target.value };
                          setForm({ ...form, stages });
                        }}
                        title="目标并发（累计）"
                      />
                      <Input
                        type="number"
                        min={0}
                        className="w-24"
                        value={s.ramp_sec}
                        onChange={(e) => {
                          const stages = [...form.stages];
                          stages[i] = { ...stages[i], ramp_sec: e.target.value };
                          setForm({ ...form, stages });
                        }}
                        title="爬坡秒数"
                      />
                      <span className="text-caption text-muted-foreground">s 爬坡</span>
                      <Input
                        type="number"
                        min={0}
                        className="w-24"
                        value={s.hold_sec}
                        onChange={(e) => {
                          const stages = [...form.stages];
                          stages[i] = { ...stages[i], hold_sec: e.target.value };
                          setForm({ ...form, stages });
                        }}
                        title="持住秒数"
                      />
                      <span className="text-caption text-muted-foreground">s 持住</span>
                      <button
                        className="ml-auto text-muted-foreground hover:text-destructive"
                        onClick={() =>
                          setForm({
                            ...form,
                            stages: form.stages.filter((_, j) => j !== i),
                          })
                        }
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
                {form.stages.length > 0 && (
                  <p className="mt-2 text-caption text-muted-foreground tnum">
                    总时长 ≈{" "}
                    {form.stages.reduce(
                      (acc, s) => acc + (Number(s.ramp_sec) || 0) + (Number(s.hold_sec) || 0),
                      0
                    )}
                    s · 峰值并发{" "}
                    {Math.max(0, ...form.stages.map((s) => Number(s.users) || 0))}
                  </p>
                )}
              </div>
            </>
          )}

          {form.mode === "simple" && rampSec > form.duration_sec && (
            <p className="text-caption text-warning">
              按每秒启动 {form.spawn_rate} 算，加压到 {form.users} 并发需要 {rampSec}s，
              比持续时间 {form.duration_sec}s 还长——这次压不到满并发。
            </p>
          )}
        </div>
        <div>
          <label className="mb-1.5 flex items-baseline justify-between text-small text-muted-foreground">
            <span>引用接口（已选 {form.api_ids.length}）</span>
            <span className="text-caption">权重 = 流量占比，默认 1（等分轮转）</span>
          </label>
          {errors.apis && (
            <p role="alert" className="mb-1.5 text-caption text-destructive">
              {errors.apis}
            </p>
          )}
          <div className="max-h-56 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
            {!apis || apis.length === 0 ? (
              <div className="py-6 text-center text-small text-muted-foreground">该项目暂无接口</div>
            ) : (
              apis.map((a) => (
                <div
                  key={a.id}
                  className="flex items-center gap-2.5 rounded px-2 py-1.5 transition-colors hover:bg-muted/50"
                >
                  {/* label 包住勾选区：点文本即勾选（UI 门禁靠这个交互）；
                      权重输入放 label 外，避免"点权重输入框反而翻转勾选" */}
                  <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5">
                    <input
                      type="checkbox"
                      checked={form.api_ids.includes(a.id)}
                      onChange={() =>
                        setForm((f) => ({
                          ...f,
                          api_ids: f.api_ids.includes(a.id)
                            ? f.api_ids.filter((x) => x !== a.id)
                            : [...f.api_ids, a.id],
                        }))
                      }
                      className="accent-foreground"
                    />
                    <span className="w-12 shrink-0 font-mono text-small font-semibold text-muted-foreground">{a.method}</span>
                    <span className="flex-1 truncate text-body text-foreground">{a.name}</span>
                    <span className="hidden truncate font-mono text-caption text-muted-foreground sm:block">{a.path}</span>
                  </label>
                  {form.api_ids.includes(a.id) && (
                    <input
                      data-ui-control="field"
                      type="number"
                      min={1}
                      value={form.api_weights[a.id] ?? 1}
                      onChange={(e) =>
                        setForm((f) => ({
                          ...f,
                          api_weights: {
                            ...f.api_weights,
                            [a.id]: Math.max(1, Number(e.target.value) || 1),
                          },
                        }))
                      }
                      title="权重（流量占比）"
                      className="w-14 shrink-0 rounded-md border border-border bg-background px-2 py-1 text-right text-small tnum"
                    />
                  )}
                </div>
              ))
            )}
          </div>
        </div>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              目标 RPS（留空 = 不限速全速压）
            </label>
            <Input
              type="number"
              min={1}
              className="w-full"
              value={form.rps}
              onChange={(e) => setForm({ ...form, rps: e.target.value })}
              placeholder="如 50（均摊到每个并发用户）"
            />
            <p className="mt-1 text-caption text-muted-foreground">
              吞吐量模式：按目标速率压，而不是尽快压。
            </p>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">参数化数据集（可选）</label>
            <Select
              value={form.param_dataset_id ?? ""}
              onChange={(e) =>
                setForm({
                  ...form,
                  param_dataset_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">不使用</option>
              {datasets?.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}（{d.column_names.length} 列 · {d.source === "sql" ? "SQL 取数" : `${d.row_count} 行`}）
                </option>
              ))}
            </Select>
            <p className="mt-1 text-caption text-muted-foreground">
              一个虚拟用户绑定一行（用户即账号），列名即 {'${变量}'}。
            </p>
          </div>
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">
            前置条件执行时机
          </label>
          <Select
            value={form.pre_mode}
            onChange={(e) =>
              setForm({
                ...form,
                pre_mode: e.target.value === "per_request" ? "per_request" : "on_start",
              })
            }
          >
            <option value="on_start">每个虚拟用户一次（默认，吞吐最高）</option>
            <option value="per_request">每次请求一次（验证码等一次性凭据）</option>
          </Select>
          {form.pre_mode === "per_request" ? (
            <p className="mt-1 text-caption text-warning">
              每次请求都会重跑接口的前置脚本。验证码、nonce、一次性 token 必须选它——
              否则第二个请求起就在拿已被消费的凭据打，服务端只回业务错误码而 HTTP 仍是 200。
              代价：吞吐会降一个量级，此时 TPS 天花板是压测机的前置处理能力，不是被测系统的能力。
            </p>
          ) : (
            <p className="mt-1 text-caption text-muted-foreground">
              前置只在每个虚拟用户开跑前跑一次，之后整场复用结果。适合 token 这类可复用凭据。
            </p>
          )}
        </div>
      </div>
    </Modal>
  );
}
