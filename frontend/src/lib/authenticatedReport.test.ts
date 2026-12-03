import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "./api";
import { fetchAuthenticatedReport, prepareReportSrcDoc, reportRequestPath } from "./authenticatedReport";

vi.mock("./api", () => ({ default: { get: vi.fn() } }));
const mockedGet = vi.mocked(api.get);

beforeEach(() => { mockedGet.mockReset(); });

describe("authenticated report loading", () => {
  it("maps only same-origin HTML report URLs", () => {
    expect(reportRequestPath("/html-reports/record-1/report.html")).toBe(
      "/execution/report-html?path=%2Fhtml-reports%2Frecord-1%2Freport.html",
    );
    expect(() => reportRequestPath("https://outside.test/html-reports/a.html")).toThrow();
    expect(() => reportRequestPath("/allure-reports/index.html")).toThrow();
    expect(() => reportRequestPath("/html-reports/../secret.html")).toThrow();
  });

  it("fetches HTML through the authenticated client", async () => {
    mockedGet.mockResolvedValueOnce("<html><head></head></html>" as never);
    await expect(fetchAuthenticatedReport("/html-reports/record-1/report.html")).resolves.toContain("<html>");
    expect(mockedGet).toHaveBeenCalledWith(
      "/execution/report-html?path=%2Fhtml-reports%2Frecord-1%2Freport.html",
      { responseType: "text" },
    );
  });

  it("sets a report-local base and retains sandbox-only rendering input", () => {
    expect(prepareReportSrcDoc("<html><head></head><body>x</body></html>", "/html-reports/r/report.html"))
      .toContain('<base href="http://localhost/html-reports/r/">');
    expect(prepareReportSrcDoc("<base href='https://bad.test'><p>x</p>", "/html-reports/r/report.html"))
      .not.toContain("bad.test");
  });

  it("keeps pytest-xhtml state inside its preview module", () => {
    const storage = `<script>
const possibleFilters = ['passed'];
const getVisible = () => new URL(window.location.href).searchParams.get('visible');
const setVisible = (value) => {
  const url = new URL(window.location.href);
  url.searchParams.set('visible', value);
  window.history.pushState({}, null, unescape(url.href));
};
const getSortDirection = () => JSON.parse(sessionStorage.getItem('sortAsc')) || false;
const setSortDirection = (value) => sessionStorage.setItem('sortAsc', value);
const getCollapsedIds = () => JSON.parse(sessionStorage.getItem('collapsedIds')) || [];
module.exports = { getVisible, setVisible, getSortDirection, setSortDirection, getCollapsedIds };
</script>`;
    const url = "/html-reports/r/report.html";
    const other = "<script>sessionStorage.getItem('other')</script>";
    const preview = prepareReportSrcDoc(`<div id="data-container" data-jsonblob="{}"></div>${storage}${other}`, url);
    const script = preview.match(/<script>([\s\S]*?)<\/script>/)?.[1] ?? "";
    const testModule = { exports: {} };
    new Function("module", script)(testModule);
    const state = testModule.exports as {
      getVisible(): string | null;
      setVisible(value: string): void;
      getSortDirection(): boolean;
      setSortDirection(value: boolean): void;
      getCollapsedIds(): string[];
    };
    expect(state.getVisible()).toBeNull();
    expect(state.getSortDirection()).toBe(false);
    expect(state.getCollapsedIds()).toEqual([]);
    state.setVisible("passed");
    state.setSortDirection(true);
    expect(state.getVisible()).toBe("passed");
    expect(state.getSortDirection()).toBe(true);
    expect(preview).toContain(other);
    expect(prepareReportSrcDoc(storage, url)).toContain(storage);
  });
});
