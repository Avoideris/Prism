"use client";

/**
 * AI 协同项目空间：一个目标下聚合多个多专家任务。
 * 上半区 ProjectBoard（项目 + 任务进度，任务可沉淀模板），下半区 FlowTemplates（模板复用发起）。
 */
import { useState } from "react";
import { PageHeader } from "@/components/ui";
import { ProjectBoard } from "@/components/ai/ProjectBoard";
import { FlowTemplates } from "@/components/ai/FlowTemplates";

export default function AiProjectsPage() {
  // 沉淀成功后用递增数字当 key 让模板卡片重挂，保证新模板立刻可见。
  const [flowHint, setFlowHint] = useState(0);

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="03 / AI"
        title="协同项目"
        description="把多个多专家任务归到同一目标下跟踪进度，沉淀可复用的流程模板"
      />
      <ProjectBoard
        onFlowSaved={() => setFlowHint((n) => n + 1)}
      />
      <FlowTemplates refreshHint={flowHint} />
    </div>
  );
}
