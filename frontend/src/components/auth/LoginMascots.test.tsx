import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { LoginMascots, type MascotMood } from "./LoginMascots";

const html = (mood: MascotMood) =>
  renderToStaticMarkup(createElement(LoginMascots, { mood }));

const MOODS: MascotMood[] = ["idle", "typing", "password", "peek", "success", "error"];

describe("LoginMascots", () => {
  it("六种情绪都输出对应的 data-mood、role 与 aria-label", () => {
    for (const mood of MOODS) {
      const out = html(mood);
      expect(out, `${mood} 缺 data-mood`).toContain(`data-mood="${mood}"`);
      expect(out, `${mood} 缺 role="img"`).toContain('role="img"');
      expect(out, `${mood} 缺 aria-label`).toMatch(/aria-label="[^"]+"/);
    }
  });

  it("恰好两只小动物，且六种情绪的文案互不相同", () => {
    expect(html("idle").match(/class="mascot mascot--/g)).toHaveLength(2);
    const labels = new Set(
      MOODS.map((m) => html(m).match(/aria-label="([^"]+)"/)?.[1] ?? "")
    );
    expect(labels.size).toBe(6);
  });

  it("不使用 emoji 作为图标", () => {
    const out = html("success");
    expect(out).not.toMatch(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u);
  });
});
