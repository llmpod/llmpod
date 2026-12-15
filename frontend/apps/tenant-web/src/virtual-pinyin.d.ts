declare module 'virtual:llmpod-pinyin-map' {
  export const pinyinMap: Readonly<Record<string, readonly [string, string]>>
  export const pinyinChars: Readonly<Record<string, string>>
}
