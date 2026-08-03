import { getScheme, DEFAULT_MATERIAL, type ColorSchemeKey, type Material } from "./themes";

export const MATERIAL_KEY = "material";
/** 用户是否手动开关过材质。置位后，切色板不再覆盖其材质选择。 */
export const MATERIAL_TOUCHED_KEY = "material-touched";

/**
 * 切换色板时应生效的材质。
 * 用户手动改过材质 → 保持不动；否则跟随目标色板声明的 defaultMaterial。
 */
export function materialOnSchemeChange({
  touched,
  current,
  nextScheme,
}: {
  touched: boolean;
  current: Material;
  nextScheme: ColorSchemeKey;
}): Material {
  if (touched) return current;
  return getScheme(nextScheme).defaultMaterial ?? DEFAULT_MATERIAL;
}
