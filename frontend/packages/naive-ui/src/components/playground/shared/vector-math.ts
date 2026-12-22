export type RerankScoreScaleMode = 'absolute' | 'logit'
export type RerankScoreLevel = 'high' | 'mid' | 'low'

export interface RerankScoreScale {
  mode: RerankScoreScaleMode
  min: number
  max: number
  toPercent: (score: number) => number
  level: (score: number) => RerankScoreLevel
}

/** 计算向量 L2 范数（欧几里得长度）。 */
export function computeL2Norm(values: readonly number[]): number {
  let sumSq = 0
  for (let idx = 0; idx < values.length; idx += 1) {
    const val = values[idx]
    sumSq += val * val
  }
  return Math.sqrt(sumSq)
}

/** 计算两条等长向量的余弦相似度；维度不一致或零向量时返回 null。 */
export function computeCosineSimilarity(
  vecA: readonly number[],
  vecB: readonly number[],
): number | null {
  if (vecA.length === 0 || vecA.length !== vecB.length) return null
  let dot = 0
  let normSqA = 0
  let normSqB = 0
  for (let idx = 0; idx < vecA.length; idx += 1) {
    const valA = vecA[idx]
    const valB = vecB[idx]
    dot += valA * valB
    normSqA += valA * valA
    normSqB += valB * valB
  }
  const denom = Math.sqrt(normSqA) * Math.sqrt(normSqB)
  if (!Number.isFinite(denom) || denom <= 0) return null
  return Math.max(-1, Math.min(1, dot / denom))
}

/**
 * 解析重排相关性分数的视觉映射尺度:
 * - 当所有有效分数都在 [0, 1] 区间内时，按绝对值 `score * 100%` 映射，避免低分误显示为满格；
 * - 当存在负分或 >1 的原始 logit 分数时，自动切为 min-max 相对比例。
 */
export function resolveRerankScoreScale(scores: readonly number[]): RerankScoreScale {
  const finite = scores.filter((score) => Number.isFinite(score))
  if (finite.length === 0) {
    return {
      mode: 'absolute',
      min: 0,
      max: 1,
      toPercent: () => 2,
      level: () => 'low',
    }
  }

  const isProbabilityRange = finite.every((score) => score >= 0 && score <= 1)
  if (isProbabilityRange) {
    return {
      mode: 'absolute',
      min: 0,
      max: 1,
      toPercent: (score) => {
        if (!Number.isFinite(score) || score <= 0) return 2
        return Math.max(3, Math.min(100, Math.round(score * 100)))
      },
      level: (score) => {
        if (!Number.isFinite(score) || score < 0.35) return 'low'
        if (score >= 0.7) return 'high'
        return 'mid'
      },
    }
  }

  const min = Math.min(...finite)
  const max = Math.max(...finite)
  const span = max - min
  const ratioOf = (score: number): number => {
    if (!Number.isFinite(score)) return 0
    if (span < 1e-9) return 1
    return Math.max(0, Math.min(1, (score - min) / span))
  }

  return {
    mode: 'logit',
    min,
    max,
    toPercent: (score) => Math.max(6, Math.min(100, Math.round(ratioOf(score) * 100))),
    level: (score) => {
      const ratio = ratioOf(score)
      if (ratio >= 0.7) return 'high'
      if (ratio >= 0.35) return 'mid'
      return 'low'
    },
  }
}

/**
 * 计算重排后相对原始位置的位次变化:
 * - 正数表示名次上升（如原 #3 升至第 1 名 -> +3）；
 * - 负数表示名次下降；0 表示位次不变。
 */
export function computeRankDelta(originIndex: number, rankIdx: number): number {
  return originIndex - rankIdx
}
