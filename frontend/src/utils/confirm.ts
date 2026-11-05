import { ElMessage, ElMessageBox } from 'element-plus'

/**
 * 危险操作二次确认。
 *
 * 取消时静默返回 `false`（不当作错误提示），成功时统一 toast，
 * 失败时把后端文案原样展示并返回 `false`，调用方据返回值决定后续动作。
 */
export async function confirmAction(
  message: string,
  action: () => Promise<void> | void,
  successMessage?: string,
  title = '请确认',
): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, title, {
      type: 'warning',
      confirmButtonText: '确定',
      cancelButtonText: '取消',
    })
  } catch {
    return false
  }

  try {
    await action()
    if (successMessage) ElMessage.success(successMessage)
    return true
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '操作失败')
    return false
  }
}

/** 统一把未知异常转成可展示文案。 */
export function errorMessage(error: unknown, fallback = '操作失败'): string {
  return error instanceof Error && error.message ? error.message : fallback
}
