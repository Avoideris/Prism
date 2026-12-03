import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const source = readFileSync(resolve(__dirname, "SessionSidebar.tsx"), "utf8");

describe("AI 会话侧栏 Daidai 面板", () => {
  it("桌面完整侧栏使用共享实体面板且不启用悬浮位移", () => {
    expect(source).toContain('data-surface="panel" className="hidden flex-1 flex-col rounded-lg border border-border bg-card lg:flex"');
    const desktopSidebar = source.slice(source.indexOf('{/* lg+ 完整侧栏 */}'));
    expect(desktopSidebar).not.toContain("data-lift");
  });

  it("保留移动端 chip 导航和会话批量操作", () => {
    expect(source).toContain('useBulkSelection((sessions ?? []).filter(eligible), "ai-chat-sessions")');
    expect(source).toContain("<BulkToolbar selection={bulk}");
    expect(source).toContain('className="flex items-center gap-2 lg:hidden"');
    expect(source).toContain("onClick={() => onOpen(s.id)}");
    expect(source).toContain("onBulkDelete(s.id)");
    expect(source).toContain("onDelete(s.id, e)");
    expect(source).toContain("processingSecondsOf(s, statusNow)");
  });
});
