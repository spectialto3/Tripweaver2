/** One user intent keeps its identity until the server response is acknowledged. */
export interface PendingIntent { path: string; body: Record<string, unknown>; request_id: string }
type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
export function createIntentStore(storage: StorageLike, key: string, uuid: () => string) {
  function pending(): PendingIntent | null {
    try { return JSON.parse(storage.getItem(key) || 'null') } catch { storage.removeItem(key); return null }
  }
  async function execute<T>(path: string, body: Record<string, unknown>, send: (path: string, body: unknown) => Promise<T>): Promise<T> {
    const previous = pending()
    const operation = previous?.path === path && JSON.stringify(previous.body) === JSON.stringify(body)
      ? previous : { path, body, request_id: uuid() }
    storage.setItem(key, JSON.stringify(operation))
    const result = await send(path, { ...body, request_id: operation.request_id })
    // Do not erase a newer operation if an older response arrives late.
    if (pending()?.request_id === operation.request_id) storage.removeItem(key)
    return result
  }
  return { pending, execute }
}

export function budgetWithAmount<T extends { currency?: string; includes?: string[] }>(
  previous: T | null, amount: number | '', basis: string, includes: string[],
) {
  return amount ? { ...previous, amount: Number(amount), basis, currency: previous?.currency || 'CNY', includes: [...includes] } : null
}
