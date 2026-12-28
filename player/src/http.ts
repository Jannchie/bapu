/** 取本地服务的接口，两个程序共用。出错时把服务给的说明（detail）抛出来 */
async function ok(res: Response): Promise<Response> {
  if (res.ok) return res
  const detail = await res.json().then(j => j.detail, () => null)
  throw new Error(detail ?? res.statusText)
}

export const json = async <T>(res: Response): Promise<T> => (await ok(res)).json()

export const bytes = async (url: string) => new Uint8Array(await (await ok(await fetch(url))).arrayBuffer())
