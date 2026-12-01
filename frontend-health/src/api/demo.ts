/** Public showcase data comes from the same backend as the application. */
export class DemoHttpError extends Error {
  constructor(public status: number) { super(`服务请求失败（${status}），请稍后重试`) }
}
export async function fetchDemoData<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, { cache: 'no-store', signal: signal || AbortSignal.timeout(15000) })
  if (response.ok === false) throw new DemoHttpError(response.status)
  const body = await response.json()
  if (body?.success === false || (typeof body?.code === 'number' && body.code !== 200))
    throw new Error(body?.message || '数据服务暂不可用')
  return (body && !Array.isArray(body) && 'data' in body ? body.data : body) as T
}

export async function fetchDemoList<T>(url: string): Promise<T[]> {
  const rows = await fetchDemoData<unknown>(url)
  if (!Array.isArray(rows)) throw new Error('服务返回的数据格式异常')
  return rows
}
