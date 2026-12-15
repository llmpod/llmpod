import { sha256 } from '@noble/hashes/sha2.js'

/** 主线程消息:支持整块 buffer 或原生 Blob/File 切片(后者在 Worker 内按 4MB 流式哈希,避免 256MB 主线程内存尖峰) */
interface HashRequest {
  id: number
  blob?: Blob
  buffer?: ArrayBuffer
}

/** 回包:成功带 hex,失败带 error */
interface HashResponse {
  id: number
  hex?: string
  error?: string
}

const STREAM_CHUNK_SIZE = 4 * 1024 * 1024

const scope = self as unknown as {
  onmessage: ((event: MessageEvent<HashRequest>) => void) | null
  postMessage: (message: HashResponse) => void
}

function toHex(digest: Uint8Array): string {
  let out = ''
  for (let i = 0; i < digest.length; i += 1) {
    out += digest[i]!.toString(16).padStart(2, '0')
  }
  return out
}

/**
 * 软件 sha256 worker:仅在非安全上下文(http 内网部署,无 crypto.subtle)时启用,
 * 以 4MB 分块流式读取 Blob 并增量更新 sha256 状态,同时避免主线程卡顿与 256MB 内存尖峰。
 */
scope.onmessage = async (event) => {
  const { id, blob, buffer } = event.data
  try {
    if (blob) {
      const hasher = sha256.create()
      for (let offset = 0; offset < blob.size; offset += STREAM_CHUNK_SIZE) {
        const chunk = await blob.slice(offset, offset + STREAM_CHUNK_SIZE).arrayBuffer()
        hasher.update(new Uint8Array(chunk))
      }
      scope.postMessage({ id, hex: toHex(hasher.digest()) })
      return
    }
    if (buffer) {
      scope.postMessage({ id, hex: toHex(sha256(new Uint8Array(buffer))) })
      return
    }
    scope.postMessage({ id, error: 'missing hash payload' })
  } catch (error) {
    scope.postMessage({ id, error: String(error) })
  }
}
