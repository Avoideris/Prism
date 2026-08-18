/** Lightweight API editor models and persistence helpers. */

export interface KVRow {
  key: string;
  value: string;
  comment: string;
}

export function parseKV(raw: string | null | undefined): KVRow[] {
  if (!raw || !raw.trim()) return [];
  try {
    const data = JSON.parse(raw);
    if (Array.isArray(data)) {
      return data
        .filter((x) => x && typeof x === "object")
        .map((x) => ({
          key: String(x.key ?? ""),
          value: String(x.value ?? ""),
          comment: String(x.comment ?? ""),
        }));
    }
    if (data && typeof data === "object") {
      return Object.entries(data).map(([key, value]) => ({
        key,
        value: String(value ?? ""),
        comment: "",
      }));
    }
  } catch {
    return [{ key: "", value: raw, comment: "" }];
  }
  return [];
}

export function serializeKV(rows: KVRow[]): string | null {
  if (!rows || rows.length === 0) return null;
  const cleaned = rows
    .map((row) => ({
      key: row.key.trim(),
      value: row.value,
      comment: row.comment.trim(),
    }))
    .filter((row) => row.key !== "" || row.value !== "" || row.comment !== "");
  return cleaned.length ? JSON.stringify(cleaned) : null;
}

export type BodyType = "none" | "json" | "form" | "raw";

export interface BodyModel {
  type: BodyType;
  content: string;
  form: KVRow[];
}

export function parseBody(raw: string | null | undefined): BodyModel {
  if (!raw || !raw.trim()) return { type: "none", content: "", form: [] };
  try {
    const data = JSON.parse(raw);
    if (data && typeof data === "object" && "_t" in data) {
      return {
        type: (data._t as BodyType) ?? "none",
        content: String(data.content ?? ""),
        form: Array.isArray(data.form)
          ? data.form.map((x: Record<string, string>) => ({
              key: String(x.key ?? ""),
              value: String(x.value ?? ""),
              comment: String(x.comment ?? ""),
            }))
          : [],
      };
    }
    return { type: "json", content: raw, form: [] };
  } catch {
    return { type: "raw", content: raw, form: [] };
  }
}

export function serializeBody(body: BodyModel): string | null {
  if (body.type === "none") return null;
  if (body.type === "json") return body.content.trim() ? body.content : null;
  if (body.type === "raw") {
    return body.content.trim() ? JSON.stringify({ _t: "raw", content: body.content }) : null;
  }
  return JSON.stringify({
    _t: "form",
    content: "",
    form: body.form
      .map((row) => ({ key: row.key.trim(), value: row.value, comment: row.comment.trim() }))
      .filter((row) => row.key !== "" || row.value !== ""),
  });
}

export interface Dependency {
  name: string;
  version: string;
}

export interface PreconditionModel {
  pre_language: string;
  pre_script: string;
  pre_dependencies: Dependency[];
}

export function parsePrecondition(raw: {
  pre_language?: string | null;
  pre_script?: string | null;
  pre_dependencies?: string | null;
}): PreconditionModel {
  let dependencies: Dependency[] = [];
  if (raw.pre_dependencies) {
    try {
      const data = JSON.parse(raw.pre_dependencies);
      if (Array.isArray(data)) {
        dependencies = data
          .filter((x) => x && typeof x === "object")
          .map((x) => ({ name: String(x.name ?? ""), version: String(x.version ?? "") }));
      }
    } catch {
      // Keep malformed persisted data editable as an empty dependency list.
    }
  }
  return {
    pre_language: raw.pre_language || "python",
    pre_script: raw.pre_script || "",
    pre_dependencies: dependencies,
  };
}

export function serializePrecondition(model: PreconditionModel) {
  const dependencies = model.pre_dependencies.filter(
    (dependency) => dependency.name.trim() !== "" || dependency.version.trim() !== ""
  );
  return {
    pre_language: model.pre_language,
    pre_script: model.pre_script.trim() ? model.pre_script : null,
    pre_dependencies: dependencies.length ? JSON.stringify(dependencies) : null,
  };
}

export interface ApiEditorForm {
  name: string;
  method: string;
  path: string;
  module_id: string;
}
