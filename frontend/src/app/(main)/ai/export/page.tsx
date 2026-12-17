"use client";

/**
 * 隐藏的导出格式页：`/ai/export?session=&skill=&message=`。
 *
 * 不进侧栏。缺 session/skill 就请用户回对话。确认时把 message_id 钉给 export-reply。
 */
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { CheckCircle2, FileDown, Loader2 } from "lucide-react";
import { PageHeader, Button, EmptyState } from "@/components/ui";
import { ExportFormatWorkbench } from "@/components/chat/ExportFormatWorkbench";
import { useDeepLinkParam } from "@/lib/deepLink";
import { apiError } from "@/lib/toast";
import {
  exportSkillReply,
  useExportDefaultFormats,
  useSkills,
} from "@/lib/hooks";

function parsePositiveInt(raw: string | null): number | null {
  if (raw == null) return null;
  const n = Number(raw);
  return Number.isInteger(n) && n > 0 ? n : null;
}

export default function AiExportPage() {
  const router = useRouter();
  const sessionRaw = useDeepLinkParam("session");
  const skillRaw = useDeepLinkParam("skill");
  const messageRaw = useDeepLinkParam("message");
  const [paramsReady, setParamsReady] = useState(false);
  useEffect(() => {
    setParamsReady(true);
  }, []);

  const sessionId = parsePositiveInt(sessionRaw);
  const skillId = parsePositiveInt(skillRaw);
  const messageId = parsePositiveInt(messageRaw);

  const { data: skills, isLoading: skillsLoading } = useSkills();
  const { data: exportDefault } = useExportDefaultFormats();
  const skill = skills?.find((s) => s.id === skillId);

  const [formats, setFormats] = useState<string[]>([]);
  const [formatsReady, setFormatsReady] = useState(false);
  const [template, setTemplate] = useState<"standard" | "compact">("standard");
  const [exporting, setExporting] = useState(false);
  const [done, setDone] = useState<{ message: string; errors: string[] } | null>(null);

  useEffect(() => {
    if (!skill) return;
    const supported = skill.export_formats ?? [];
    const defaults = exportDefault?.formats ?? [];
    const pre = defaults.filter((f) => supported.includes(f));
    setFormats(pre.length ? pre : supported);
    setFormatsReady(true);
  }, [skill, exportDefault]);

  if (!paramsReady) {
    return (
      <div className="flex items-center justify-center py-20 text-muted-foreground">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中…
      </div>
    );
  }

  if (sessionId == null || skillId == null) {
    return (
      <EmptyState
        title="缺少导出参数。请从对话里打开导出。"
        action={
          <Button variant="default" onClick={() => router.push("/ai/chat")}>
            返回对话
          </Button>
        }
      />
    );
  }

  if (skillsLoading && !skill) {
    return (
      <div className="flex items-center justify-center py-20 text-muted-foreground">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载技能…
      </div>
    );
  }

  if (!skill) {
    return (
      <EmptyState
        title="技能不存在或无权访问。请从对话里重新打开导出。"
        action={
          <Button variant="default" onClick={() => router.push("/ai/chat")}>
            返回对话
          </Button>
        }
      />
    );
  }

  const backToChat = `/ai/chat?session=${sessionId}`;
  const confirmedSkillId = skillId;
  const confirmedSessionId = sessionId;

  async function handleConfirm() {
    setExporting(true);
    try {
      const res = await exportSkillReply(confirmedSkillId, confirmedSessionId, formats, messageId, template);
      setDone({ message: res.message, errors: res.data.errors });
    } catch (e) {
      apiError(e, "导出失败");
    } finally {
      setExporting(false);
    }
  }

  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader
        title="导出产物"
        description={`技能「${skill.name}」· 确认后存入 Skills 产物库`}
        actions={
          <Button variant="default" onClick={() => router.push(backToChat)}>
            返回对话
          </Button>
        }
      />

      {done ? (
        <div className="rounded-lg border border-border bg-background p-6">
          <div className="flex items-center gap-2 text-foreground">
            <CheckCircle2 className="h-5 w-5 text-foreground" />
            <span className="font-medium">{done.message}</span>
          </div>
          {done.errors.length > 0 && (
            <p className="mt-2 text-small text-warning">{done.errors.join("；")}</p>
          )}
          <div className="mt-4 flex gap-2">
            <Button variant="default" onClick={() => router.push(backToChat)}>
              返回对话
            </Button>
            <Button onClick={() => router.push("/ai/skills-artifacts")}>查看产物库</Button>
          </div>
        </div>
      ) : (
        <div className="flex min-h-0 flex-col overflow-hidden rounded-lg border border-border bg-background">
          <div className="flex items-center gap-2 border-b border-border px-5 py-3">
            <FileDown className="h-5 w-5 text-foreground" />
            <span className="font-medium text-foreground">选择格式并预览</span>
            <span className="text-caption text-muted-foreground">
              预览为试转换结果，确认导出后按同样内容生成文件
            </span>
          </div>
          {formatsReady && (
            <ExportFormatWorkbench
              skillId={skillId}
              sessionId={sessionId}
              messageId={messageId}
              formats={formats}
              onFormatsChange={setFormats}
              template={template}
              onTemplateChange={setTemplate}
            />
          )}
          <div className="flex items-center justify-end gap-2 border-t border-border px-5 py-3">
            <Button variant="default" onClick={() => router.push(backToChat)}>
              不导出了
            </Button>
            <Button disabled={exporting || formats.length === 0} onClick={handleConfirm}>
              {exporting ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <CheckCircle2 className="h-4 w-4" />
              )}
              确认导出
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
