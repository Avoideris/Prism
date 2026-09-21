/**
 * 对话回合引用（技能 / 知识库）与前端上下文档位。
 *
 * 用户消息 meta.skills / meta.kb 是落库真相；助手气泡没有这两项，
 * 展示时从**上一轮用户消息**解析名称。
 *
 * UI 上下文档位只剩 none / pick。「自动结合」已下线，读到历史 auto 一律当 none。
 */

export type UiContextMode = "none" | "pick";

export function normalizeUiContextMode(mode: unknown): UiContextMode {
  return mode === "pick" ? "pick" : "none";
}

export type TurnRefSkill = { key: string; name: string; description: string | null };
export type TurnRefKb = { id: number; name: string; description: string | null; doc_count: number | null };

export function collectTurnRefs(
  skillNames: string[] | undefined,
  kbIds: number[] | undefined,
  skills: { name: string; description: string | null }[] | undefined,
  kbs: { id: number; name: string; description: string | null; doc_count?: number }[] | undefined,
): { skills: TurnRefSkill[]; kbs: TurnRefKb[] } {
  const skillChips: TurnRefSkill[] = (skillNames ?? []).map((name) => {
    const hit = skills?.find((s) => s.name === name);
    return { key: name, name: hit?.name ?? name, description: hit?.description ?? null };
  });
  const kbChips: TurnRefKb[] = (kbIds ?? []).map((id) => {
    const hit = kbs?.find((k) => k.id === id);
    return {
      id,
      name: hit?.name ?? `知识库 #${id}`,
      description: hit?.description ?? null,
      doc_count: hit?.doc_count ?? null,
    };
  });
  return { skills: skillChips, kbs: kbChips };
}
