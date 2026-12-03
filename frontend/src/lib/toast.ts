import { toast } from "sonner";
import { apiErrorMessage } from "@/lib/api";

/** 全局 Toast 薄封装：统一调用口径，组件只认 success/error/apiError。 */

/** 成功提示。 */
export function success(message: string, description?: string): void {
  toast.success(message, description ? { description } : undefined);
}

/** 一般错误提示。 */
export function error(message: string, description?: string): void {
  toast.error(message, description ? { description } : undefined);
}

/** 把被拒绝的请求翻成人话再弹错误 Toast。
 *  复用 lib/api.ts 的 apiErrorMessage，保证与页面内联错误口径一致。 */
export function apiError(e: unknown, fallback = "操作失败"): void {
  toast.error(apiErrorMessage(e, fallback));
}
